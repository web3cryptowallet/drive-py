"""File-sort cycling uses cached metadata and retains navigation identities."""
import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from vfs import VirtualFS

spec = importlib.util.spec_from_file_location('file_sort_tui', Path(__file__).resolve().parents[1] / 'drive-tui.py')
tui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tui)


class FileSortTests(unittest.IsolatedAsyncioTestCase):
    async def test_z_cycles_modes_without_io_preserving_selection_and_refresh_order(self):
        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe:
            root = Path(directory)
            folder = root / 'files'
            folder.mkdir()
            (folder / 'subdir').mkdir()
            fs = VirtualFS({'files': {}})
            sizes = {'alpha': 20, 'beta': 100, 'gamma': 20, 'delta': 200, 'epsilon': 20}
            for name, size in sizes.items():
                path = folder / name
                path.write_bytes(b'x' * size)
                if name != 'delta':
                    digest = 'md5:' + name
                    fs.db.add_scanned_file(str(path), digest, size)
                    for index in range(2 if name == 'gamma' else 1):
                        fs.db.add_scanned_file(str(root / f'{name}-copy-{index}'), digest, size)
            with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                browser = tui.DriveBrowser(fs, path=str(folder), input=pipe, output=DummyOutput())
            browser.refresh('alpha', update_info=False)
            expected = {
                'name': ['alpha', 'beta', 'delta', 'epsilon', 'gamma'],
                'size': ['delta', 'beta', 'alpha', 'epsilon', 'gamma'],
                'dups': ['gamma', 'alpha', 'beta', 'epsilon', 'delta'],
                'dups-size': ['gamma', 'beta', 'alpha', 'epsilon', 'delta'],
                'size-dups': ['delta', 'beta', 'gamma', 'alpha', 'epsilon'],
            }
            def verify(mode):
                self.assertEqual(browser.file_sort_mode, mode)
                self.assertEqual([row['name'] for row in browser.rows[:2]], ['..', 'subdir'])
                self.assertEqual([row['name'] for row in browser.rows if not row['node'].is_dir], expected[mode])
                self.assertEqual(browser.current_name(), 'alpha')
                title = tui.TitleControl(browser).create_content(100, 1)
                self.assertIn('z:' + mode, ''.join(part[1] for part in title.get_line(0)))
            verify('name')
            task = asyncio.create_task(browser.app.run_async(set_exception_handler=False))
            try:
                await asyncio.sleep(.04)
                for mode in ('size', 'dups', 'dups-size', 'size-dups', 'name'):
                    with patch.object(fs, 'list_nodes', side_effect=AssertionError('sort reread disk')), \
                            patch.object(fs, 'get_hash_dups', side_effect=AssertionError('sort reread duplicates')):
                        pipe.send_text('z')
                        for _ in range(100):
                            if browser.file_sort_mode == mode:
                                break
                            await asyncio.sleep(.01)
                        verify(mode)
                browser.cycle_file_sort()
                browser.refresh('alpha', update_info=False)
                verify('size')
                browser.refresh('subdir', update_info=False)
                browser.open()
                self.assertEqual(browser.file_sort_mode, 'size')
                browser.parent()
                self.assertEqual([row['name'] for row in browser.rows if not row['node'].is_dir], expected['size'])
            finally:
                browser.app.exit()
                await asyncio.wait_for(task, 3)

    async def test_expanded_subtrees_stay_together_and_deferred_dups_resort(self):
        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe:
            root = Path(directory) / 'files'
            root.mkdir()
            (root / 'folder').mkdir()
            (root / 'folder' / 'inside').write_bytes(b'123')
            (root / 'outside').write_bytes(b'123456')
            (root / 'rival').write_bytes(b'123')
            fs = VirtualFS({'files': {}})
            with patch.object(tui, 'HISTORY_PATH', Path(directory) / 'history.llog'):
                browser = tui.DriveBrowser(fs, path=str(root), input=pipe, output=DummyOutput())
            browser.expanded_dirs.add(str(root / 'folder'))
            browser.refresh('outside', update_info=False)
            for mode in browser.FILE_SORT_MODES:
                browser.file_sort_mode = mode
                browser.sort_file_rows()
                names = [row['name'] for row in browser.rows]
                self.assertEqual(names[names.index('folder') + 1], 'folder/inside')
                self.assertEqual(browser.current_name(), 'outside')
            fs.db.add_scanned_file(str(root / 'outside'), 'md5:outside', 6)
            fs.db.add_scanned_file(str(root / 'folder' / 'inside'), 'md5:inside', 3)
            fs.db.add_scanned_file(str(root / 'rival'), 'md5:inside', 3)
            browser.file_sort_mode = 'dups'
            browser.queue_dups_refresh(browser.file_rows_by_path)
            await asyncio.wait_for(browser.dups_task, 3)
            rows = {row['name']: row for row in browser.rows}
            self.assertEqual(rows['folder/inside']['dups'], '(2)')
            self.assertEqual(rows['outside']['dups'], '(1)')
            self.assertEqual(browser.current_name(), 'outside')
            self.assertEqual([row['name'] for row in browser.rows], ['..', 'folder', 'folder/inside', 'rival', 'outside'])
            for pending in tuple(browser.app._background_tasks):
                pending.cancel()
            await asyncio.gather(*tuple(browser.app._background_tasks), return_exceptions=True)
