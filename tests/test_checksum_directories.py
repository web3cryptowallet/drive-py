"""Directory-local checksum loading preserves missing paths and bounds decoding."""
import json
from pathlib import Path
from queue import Queue
from threading import Event
import tempfile
import unittest
from unittest.mock import patch

from vfs import VirtualFS
from vfs.scanner import DriveScanner, ScanControls, ScanStore


class ChecksumDirectoryTests(unittest.TestCase):
    def test_directory_scope_and_literal_names(self):
        for backend in ('memory', 'sqlite'):
            with self.subTest(backend=backend), tempfile.TemporaryDirectory() as directory:
                fs = VirtualFS({'files': {}}, backend, **(
                    {'db_path': str(Path(directory) / 'cache')} if backend == 'sqlite' else {}))
                try:
                    store = ScanStore(fs.db)
                    value = {'size': 3, 'hash': 'md5:abc'}
                    for path in ('/a_%/file', '/a_%/child/missing', '/a_%/child/deep/file',
                                 '/a_OTHER/file', '/a_%other/file'):
                        store.put('checksum', path, value)
                    store.build_checksum_index()
                    with patch('vfs.scanner.json.loads', wraps=json.loads) as decode:
                        files, dirs = store.checksum_directory('/a_%')
                    self.assertEqual(files, {'/a_%/file': value})
                    self.assertEqual(dirs, {'child'})
                    self.assertEqual(decode.call_count, 1)
                    files, dirs = store.checksum_directory('/')
                    self.assertFalse(files)
                    self.assertEqual(dirs, {'a_%', 'a_OTHER', 'a_%other'})
                finally:
                    if backend == 'sqlite':
                        fs.db.conn.close()

    def test_redis_index_batches_only_direct_values(self):
        from unittest.mock import Mock
        db = Mock()
        db.client.hscan_iter.return_value = [(b'/a/b/file', 'invalid'), (b'/a/file', '{}')]
        db.client.hmget.return_value = ['{}']
        store = ScanStore(db)
        store.build_checksum_index()
        store.build_checksum_index()
        self.assertEqual(store.checksum_directory('/a'), ({'/a/file': {}}, {'b'}))
        db.client.hscan_iter.assert_called_once()
        db.client.hmget.assert_called_once_with('scan_state:checksum', ['/a/file'])

    def test_completed_modes_index_and_skip_subtrees(self):
        with tempfile.TemporaryDirectory() as directory:
            disk = Path(directory) / 'disk'
            disk.mkdir()
            (disk / 'file').write_text('abc')
            fs = VirtualFS({'files': {}}, 'sqlite', db_path=str(disk.parent / 'cache'))
            conn = fs.db.conn
            self.addCleanup(conn.close)
            scanner = DriveScanner(fs.db, str(disk), Queue(), Event(),
                                   controls=ScanControls((True, True, True)))
            scanner.scan_once(fs.db)
            self.assertEqual([message for kind, message in scanner.events.queue
                              if kind == 'activity' and message.startswith('Building checksum')],
                             ['Building checksum index after ' + mode
                              for mode in ('Lite', 'Medium', 'Heavy')])
            store = ScanStore(fs.db)
            self.assertTrue(store.has_checksum_index)
            with conn:
                conn.executemany("INSERT INTO scan_state VALUES ('checksum', ?, '{}')",
                                 ((f'/scope/child/{i}',) for i in range(10000)))
            store.put('checksum', '/scope/child0', {'size': 1})
            # Abort a full descendant scan, but allow two short range seeks.
            conn.set_progress_handler(lambda: 1, 1000)
            try:
                self.assertEqual(store.checksum_directory('/scope'),
                                 ({'/scope/child0': {'size': 1}}, {'child'}))
            finally:
                conn.set_progress_handler(None, 0)

    def test_discovery_preserves_checksum_only_missing_descendants(self):
        with tempfile.TemporaryDirectory() as directory:
            fs = VirtualFS({'files': {}})
            store = ScanStore(fs.db)
            path = directory + '/absent/nested/file'
            store.put('checksum', path, {'size': 3, 'hash': 'md5:abc'})
            # An unrelated corrupt payload must never be decoded by this scope.
            fs.db.scan_state['checksum', '/unrelated/file'] = 'invalid json'
            scanner = DriveScanner(fs.db, directory, Queue(), Event())
            original_items = ScanStore.items

            def scoped_items(instance, kind):
                self.assertNotEqual(kind, 'checksum', 'global checksum read')
                return original_items(instance, kind)

            with patch.object(ScanStore, 'items', scoped_items):
                scanner.scan_once(fs.db)
            self.assertIn(path, scanner.entries)
            self.assertFalse(scanner.entries[path].is_dir)
            self.assertEqual(scanner.entries[path].size, 3)

    def test_cache_reuses_directory_and_evicts_old_scopes(self):
        scanner = DriveScanner(None, '/', Queue(), Event())
        from unittest.mock import Mock
        scanner.store = Mock()
        scanner.store.checksum_directory.side_effect = lambda directory: ({}, set())
        scanner.directory_checksums('/one')
        scanner.directory_checksums('/one')
        self.assertEqual(scanner.store.checksum_directory.call_count, 1)
        for index in range(40):
            scanner.directory_checksums('/' + str(index))
        self.assertEqual(len(scanner.checksum_cache), 32)
        self.assertNotIn('/one', scanner.checksum_cache)
