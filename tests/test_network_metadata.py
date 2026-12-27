"""Network lookahead must preserve scan order, exclusions and cancellation."""
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import mock_open, patch

from vfs import VirtualFS
from vfs.scanner import DriveScanner, MetadataWindow, ScanControls


class NetworkMetadataTests(unittest.TestCase):
    def test_nearest_mount_and_image_fallback(self):
        mounts = ('1 2 3 / /mnt/a\\040b rw - nfs4 server rw\n'
                  '2 3 4 / /mnt/a\\040b/local rw - ext4 disk rw\n')
        scanner = DriveScanner(None, '/', Queue(), Event())
        with patch('builtins.open', mock_open(read_data=mounts)):
            window = MetadataWindow(scanner)
            self.assertTrue(window.remote('/:/mnt/a b/file'))
            self.assertFalse(window.remote('/:/mnt/a b/local/file'))
            self.assertFalse(window.remote('/:/mnt/a bad/file'))
            scanner.image = object()
            self.assertFalse(MetadataWindow(scanner).remote('/:/mnt/a b/file'))

    def test_ordered_overlap_and_exclusions(self):
        scanner = DriveScanner(None, '/', Queue(), Event())
        scanner.current_mode = 1
        scanner.controls.excluded_paths = ('/skip',)
        second = Event()
        calls = []

        def read(path):
            calls.append(path)
            if path == '/first':
                self.assertTrue(second.wait(2))
            if path == '/second':
                second.set()
            return path, ''

        window = MetadataWindow(scanner)
        self.addCleanup(window.close)
        window.mounts = {'/': True}
        with patch.object(scanner, 'disk_info', read):
            self.assertEqual(window.read('/first', iter(['/skip', '/second']), bool), ('/first', ''))
            self.assertEqual(window.read('/second', iter(()), bool), ('/second', ''))
        self.assertCountEqual(calls, ['/first', '/second'])

    def test_stop_during_blocked_stat_leaves_checkpoint(self):
        with TemporaryDirectory() as folder:
            fs = VirtualFS({'files': {}})
            scanner = DriveScanner(fs.db, folder, Queue(), Event())
            started, release = Event(), Event()
            def blocked(path):
                started.set()
                release.wait(5)
                return None, ''
            with patch('vfs.scanner.network_mounts', return_value={'/': True}), patch.object(
                    scanner, 'disk_info', blocked):
                worker = Thread(target=scanner.scan_once, args=(fs.db,))
                worker.start()
                try:
                    self.assertTrue(started.wait(2))
                    scanner.stop.set()
                    worker.join(1)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(scanner.checkpoints['1']['stack'], [folder])
                finally:
                    release.set()
                    worker.join(2)

    def test_activity_and_all_modes(self):
        with TemporaryDirectory() as folder:
            for name in ('a', 'b', 'c'):
                (Path(folder) / name).write_bytes(b'abc')
            fs = VirtualFS({'files': {}})
            scanner = DriveScanner(fs.db, folder, Queue(), Event(),
                                   controls=ScanControls((True, True, True)))
            with patch('vfs.scanner.network_mounts', return_value={'/': True}), patch.object(
                    scanner, 'report_activity', wraps=scanner.report_activity) as report:
                scanner.scan_once(fs.db)
            for stage in ('Reading disk metadata', 'Reading file contents', 'Calculating checksum'):
                paths = [call.args[1] for call in report.call_args_list
                         if call.args[0] == stage and call.args[1] != folder]
                self.assertEqual(list(dict.fromkeys(paths)), [folder + '/' + name for name in 'abc'])
            self.assertEqual(len(scanner.store.items('checksum')), 3)
