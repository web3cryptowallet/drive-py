import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from vfs import VirtualFS
from vfs.plugins import Plugins

spec = importlib.util.spec_from_file_location('plugin_tui', Path(__file__).resolve().parents[1] / 'drive-tui.py')
tui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tui)


class PluginTests(unittest.IsolatedAsyncioTestCase):
    def test_word_wrap(self):
        self.assertEqual(tui.wrap_plugin_text('Read disk images.\n\n界面 test', 10),
                         'Read disk\nimages.\n\n界面 test')
        self.assertEqual(tui.wrap_plugin_text('界面 test', 8), '界面\ntest')
        self.assertEqual(tui.wrap_plugin_text('/long/path', 5), '/long\n/path')

    def test_filesystem_dispatch_and_placeholders(self):
        with tempfile.TemporaryDirectory() as directory, patch('sys.stderr'):
            root = Path(directory)
            (root / 'disk.py').write_text("""
def register(api):
    def read(path):
        return api.filesystems['ntfs']({'kind': 'ntfs'})
    api.file_type('.img', 'Image', preview=None, reader=read)
""")
            (root / 'empty.py').write_text("def register(api): pass")
            (root / 'ntfs.py').write_text("def register(api): api.filesystem('NTFS', lambda record: str(record))")
            (root / 'rejected.py').write_text("""
def register(api):
    api.filesystem('fat', lambda record: str(record))
    api.filesystem('ntfs', lambda record: str(record))
""")
            plugins = Plugins([directory])
            self.assertEqual(set(plugins.filesystems), {'ntfs'})
            self.assertEqual(plugins.readers['.img'](Path('disk.img')), "{'kind': 'ntfs'}")
            self.assertEqual(len(plugins.errors), 1)
            self.assertEqual(plugins.empty, {(root / 'empty.py').resolve()})
            self.assertIn('ext::empty (new)', '\n'.join(plugins.help_lines()))
            self.assertNotIn('.ntfs', plugins.types)
            self.assertEqual(plugins.display_name((root / 'ntfs.py').resolve()), 'fs::ntfs')
            self.assertEqual(plugins.display_name((root / 'disk.py').resolve()), 'ext::disk')

    def test_atomic_registration_order_and_errors(self):
        with tempfile.TemporaryDirectory() as directory, patch('sys.stderr'):
            root = Path(directory)
            (root / 'a.py').write_text("def register(p):\n p.file_type('.lost','Lost',reader=str)\n p.command('q','Quit',str)")
            (root / 'b.py').write_text("raise SystemExit('broken')")
            (root / 'c.py').write_text("def register(p): p.file_type('.ABC','First')")
            (root / 'd.py').write_text("def register(p): p.file_type('.abc','Second')")
            plugins = Plugins([directory + '/missing', directory, directory], {'q'})
            self.assertEqual(plugins.types, {'.abc': ('First', 'string')})
            self.assertEqual(plugins.loaded, [(root / 'c.py').resolve()])
            self.assertFalse(plugins.readers)
            self.assertEqual(len(plugins.errors), 4)
            self.assertTrue(Plugins(directory).errors)
            self.assertEqual(Plugins([]).help_lines(), [])

    def test_f9_sort_across_directories_preserves_registration_order(self):
        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe:
            roots = [Path(directory) / name for name in ('first', 'second')]
            for root, name in zip(roots, ('z', 'a')):
                root.mkdir()
                (root / (name + '.py')).write_text('def register(api): pass')
            with patch.object(tui, 'HISTORY_PATH', Path(directory) / 'history.llog'):
                browser = tui.DriveBrowser(VirtualFS({'files': {}}), path=directory,
                                           input=pipe, output=DummyOutput(), plugin_dirs=list(map(str, roots)))
            self.assertEqual(tui.PluginsView(browser).items[0][0], 'ext::a (new)')
            self.assertEqual(browser.plugins.loaded[0].name, 'z.py')
            browser.plugin_sort_by_name = False
            self.assertEqual(tui.PluginsView(browser).items[0][0], 'ext::z (new)')

    async def test_browser(self):
        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe:
            root = Path(directory)
            (root / 'note.ABC').write_text('example')
            (root / 'test.PNG').touch()
            (root / 'test.VDI').write_text('example')
            (root / 'reader.py').write_text("""
'Read disk images.'
def register(api):
    api.file_type('.vdi', 'Disk', preview=None, reader=lambda path: 'Read ' + path.name)
    api.file_type('.png', 'Image', preview=None)
""")
            (root / 'example.py').write_text("""
def register(api):
    api.file_type('.abc', 'Notebook')
    api.command('w', 'Show filename', lambda path: path.name)
    api.command('F8', 'Fail safely', lambda path: 1/0)
""")
            with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                browser = tui.DriveBrowser(VirtualFS({'files': {}}), path=directory,
                                           input=pipe, output=DummyOutput(), plugin_dirs=[directory])
            browser.refresh('test.PNG', update_info=False)
            with patch.object(tui, 'ascii_image_preview', return_value=['Preview']):
                browser.open()
            self.assertEqual(browser.file_preview_mode, 'image')
            browser.refresh('note.ABC', update_info=False)
            browser.open()
            self.assertEqual(browser.file_preview_mode, 'string')
            self.assertIn('Notebook', browser.info.text)
            self.assertNotIn('.abc', browser.navigation_store.get('ui', 'preview_formats'))
            task = asyncio.create_task(browser.app.run_async(set_exception_handler=False))
            try:
                await asyncio.sleep(.05)
                pipe.send_text('\x1b[20~')
                await asyncio.sleep(.1)
                plugins_view = browser.screen_stack[-1][0]
                self.assertIsInstance(plugins_view, tui.PluginsView)
                self.assertFalse(browser.app.layout.has_focus(browser.control))
                size = browser.app.output.get_size()
                self.assertEqual(plugins_view.list_window.render_info.window_width, size.columns // 2 - 4)
                self.assertEqual(plugins_view.details.window.render_info.window_width, (size.columns + 1) // 2 - 5)
                self.assertIn('Show filename', plugins_view.details.text)
                self.assertNotIn(str(root.resolve()), plugins_view.details.text)
                pipe.send_text('\x1b[B')
                await asyncio.sleep(.1)
                self.assertIn('Read disk images.', plugins_view.details.text)
                self.assertIn('.vdi', plugins_view.details.text)
                narrow = size._replace(columns=34)
                with patch.object(browser.app.output, 'get_size', return_value=narrow):
                    browser.app.invalidate()
                    await asyncio.sleep(.1)
                    self.assertIn('Read disk\nimages.', plugins_view.details.text)
                browser.app.invalidate()
                await asyncio.sleep(.1)
                self.assertIn('Read disk images.', plugins_view.details.text)
                pipe.send_text('\t')
                await asyncio.sleep(.1)
                self.assertTrue(browser.app.layout.has_focus(plugins_view.details))
                pipe.send_text('\x1bOP')
                await asyncio.sleep(.1)
                self.assertIsInstance(browser.screen_stack[-1][0], tui.HelpView)
                pipe.send_text('h')
                await asyncio.sleep(.1)
                pipe.send_text('\x1b[20~')
                await asyncio.sleep(.1)
                self.assertFalse(browser.screen_stack)
                pipe.send_text('P')
                await asyncio.sleep(.1)
                self.assertIsInstance(browser.screen_stack[-1][0], tui.PluginsView)
                pipe.send_text('P')
                await asyncio.sleep(.1)
                self.assertFalse(browser.screen_stack)
                pipe.send_text('w')
                await asyncio.sleep(.1)
                self.assertEqual(browser.clipboard_notice, 'note.ABC')
                pipe.send_text('h')
                await asyncio.sleep(.1)
                view = browser.screen_stack[-1][0]
                self.assertTrue(any(e.short == 'Show filename' for e in view.entries))
                view.index = next(i for i, e in enumerate(view.filtered) if e.key == 'F8')
                pipe.send_text('\r')
                await asyncio.sleep(.15)
                self.assertIn('division by zero', browser.clipboard_notice)
                browser.refresh('test.VDI', update_info=False)
                pipe.send_text('\r')
                await asyncio.sleep(.15)
                report = browser.screen_stack[-1][0]
                self.assertIsInstance(report, tui.PluginReaderView)
                self.assertEqual(report.focus.text, 'Read test.VDI')
                pipe.send_text('\r')
                await asyncio.sleep(.1)
                self.assertFalse(browser.screen_stack)
            finally:
                if not task.done():
                    browser.app.exit()
                await task
