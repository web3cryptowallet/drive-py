"""Per-map processing timers, duration labels and expert selection counts."""
# IMPORT TEST MAP TIMING DEPENDENCIES [
from dataclasses import replace
import importlib.util
from pathlib import Path
from queue import Queue
from threading import Event
import tempfile
import unittest
from unittest.mock import patch

from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from vfs import VirtualFS
from vfs.scanner import DriveScanner, ScanControls, ScanStore, ScanTiming
# IMPORT TEST MAP TIMING DEPENDENCIES ]
# PREPARE TEST MAP TIMING SHARED STATE [
spec = importlib.util.spec_from_file_location('map_timing', Path(__file__).resolve().parents[1] / 'drive-tui.py')
tui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tui)
# PREPARE TEST MAP TIMING SHARED STATE ]
# VERIFY MAP TIMING BEHAVIOR [
class MapTimingTests(unittest.TestCase):
    def test_worker_activity_shortens_all_three_paths(self):
        from collections import deque
        from types import SimpleNamespace

        screen = tui.ScannerView.__new__(tui.ScannerView)
        screen.status_width = lambda: 64
        path = '/root/' + 'wide-folder/' * 10 + 'gggg.img'
        screen.engine = SimpleNamespace(activity=(tui.time.monotonic(), f'Loading checksum · {path}'))
        screen.activity_log = deque([f'Reading metadata · {path}', f'Listing · {path}'])
        lines = screen.activity_text().splitlines()
        self.assertEqual(len(lines), 3)
        for line in lines:
            self.assertIn('/root/', line)
            self.assertIn('...', line)
            self.assertTrue(line.endswith('gggg.img'))
            self.assertLessEqual(tui.get_cwidth(line), 64)

    def test_checksum_marker_updates_at_one_second_intervals(self):
        from unittest.mock import Mock

        screen = tui.ScannerView.__new__(tui.ScannerView)
        screen.stop = Event()
        screen.checksum_marker_time = float('-inf')
        screen.checksum_marker_update = None
        screen.checksum_marker_refresh = None
        loop = Mock()
        loop.call_later.side_effect = lambda *args: Mock()
        loop.time.return_value = 10.
        with patch.object(tui.asyncio, 'get_running_loop', return_value=loop):
            with patch.object(screen, 'set_checksum_loading') as set_marker:
                screen.schedule_checksum_loading('/first')
                set_marker.assert_called_once_with('/first')
                loop.time.return_value = 10.125
                screen.schedule_checksum_loading(None)
                delay, _ = loop.call_later.call_args.args
                self.assertEqual(delay, .875)
                pending = screen.checksum_marker_update
                screen.schedule_checksum_loading('/second')
                pending.cancel.assert_called_once()
                _, apply = loop.call_later.call_args.args
                loop.time.return_value = 11.
                apply()
                set_marker.assert_called_with('/second')

    def test_active_checksum_bucket_redraws_without_worker_events(self):
        from unittest.mock import Mock

        screen = tui.ScannerView.__new__(tui.ScannerView)
        screen.stop = Event()
        screen.checksum_loading_path = '/disk/file'
        screen.checksum_loading = 7
        screen.checksum_marker_pulse = False
        screen.refresh_checksum_bucket = Mock()
        screen.invalidate = Mock()
        screen.grid = Mock()
        loop = Mock()
        screen.redraw_checksum_marker(loop)
        self.assertTrue(screen.checksum_marker_pulse)
        screen.grid.mark_buckets.assert_called_once_with({7})
        screen.invalidate.assert_called_once()
        loop.call_later.assert_called_once_with(1, screen.redraw_checksum_marker, loop)

    def test_checksum_notification_bypasses_a_full_scan_queue(self):
        from types import SimpleNamespace

        fs = VirtualFS({'files': {}})
        events = Queue(maxsize=1)
        events.put(('entry', None))
        updates = []
        scanner = DriveScanner(fs.db, '/disk', events, Event(), checksum_progress=updates.append)

        def load(path):
            self.assertEqual(path, '/disk')
            self.assertEqual(updates, ['/disk/file'])
            return {}, set()

        scanner.store = SimpleNamespace(checksum_directory=load)
        scanner.directory_checksums('/disk', active_path='/disk/file')
        self.assertEqual(updates, ['/disk/file', None])
        self.assertEqual(events.get_nowait(), ('entry', None))

    def test_unchanged_lite_scan_does_not_save_discovered_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / 'target'
            folder.mkdir()
            (folder / 'file').write_text('hello')
            fs = VirtualFS(None, 'sqlite', db_path=str(root / 'test.sqlite'))
            try:
                for expected in (True, False):
                    events = Queue()
                    controls = ScanControls(modes=(True, False, False), startup=False)
                    scanner = DriveScanner(fs.db, str(folder), events, Event(), controls=controls)
                    scanner.scan_once(fs.db)
                    received = list(events.queue)
                    self.assertEqual(any(kind == 'activity' and 'discovered paths' in value
                                         for kind, value in received), expected)
                    self.assertTrue(any(kind == 'checksum_load' and value is not None
                                        for kind, value in received))
                    self.assertTrue(any(kind == 'checksum_load' and value is None
                                        for kind, value in received))
            finally:
                fs.db.conn.close()

    # VERIFY DURATION FORMATS [
    def test_duration_formats(self):
        for seconds, expected in [(0, '0:00'), (1, '0:01'), (59, '0:59'),
                (72, '1:12'), (3682, '1:01:22'), (90671, '25:11:11'),
                (172800, '48:00:00')]:
            self.assertEqual(tui.format_elapsed(seconds), expected)
    # VERIFY DURATION FORMATS ]
    # VERIFY TIMER SUMS MODE PROCESSING AND EXCLUDES PAUSE [
    def test_timer_sums_mode_processing_and_excludes_pause(self):
        clock = [10.]
        with patch('vfs.scanner.time.monotonic', side_effect=lambda: clock[0]):
            timer = ScanTiming((1., 2., 3.))
            timer.switch(1)
            clock[0] += 2
            self.assertEqual(timer.snapshot(), (1, (3., 2., 3.)))
            timer.switch(3)
            clock[0] += 4
            timer.switch(0)
            clock[0] += 100
            self.assertEqual(timer.snapshot(), (0, (3., 2., 7.)))
            timer.switch(3)
            clock[0] += 1
            self.assertEqual(timer.snapshot(), (3, (3., 2., 8.)))
    # VERIFY TIMER SUMS MODE PROCESSING AND EXCLUDES PAUSE ]
    # VERIFY WORKER ATTRIBUTES MODES AND STOPS TIMER ON ERROR [
    def test_worker_attributes_modes_and_stops_timer_on_error(self):
        fs = VirtualFS({'files': {}})
        clock = [10.]
        controls = ScanControls((True, True, True))
        with patch('vfs.scanner.time.monotonic', side_effect=lambda: clock[0]):
            scanner = DriveScanner(fs.db, '/', Queue(), Event(), controls=controls)

            # DISCOVER FILES AND RESUME DIRECTORY TRAVERSAL [
            def discover(db, mode=1, **kwargs):
                clock[0] += 2 if mode == 1 else 3
            # DISCOVER FILES AND RESUME DIRECTORY TRAVERSAL ]
            # VERIFY FILE CONTENTS AGAINST CHECKSUM BASELINES [
            def verify(db, mode):
                clock[0] += 4 if mode == 2 else 5
            # VERIFY FILE CONTENTS AGAINST CHECKSUM BASELINES ]

            with patch.object(scanner, 'discover', side_effect=discover), patch.object(
                    scanner, 'verify_pending', side_effect=verify):
                scanner.scan_once(fs.db)
            self.assertEqual(scanner.timing.snapshot(), (0, (2., 7., 5.)))
            clock[0] += 100
            self.assertEqual(scanner.timing.snapshot(), (0, (2., 7., 5.)))
            with patch.object(scanner, 'discover', side_effect=RuntimeError('failed')):
                with self.assertRaises(RuntimeError):
                    scanner.scan_once(fs.db)
            self.assertEqual(scanner.timing.snapshot()[0], 0)
    # VERIFY WORKER ATTRIBUTES MODES AND STOPS TIMER ON ERROR ]
    # VERIFY COUNTS AND TIMING SAVE REOPEN AND RESET [
    def test_counts_and_timing_save_reopen_and_reset(self):
        for backend in ['memory', 'sqlite']:
            with self.subTest(backend=backend), tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe:
                data = {'files': {'/disk/file': {'MD5:abc:3'}}}
                if backend == 'sqlite':
                    fs = VirtualFS(None, 'sqlite', db_path=str(Path(directory) / 'cache.sqlite'))
                    fs.update(data)
                else:
                    fs = VirtualFS(data)
                fs.enter('disk')
                try:
                    with patch.object(fs, 'start_in_current_directory'):
                        browser = tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
                    screen = tui.ScannerView(browser, startup=False)
                    from vfs.scanner import ScanEntry
                    screen.model.fixed = False
                    screen.model.limit = 1
                    screen.model.rebuild()
                    for i in range(8):
                        filename = f'/disk/load{i}'
                        screen.model.update(ScanEntry(filename, filename, False, 3))
                    bucket = screen.model.locations['/disk/load7']
                    target = '/disk/load7'
                    screen.selected = 0
                    screen.follow_end = False
                    screen.events.put(('checksum_load', target))
                    screen.drain_all()
                    self.assertEqual(screen.grid.render_cell(bucket, tui.time.monotonic(), False)[0][1], 'C')
                    content = screen.grid.create_content(1, 3)
                    self.assertEqual(content.cursor_position.y, bucket)
                    self.assertEqual(screen.selected, 0)
                    screen.events.put(('checksum_load', None))
                    screen.drain_all()
                    self.assertNotEqual(screen.grid.render_cell(bucket, tui.time.monotonic(), False)[0][1], 'C')
                    screen.controls.heavy_order = 'expert'
                    screen.controls.modes = (False, False, True)
                    screen.controls.expert_queue.extend([('a',), ('b',), ('c',)])
                    screen.update_expert()
                    self.assertEqual(screen.expert_selected_count, 3)
                    screen.controls.claim_expert()
                    screen.update_expert()
                    self.assertEqual(screen.expert_selected_count, 3)
                    screen.controls.finish_expert()
                    screen.update_expert()
                    self.assertEqual(screen.expert_selected_count, 2)
                    clock = [100.]
                    with patch('vfs.scanner.time.monotonic', side_effect=lambda: clock[0]):
                        screen.timing = ScanTiming((1., 60., 3600.))
                        screen.timing.switch(3)
                        clock[0] += 82
                        screen.stats = replace(screen.stats, mode=3, previous_mode=2,
                                               mode_current=((99, 9_000_000), (7, 2_000_000), (3, 1_000_000)))
                        current, previous, path = screen.stats_text().splitlines()
                        self.assertIn('Current mode: Heavy · 3 files / 1', current)
                        self.assertIn('Previous mode: Medium · 7 files / 2', previous)
                        self.assertNotIn('99 files', current + previous)
                        self.assertEqual(path, 'Last path: /disk')
                        text = '\n'.join((current, previous, path))
                        controls_text = ''.join(value for _, value in screen.controls_text())
                        self.assertTrue(controls_text.startswith('1 Lite '))
                        self.assertIn('2 Medium ', controls_text)
                        self.assertIn('3 Heavy ', controls_text)
                        self.assertTrue(controls_text.endswith(
                            'Expert selected 2 buckets · 1:22 / 1:02:23'))
                        self.assertNotIn('elapsed', controls_text)
                        self.assertNotIn('Map total', controls_text)
                        self.assertNotIn('1:01:22', text)
                        screen.save()
                        self.assertEqual(ScanStore(fs.db).get('map', '/disk')['mode_elapsed'], [1., 60., 3682.])
                    if backend == 'sqlite':
                        fs.db.conn.close()
                        fs = VirtualFS(None, 'sqlite', db_path=str(Path(directory) / 'cache.sqlite'))
                        fs.enter('disk')
                        browser.vfs = fs
                    reopened = tui.ScannerView(browser, startup=False)
                    self.assertEqual(reopened.timing.snapshot(), (0, (1., 60., 3682.)))
                    browser.reset_current_map()
                    reset = tui.ScannerView(browser, startup=False)
                    self.assertEqual(reset.timing.snapshot(), (0, (0., 0., 0.)))
                finally:
                    if backend == 'sqlite':
                        fs.db.conn.close()
    # VERIFY COUNTS AND TIMING SAVE REOPEN AND RESET ]
# VERIFY MAP TIMING BEHAVIOR ]
