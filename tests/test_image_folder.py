"""Exercise image navigation, real scanner input and persisted guest paths."""
import asyncio
from contextlib import redirect_stdout
import hashlib
from io import StringIO
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from tests.test_background_scanner import tui
from vfs import VirtualFS


class ImageFolderTests(unittest.IsolatedAsyncioTestCase):
    def test_upgrade_directory_alias_with_two_cataloged_images(self):
        with tempfile.TemporaryDirectory() as folder:
            db_path = str(Path(folder) / 'catalog.sqlite')
            fs = VirtualFS(None, 'sqlite', db_path=db_path)
            with fs.db.conn:
                fs.db.conn.execute('INSERT INTO image_paths VALUES (?, ?, ?)',
                                   ('~fs-vdi0', 'vdi', folder))
            for name in ('a.vdi', 'b.vdi'):
                fs.db.add_scanned_file(f'/~fs-vdi0:{name}/file', 'md5:' + 'a' * 32, 4)
            fs.db.conn.close()

            fs = VirtualFS(None, 'sqlite', db_path=db_path)
            try:
                self.assertEqual(fs.image_path_mappings(), {
                    '~fs-vdi0': str(Path(folder) / 'a.vdi'),
                    '~fs-vdi1': str(Path(folder) / 'b.vdi'),
                })
                original = fs.get_from_path('/~fs-vdi0:b.vdi/file')
                self.assertIsNotNone(original)
                self.assertEqual(fs.get_from_path('~fs-vdi1:/file').id, original.id)
                self.assertEqual(fs.display_image_path(original.id), '~fs-vdi1:b.vdi/file')
            finally:
                fs.db.conn.close()

    async def test_escape_interrupts_blocked_image_worker(self):
        import sys
        from types import SimpleNamespace
        from vfs.image import DiskImage

        with tempfile.TemporaryDirectory() as folder, create_pipe_input() as pipe:
            root = Path(folder)
            path = root / 'blocked.vdi'
            path.touch()
            fs = VirtualFS(None, 'sqlite', db_path=str(root / 'cache.sqlite'))
            self.addCleanup(fs.db.conn.close)
            with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                browser = tui.DriveBrowser(fs, path=folder, input=pipe, output=DummyOutput())
            browser.plugins.readers['.vdi'] = SimpleNamespace(
                open_image=lambda source: DiskImage(source, sys.executable, 'helper', []))
            browser.refresh(path.name, update_info=False)
            parent = fs.pwd()
            app = asyncio.create_task(browser.app.run_async(set_exception_handler=False))
            popen = subprocess.Popen

            def blocked_worker(args, **kwargs):
                return popen([sys.executable, '-c', 'import time; time.sleep(30)'], **kwargs)

            try:
                await asyncio.sleep(.1)
                with patch('vfs.image.subprocess.Popen', blocked_worker):
                    browser.open()
                    attempt = browser.image_attempt
                    async with asyncio.timeout(3):
                        while attempt.process is None:
                            await asyncio.sleep(.01)
                pipe.send_bytes(bytes([27]))
                async with asyncio.timeout(3):
                    while browser.opening_image or attempt.process.returncode is None:
                        await asyncio.sleep(.01)
                self.assertTrue(attempt.cancelled)
                self.assertIsNone(browser.image_open_seconds)
                self.assertEqual((fs.pwd(), browser.current_name()), (parent, path.name))
                self.assertFalse(fs.images)
                self.assertFalse(browser.pending_image_password)
            finally:
                browser.cancel_image_open()
                if not app.done():
                    browser.app.exit()
                await app

    async def test_enter_scan_and_return(self):
        plugins = Path(__file__).resolve().parents[2] / 'drive-py-fs'
        if not (plugins / 'vdi.py').exists() or not all(shutil.which(x) for x in ('mkfs.ext4', 'qemu-img')):
            self.skipTest('Requires drive-py-fs, mkfs.ext4 and qemu-img')
        with tempfile.TemporaryDirectory() as folder, create_pipe_input() as pipe:
            root = Path(folder)
            (root / 'guest/sub').mkdir(parents=True)
            (root / 'guest/sub/test.txt').write_bytes(b'hello')
            large = bytes(range(256)) * 9000
            (root / 'guest/sub/large.bin').write_bytes(large)
            (root / 'guest/sub/relative').symlink_to('test.txt')
            (root / 'guest/sub/absolute').symlink_to('/sub/test.txt')
            (root / 'guest/sub/external').symlink_to(str(root / 'host-only.txt'))
            (root / 'host-only.txt').write_text('Host only')
            (root / 'guest/sub/loop').symlink_to('loop')
            raw = root / 'test.raw'
            with raw.open('wb') as output:
                output.truncate(16 << 20)
            subprocess.run(['mkfs.ext4', '-q', '-d', root / 'guest', raw], check=True)
            path = root / 'drive.vdi'
            subprocess.run(['qemu-img', 'convert', '-O', 'vdi', raw, path], check=True)
            db = str(root / 'db.sqlite')
            fs = VirtualFS(None, 'sqlite', db_path=db)
            with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                browser = tui.DriveBrowser(fs, path=folder, input=pipe, output=DummyOutput(),
                                           plugin_dirs=[str(plugins)])
            browser.refresh(path.name, update_info=False)
            self.assertIn('↳', browser.file_list_path(browser.rows[browser.selected]))
            line = browser.control.create_content(100, 20).get_line(browser.selected)
            self.assertTrue(any('class:image-enter' in style and value.strip() == '↳'
                                for style, value in line))
            self.assertIn('drive.vdi ↳', ''.join(value for _, value in line))
            app = asyncio.create_task(browser.app.run_async(set_exception_handler=False))

            async def wait_for(condition):
                for _ in range(900):
                    if app.done():
                        await app
                    if condition():
                        return
                    await asyncio.sleep(.05)
                self.fail(str(browser.screen_stack) + str(fs.pwd()))

            release_detection = Event()
            reader = browser.plugins.readers['.vdi']
            original_open = reader.open_image

            def delayed_open(source):
                tui.image_open_progress.get()('detecting fs')
                release_detection.wait(10)
                return original_open(source)

            try:
                await asyncio.sleep(.1)
                with patch.object(reader, 'open_image', delayed_open):
                    browser.open()
                self.assertFalse(browser.screen_stack)
                self.assertTrue(browser.file_list_path(browser.rows[browser.selected]).endswith(' ...opening'))
                selected = browser.selected
                browser.select(0 if selected else 1)
                self.assertEqual(browser.selected, selected)
                await wait_for(lambda: browser.image_open_seconds == 1)
                rendered = browser.control.create_content(100, 20).get_line(browser.selected)
                self.assertTrue(any('fg:#00bb55' in style and value.strip() == '◓ 1s'
                                    for style, value in rendered))
                release_detection.set()
                await wait_for(lambda: browser.opening_image is None)
                self.assertIsNone(browser.image_open_seconds)
                self.assertTrue(fs.images, browser.clipboard_notice)
                self.assertIn("listing 1 partition(s)", browser.image_progress)
                base = '/~fs-vdi0:drive.vdi'
                self.assertEqual(fs.pwd(), base)
                browser.show_info(directory=True)
                self.assertIn('VDI version 1.1', browser.info.text)
                self.assertIn('Partition table', browser.info.text)
                header = browser.info.text
                size = tui.format_size(path.stat().st_size, 0).strip()
                self.assertIn('Size:   ' + size, header)
                for attribute in ('Dirs:', 'Files:', 'Created:', 'Modified:'):
                    self.assertLess(header.index(attribute), header.index('Partition table'))
                self.assertIn('fs::ext4', browser.info.text)
                self.assertIn('1-ext4', [r['name'] for r in browser.rows])
                browser.refresh('1-ext4', update_info=False)
                browser.cycle_file_preview()
                self.assertIn('Filesystem: ext4', browser.info.text)
                self.assertIn('Offset: 0 bytes', browser.info.text)
                self.assertIn('00000000', browser.info.text)
                browser.cycle_file_preview()
                self.assertNotIn('00000000', browser.info.text)
                self.assertIn('Filesystem: ext4', browser.info.text)
                browser.cycle_file_preview()
                self.assertIn('00000000', browser.info.text)
                with fs.image_for(base).open_partition(base + '/1-ext4') as raw_partition:
                    raw_partition.seek(1080)
                    self.assertEqual(raw_partition.read(2), bytes.fromhex('53ef'))
                browser.open()
                browser.refresh('sub', update_info=False)
                browser.open()
                self.assertEqual(fs.pwd(), base + '/1-ext4/sub')
                self.assertIn('test.txt', [r['name'] for r in browser.rows])
                for link, expected in (
                    ('relative', '~fs-vdi0:drive.vdi/1-ext4/sub/test.txt'),
                    ('absolute', '~fs-vdi0:drive.vdi/1-ext4/sub/test.txt'),
                    ('external', 'Target not in VDI'),
                    ('loop', 'Target not in VDI'),
                ):
                    browser.refresh(link, update_info=False)
                    browser.cycle_file_preview()
                    self.assertIn(expected, browser.info.text)
                browser.refresh('relative', update_info=False)
                browser.cycle_file_preview()
                browser.app.layout.focus(browser.info)
                pipe.send_text('\r')
                await wait_for(lambda: browser.current_name() == 'test.txt')
                self.assertEqual(fs.pwd(), base + '/1-ext4/sub')
                browser.start_disk_monitor()
                await asyncio.sleep(.1)
                self.assertFalse(next(row['disk_missing'] for row in browser.rows if row['name'] == 'test.txt'))
                browser.refresh('test.txt', update_info=False)
                browser.open()
                self.assertIn('hello', browser.info.text)
                browser.parent()
                browser.parent()
                stdout = StringIO()
                with redirect_stdout(stdout):
                    pipe.send_text('s')
                    await wait_for(lambda: browser.scanners)
                    scanner = browser.scanners[0]
                    await wait_for(lambda: not any(scanner.controls.modes))
                    await scanner.stop_scanning()
                self.assertNotIn('sqlite: create tables', stdout.getvalue())
                browser.parent()
                self.assertEqual(browser.current_name(), path.name)
                self.assertFalse(fs.images)
                host = browser.original_path(fs.pwd())
                for key, destination in (('[', base), ('[', base + '/1-ext4'),
                                         (']', base), (']', host)):
                    pipe.send_text(key)
                    try:
                        async with asyncio.timeout(12):
                            await wait_for(lambda: browser.original_path(fs.pwd()) == destination and browser.opening_image is None)
                    except TimeoutError:
                        self.fail(f'{key} expected {destination}, got {fs.pwd()}; '
                                  f'{browser.path_history_index=} {browser.path_history=} {browser.clipboard_notice=}')

                self.assertFalse(fs.images)
                path.rename(path.with_suffix('.disconnected'))
                pipe.send_text('[')
                await wait_for(lambda: fs.pwd() == base)
                self.assertFalse(fs.images)
                pipe.send_text(']')
                await wait_for(lambda: browser.original_path(fs.pwd()) == host)
                browser.refresh(path.name)
                row = browser.rows[browser.selected]
                self.assertEqual(browser.scan_row_marker(row), '○')
                rendered = browser.control.create_content(100, 20).get_line(browser.selected)
                self.assertTrue(any('class:red' in style and value == '○' for style, value in rendered))
                self.assertNotIn('disconnected', ''.join(value for _, value in rendered))
                browser.open()
                self.assertEqual(fs.pwd(), base)
                browser.show_info(directory=True)
                self.assertIn('Disconnected', browser.info.text)
                self.assertIn('Size:   ' + size, browser.info.text)
                self.assertIn('1-ext4', [r['name'] for r in browser.rows])
                browser.refresh('1-ext4', update_info=False)
                browser.open()
                browser.refresh('sub', update_info=False)
                browser.open()
                self.assertEqual(fs.pwd(), base + '/1-ext4/sub')
                self.assertIn('test.txt', [row['name'] for row in browser.rows])
                browser.parent()
                browser.parent()
                browser.parent()
                self.assertEqual(browser.current_name(), path.name)
                browser.open()
                self.assertIn('1-ext4', [r['name'] for r in browser.rows])
                browser.refresh('1-ext4', update_info=False)
                browser.open()
                browser.refresh('sub', update_info=False)
                browser.open()
                browser.select(next(i for i, row in enumerate(browser.rows) if row['name'] == 'test.txt'))

            finally:
                release_detection.set()
                if not app.done():
                    browser.app.exit()
                await app
                for image in fs.images.values():
                    image.close()
                fs.db.conn.close()
            fs = VirtualFS(None, 'sqlite', db_path=db)
            try:
                self.assertEqual(fs.image_path_mappings(), {'~fs-vdi0': str(path)})
                second = root / 'other.vdi'
                self.assertEqual(fs.register_image_path(str(second))[0], '~fs-vdi1')
                self.assertEqual(fs.image_path_mappings()['~fs-vdi1'], str(second))
                self.assertEqual(fs.resolve_image_path('~fs-vdi1:/1-ext4'), '/~fs-vdi1:other.vdi/1-ext4')
                node = fs.get_from_path(base + '/1-ext4/sub/test.txt')
                self.assertIsNotNone(node)
                self.assertEqual(node.info['hash'], 'md5:' + hashlib.md5(b'hello').hexdigest())
                large_node = fs.get_from_path(base + '/1-ext4/sub/large.bin')
                self.assertEqual(large_node.info['hash'], 'md5:' + hashlib.md5(large).hexdigest())
                with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                    offline = tui.DriveBrowser(fs, input=pipe, output=DummyOutput(),
                                               plugin_dirs=[str(plugins)])
                self.assertEqual(fs.pwd(), base + '/1-ext4/sub')
                self.assertEqual(offline.current_name(), 'test.txt')
                self.assertFalse(fs.images)
                path.with_suffix('.disconnected').rename(path)
                with create_pipe_input() as restart_input, patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                    restarted = tui.DriveBrowser(fs, input=restart_input, output=DummyOutput(),
                                                 plugin_dirs=[str(plugins)])
                    restart = asyncio.create_task(restarted.app.run_async(set_exception_handler=False))
                    try:
                        async with asyncio.timeout(20):
                            while fs.pwd() != base + '/1-ext4/sub' or not fs.images:
                                if restart.done():
                                    await restart
                                await asyncio.sleep(.05)
                        self.assertEqual(restarted.current_name(), 'test.txt')
                        self.assertTrue(fs.images)
                        for _ in range(3):
                            restarted.parent()
                        path.rename(path.with_suffix('.disconnected'))
                        view = tui.DriveMappingsView(restarted)
                        restarted.push(view)
                        view.table.index = next(index for index, source in view.image_targets.items()
                                                if source == str(path))
                        restart_input.send_text('\r')
                        async with asyncio.timeout(5):
                            while restarted.screen_stack:
                                await asyncio.sleep(.05)
                        self.assertEqual(restarted.current_name(), path.name)
                        restart_input.send_bytes(b'\x04')
                        async with asyncio.timeout(5):
                            while not restarted.screen_stack:
                                await asyncio.sleep(.05)
                        self.assertIsInstance(restarted.screen_stack[-1][0], tui.RemoveDBConfirmView)
                        restart_input.send_text('y')
                        async with asyncio.timeout(5):
                            while fs.get_from_path(base) is not None:
                                await asyncio.sleep(.05)
                        self.assertNotIn(path.name, [row['name'] for row in restarted.rows])
                        self.assertIn(base + '/1-ext4/sub/test.txt', restarted.db_trash.records())
                        self.assertTrue(path.with_suffix('.disconnected').is_file())
                    finally:
                        if not restart.done():
                            restarted.app.exit()
                        await restart
                        for image in fs.images.values():
                            image.close()
            finally:
                fs.db.conn.close()
