"""LiveComment notes plugin and terminal editing."""
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from tests.test_plugins import tui
from vfs import VirtualFS
from vfs.plugins import Plugins

DIRECTORY = str(Path(__file__).resolve().parents[1] / 'examples/plugins')


class NotesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'list.note'
        self.plugins = Plugins([DIRECTORY])
        self.assertFalse(self.plugins.errors)
        self.load = self.plugins.readers['.note']

    def test_nested_and_shorthand(self):
        self.path.write_text('intro\n# Parent [\n# + Child [\nbody\n# + Child ]\n[] next\ntext\n# Parent ]\n[]last')
        doc = self.load(self.path)
        entries = doc.entries(doc.text)
        self.assertEqual([e.label for e in entries], ['[ ] Parent', '  [+] Child', '  [ ] next', '[ ] last'])
        changed = doc.toggle(doc.text, entries[1])
        changed = doc.toggle(changed, doc.entries(changed)[2])
        doc.save(changed)
        self.assertEqual(self.path.read_text(), 'intro\n# Parent [\n# Child [\nbody\n# Child ]\n# + next [\ntext\n# + next ]\n# Parent ]\n# last [\n# last ]')
        self.assertEqual(doc.save(doc.text), doc.text)

    def test_preserve_and_conflict(self):
        self.path.write_bytes(b'\xef\xbb\xbf[] title\r\ntext\r\n')
        doc = self.load(self.path)
        doc.save(doc.text)
        self.assertEqual(self.path.read_bytes(), b'\xef\xbb\xbf# title [\r\ntext\r\n# title ]\r\n')
        self.path.write_text('changed elsewhere')
        with self.assertRaises(ValueError):
            doc.save('overwrite')
        self.assertEqual(self.path.read_text(), 'changed elsewhere')

    async def test_editor(self):
        self.path.touch()
        with create_pipe_input() as pipe, patch.object(tui, 'HISTORY_PATH', self.path.parent / 'history.llog'):
            browser = tui.DriveBrowser(VirtualFS({'files': {}}), path=str(self.path.parent),
                                       input=pipe, output=DummyOutput(), plugin_dirs=[DIRECTORY])
            browser.refresh(self.path.name, update_info=False)
            task = asyncio.create_task(browser.app.run_async(set_exception_handler=False))

            async def send(keys):
                pipe.send_text(keys)
                await asyncio.sleep(.15)

            try:
                await asyncio.sleep(.05)
                await send('h')
                help_view = browser.screen_stack[-1][0]
                self.assertTrue({'w', 'W'} <= {entry.key for entry in help_view.entries})
                await send('h')
                await send('W')
                prompt = browser.screen_stack[-1][0]
                self.assertIsInstance(prompt, tui.NewFileView)
                await send('list\r')
                self.assertIn('already exists', prompt.message)
                prompt.focus.text = '../unsafe'
                prompt.submit()
                self.assertIn('without a directory', prompt.message)
                prompt.focus.text = ''
                await send('bjqx\r')
                created = self.path.parent / 'bjqx.note'
                self.assertTrue(created.is_file())
                self.assertIsInstance(browser.screen_stack[-1][0], tui.TreeEditorView)
                browser.screen_stack[-1][0].close()
                browser.refresh(self.path.name, update_info=False)
                await send('\r')
                view = browser.screen_stack[-1][0]
                self.assertIsInstance(view, tui.TreeEditorView)
                await send('text\r[]note\rbjqx\r[] second')
                self.assertEqual([e.label for e in view.entries], ['[ ] note', '[ ] second'])
                await send('\t\x1b[A ')
                self.assertEqual(view.entries[0].label, '[+] note')
                await send('\x13')
                self.assertEqual(self.path.read_text(), 'text\n# + note [\nbjqx\n# + note ]\n# second [\n# second ]')
                await send('\x1b')
                await asyncio.sleep(.5)
                self.assertFalse(browser.screen_stack)
                await send('w')
                view = browser.screen_stack[-1][0]
                self.assertEqual(view.entries[0].label, '[+] note')
                await send(' ')
                browser.request_quit()
                self.assertFalse(task.done())
                view.close()
                self.assertTrue(browser.screen_stack)
                view.close()
                self.assertFalse(browser.screen_stack)
                self.assertIn('# + note [', self.path.read_text())
            finally:
                if not task.done():
                    browser.app.exit()
                await task
