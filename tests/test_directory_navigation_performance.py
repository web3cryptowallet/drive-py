"""Slow child-directory probes must not block interactive folder changes."""
import asyncio
import importlib.util
from pathlib import Path
import tempfile
from threading import Event, get_ident
import unittest
from unittest.mock import patch

from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput
from vfs import VirtualFS

spec = importlib.util.spec_from_file_location('navigation_performance', Path(__file__).resolve().parents[1] / 'drive-tui.py')
tui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tui)


class NavigationPerformanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_empty_probe_runs_off_ui_and_old_result_is_discarded(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'first' / 'empty').mkdir(parents=True)
            (root / 'second' / 'empty').mkdir(parents=True)
            with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                browser = tui.DriveBrowser(VirtualFS({'files': {}}), path=directory,
                                           input=DummyInput(), output=DummyOutput())
            started, release = Event(), Event()
            ui_thread = get_ident()
            threads = []

            def slow_probe(path):
                threads.append(get_ident())
                started.set()
                release.wait(3)
                return True

            try:
                with patch.object(browser, 'directory_is_empty', side_effect=slow_probe):
                    browser.vfs.enter('first')
                    browser.refresh(update_info=False)
                    old_row = next(row for row in browser.rows if row['name'] == 'empty')
                    self.assertFalse(old_row['listing_empty'])
                    for _ in range(100):
                        if started.is_set():
                            break
                        await asyncio.sleep(.01)
                    self.assertTrue(started.is_set())
                    self.assertNotIn(ui_thread, threads)
                    browser.vfs.enter('..')
                    browser.vfs.enter('second')
                    browser.refresh(update_info=False)
                    new_row = next(row for row in browser.rows if row['name'] == 'empty')
                    task = browser.directory_empty_task
                    release.set()
                    await asyncio.wait_for(task, 3)
                    self.assertFalse(old_row['listing_empty'])
                    self.assertTrue(new_row['listing_empty'])
                    self.assertEqual(new_row['size'], '0')
                    self.assertEqual(new_row['scan_symbol'], '·')
            finally:
                release.set()
                for task in tuple(browser.app._background_tasks):
                    task.cancel()
                await asyncio.gather(*tuple(browser.app._background_tasks), return_exceptions=True)


class ListingBatchTests(unittest.TestCase):
    def test_catalog_queries_are_bounded_and_listing_stats_are_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / 'deep' / 'folder'
            folder.mkdir(parents=True)
            (folder / 'tracked.txt').write_text('tracked')
            fs = VirtualFS(None, 'sqlite', db_path=str(root / 'catalog.sqlite'))
            try:
                fs.db.add_scanned_file(str(folder / 'tracked.txt'), 'md5:same', 7)
                fs.db.add_scanned_file(str(folder / 'missing.txt'), 'md5:same', 7)
                with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                    browser = tui.DriveBrowser(fs, path=str(folder), input=DummyInput(), output=DummyOutput())
                queries = []
                for count in (5, 305):
                    for index in range(count):
                        (folder / f'new-{index:04}.txt').touch()
                    statements = []
                    fs.db.conn.set_trace_callback(statements.append)
                    try:
                        with patch.object(fs, 'get_full_info', wraps=fs.get_full_info) as inspect, \
                                patch.object(fs, 'get_hash_dups', side_effect=AssertionError('loaded duplicate paths')):
                            browser.refresh(update_info=False)
                        # Parent metadata is the only extra stat outside scandir.
                        self.assertEqual(inspect.call_count, 1)
                    finally:
                        fs.db.conn.set_trace_callback(None)
                    queries.append(sum(sql.lstrip().upper().startswith('SELECT') for sql in statements))
                    rows = {row['name']: row for row in browser.rows}
                    self.assertEqual(rows['tracked.txt']['dups'], '(2)')
                    self.assertEqual(rows['tracked.txt']['indicator'], 'green')
                    self.assertEqual(rows['missing.txt']['indicator'], 'red')
                    self.assertEqual(rows['new-0000.txt']['indicator'], 'orange')
                self.assertEqual(queries[0], queries[1], queries)
                self.assertLess(queries[1], 30)
            finally:
                fs.db.conn.close()

    def test_batched_duplicate_counts_match_path_sets_across_fragments(self):
        from vfs.adapter.sqlite import SQLiteDBAdapter
        from vfs.adapter.fragmented import FragmentedSQLiteDBAdapter
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for fragmented in (False, True):
                with self.subTest(fragmented=fragmented):
                    db = (FragmentedSQLiteDBAdapter(str(root / 'main.sqlite'),
                              fragments={'/drive': str(root / 'fragment.sqlite')}, refragment=True)
                          if fragmented else SQLiteDBAdapter(str(root / 'plain.sqlite')))
                    try:
                        stores = list(db.stores.values()) if fragmented else [db]
                        for store in stores:
                            store.conn.executemany('INSERT INTO hashes(hash_id,path) VALUES (?,?)',
                                [('same', '/shared'), ('same', '/shared'), ('same', '/other'),
                                 *[(f'hash-{i}', f'/file-{i}') for i in range(1001)]])
                        stores[-1].conn.execute('INSERT INTO hashes(hash_id,path) VALUES (?,?)', ('same', '/last'))
                        db.conn.commit()
                        hashes = ['same', 'absent', *[f'hash-{i}' for i in range(1001)]]
                        counts = db.get_hash_counts(hashes)
                        self.assertEqual(counts['same'], len(db.get_hash_dups('same')))
                        self.assertEqual(counts['same'], 3)
                        self.assertEqual(counts['absent'], 0)
                        self.assertTrue(all(counts[f'hash-{i}'] == 1 for i in range(1001)))
                        self.assertEqual(db.get_hash_counts([]), {})
                    finally:
                        db.conn.close()

    def test_scan_snapshot_preserves_links_and_is_refreshed_after_disk_changes(self):
        from vfs import get_real_path
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'folder').mkdir()
            (root / 'folder' / 'file').write_bytes(b'hello')
            (root / 'link').symlink_to('folder/file')
            (root / 'broken').symlink_to('missing')
            fs = VirtualFS({'files': {}})
            fs.start_in_current_directory(directory)
            infos = {}
            rows = {node.name: node for node in fs.list_nodes(infos=infos)}
            self.assertEqual(rows['link'].size, 5)
            self.assertEqual(rows['broken'].size, len('missing'))
            self.assertTrue(infos[rows['link'].id]['is_symlink'])
            self.assertTrue(infos[rows['link'].id]['exists'])
            self.assertFalse(infos[rows['broken'].id]['exists'])
            self.assertEqual(get_real_path(rows['link'].id), str(root / 'link'))
            (root / 'folder' / 'file').write_bytes(b'changed size')
            fresh = {}
            fs.list_nodes(infos=fresh)
            self.assertEqual(fresh[rows['link'].id]['size'], len(b'changed size'))

    def test_global_root_listing_does_not_confuse_catalog_alias_with_disk_directory(self):
        from vfs import aliases, get_real_path
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(aliases, {'tmp': directory}, clear=True):
                fs = VirtualFS({'files': {'/tmp/catalog-file': {'md5:x:1'}}})
                fs.enter('/')
                entries = {node.name: node for node in fs.list_nodes()}
                self.assertEqual(entries['tmp'].id, '/:/tmp')
                self.assertEqual(get_real_path(entries['tmp'].id), '/tmp')
