"""Logical path navigation and immediate catalog merging regressions."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.mouse_events import MouseEvent, MouseEventType, MouseButton
from prompt_toolkit.data_structures import Point
from vfs import VirtualFS, aliases

spec = importlib.util.spec_from_file_location('path_history_tui', Path(__file__).resolve().parents[1] / 'drive-tui.py')
tui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tui)


class PathHistoryTests(unittest.TestCase):
    def test_first_listing_includes_missing_equivalent_catalog_children(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(aliases, {'disk': directory}, clear=True):
            fs = VirtualFS({'files': {'/disk/offline/file': {'MD5:abc:3'}}})
            fs.cwd = fs.get_from_path('/:' + directory)
            self.assertIn('offline', [node.name for node in fs.list_nodes()])

    def test_alias_symlink_parent_returns_catalog_root(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / 'home'
            home.mkdir()
            target = Path(directory) / 'mount'
            target.mkdir()
            link = home / 'media'
            link.symlink_to(target, target_is_directory=True)
            with patch.dict('os.environ', {'HOME': str(home)}), patch.dict(aliases, {'disk': str(link)}, clear=True):
                fs = VirtualFS({'files': {'/disk/offline/file': {'MD5:abc:3'}}})
                fs.get_from_path('/disk')  # Populate transient root entries.
                fs.cwd = next(n for n in fs.list_nodes() if n.name == 'disk')
                fs.enter('..')
                self.assertEqual(fs.pwd(), '/')

    def test_history_skips_missing_and_branches_and_mouse(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(aliases, {}, clear=True):
            root = Path(directory)
            for name in ('one', 'two', 'three'):
                (root / name).mkdir()
            fs = VirtualFS({'files': {}})
            with patch.object(fs, 'start_in_current_directory'), patch.object(tui, 'HISTORY_PATH', root / 'history'):
                browser = tui.DriveBrowser(fs, input=DummyInput(), output=DummyOutput())
            for name in ('one', 'two', 'three'):
                browser.go_path(str(root / name))
            (root / 'two').rmdir()
            with patch.object(browser, 'show_notification') as notice:
                browser.navigate_history(-1)
                self.assertEqual(browser.original_path(fs.pwd()), str(root / 'one'))
                notice.assert_called_once()
            bar = tui.PathBarControl(browser)
            line = bar.create_content(20, 1).get_line(0)
            self.assertEqual(line[0][1], '<─')
            self.assertTrue(line[1][1].startswith('...'))
            self.assertIn('bg:#ffffff', line[1][0])
            self.assertEqual(''.join(part[1] for part in line)[-5:], '─<─>─')
            with patch.object(browser, 'show_notification'):
                bar.mouse_handler(MouseEvent(Point(18, 0), MouseEventType.MOUSE_UP, MouseButton.LEFT, frozenset()))
            self.assertEqual(browser.original_path(fs.pwd()), str(root / 'three'))
            with patch.object(browser, 'parent') as parent:
                bar.mouse_handler(MouseEvent(Point(0, 0), MouseEventType.MOUSE_UP, MouseButton.LEFT, frozenset()))
                parent.assert_called_once()
            with patch.object(browser, 'show_notification'):
                browser.navigate_history(-1)
            browser.go_path(str(root))
            self.assertEqual(browser.path_history[-1], '/:' + str(root))
            self.assertNotIn('/:' + str(root / 'three'), browser.path_history)
