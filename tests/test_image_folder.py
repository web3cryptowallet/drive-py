"""Exercise image navigation, real scanner input and persisted guest paths."""
import asyncio
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from tests.test_background_scanner import tui
from vfs import VirtualFS


class ImageFolderTests(unittest.IsolatedAsyncioTestCase):
    async def test_enter_scan_and_return(self):
        plugins = Path(__file__).resolve().parents[2] / 'drive-py-fs'
        if not (plugins / 'vdi.py').exists() or not all(shutil.which(x) for x in ('mkfs.ext4', 'qemu-img')):
            self.skipTest('Requires drive-py-fs, mkfs.ext4 and qemu-img')
        with tempfile.TemporaryDirectory() as folder, create_pipe_input() as pipe:
            root = Path(folder)
            (root / 'guest/sub').mkdir(parents=True)
            (root / 'guest/sub/test.txt').write_bytes(b'hello')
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
            app = asyncio.create_task(browser.app.run_async(set_exception_handler=False))

            async def wait_for(condition):
                for _ in range(900):
                    if app.done():
                        await app
                    if condition():
                        return
                    await asyncio.sleep(.05)
                self.fail(str(browser.screen_stack) + str(fs.pwd()))

            try:
                await asyncio.sleep(.1)
                browser.open()
                self.assertFalse(browser.screen_stack)
                self.assertTrue(browser.file_list_path(browser.rows[browser.selected]).endswith(' ...opening'))
                selected = browser.selected
                browser.select(0 if selected else 1)
                self.assertEqual(browser.selected, selected)
                await wait_for(lambda: browser.opening_image is None)
                self.assertTrue(fs.images, browser.clipboard_notice)
                self.assertIn("reading 1-ext4 root", browser.image_progress)
                base = '/~fs-vdi0:drive.vdi'
                self.assertEqual(fs.pwd(), base)
                browser.refresh('sub', update_info=False)
                browser.open()
                self.assertEqual(fs.pwd(), base + '/sub')
                self.assertIn('test.txt', [r['name'] for r in browser.rows])
                browser.start_disk_monitor()
                await asyncio.sleep(.1)
                self.assertFalse(next(row['disk_missing'] for row in browser.rows if row['name'] == 'test.txt'))
                browser.refresh('test.txt', update_info=False)
                browser.open()
                self.assertIn('hello', browser.info.text)
                browser.parent()
                pipe.send_text('s')
                await wait_for(lambda: browser.scanners)
                scanner = browser.scanners[0]
                await wait_for(lambda: not any(scanner.controls.modes))
                await scanner.stop_scanning()
                browser.parent()
                self.assertEqual(browser.current_name(), path.name)
                self.assertFalse(fs.images)
            finally:
                if not app.done():
                    browser.app.exit()
                await app
                for image in fs.images.values():
                    image.close()
                fs.db.conn.close()
            fs = VirtualFS(None, 'sqlite', db_path=db)
            try:
                self.assertEqual(fs.image_path_mappings(), {'~fs-vdi0': folder})
                self.assertEqual(fs.db.image_path_alias('vdi', folder), '~fs-vdi0')
                self.assertEqual(fs.db.image_path_alias('vdi', folder + '/other'), '~fs-vdi1')
                node = fs.get_from_path(base + '/sub/test.txt')
                self.assertIsNotNone(node)
                self.assertEqual(node.info['hash'], 'md5:' + hashlib.md5(b'hello').hexdigest())
            finally:
                fs.db.conn.close()
