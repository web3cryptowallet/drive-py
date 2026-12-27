"""Bookmark keys and duplicate activation through real terminal input."""
# IMPORT TEST BOOKMARKS DEPENDENCIES [
import asyncio
import json
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from vfs import VirtualFS
# IMPORT TEST BOOKMARKS DEPENDENCIES ]
# PREPARE TEST BOOKMARKS SHARED STATE [
spec = importlib.util.spec_from_file_location('bookmarks_tui', Path(__file__).resolve().parents[1] / 'drive-tui.py')
tui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tui)
# PREPARE TEST BOOKMARKS SHARED STATE ]
# VERIFY BOOKMARK BEHAVIOR [
class BookmarkTests(unittest.IsolatedAsyncioTestCase):
    # PREPARE TEST FIXTURES FOR BOOKMARK TESTS [
    def setUp(self):
        import tempfile
        self.storage = tempfile.TemporaryDirectory()
        self.addCleanup(self.storage.cleanup)
        self.bookmark_file = Path(self.storage.name) / 'bookmarks.json'
        patcher = patch.object(tui, 'BOOKMARKS_PATH', self.bookmark_file)
        patcher.start()
        self.addCleanup(patcher.stop)
    # PREPARE TEST FIXTURES FOR BOOKMARK TESTS ]
    async def test_bookmark_copy_and_open_folder_use_filtered_cursor(self):
        fs = VirtualFS({'files': {'one/a.txt': {'a:1'}, 'two/b.txt': {'b:1'}}})
        folder = Path(self.storage.name) / 'mapped folder'
        folder.mkdir()
        file = folder / 'b.txt'
        file.touch()
        locations = {'/two': str(folder), '/two/b.txt': str(file)}
        with create_pipe_input() as pipe, patch.object(tui, 'get_real_path', side_effect=lambda p: locations.get(p, p)):
            browser = tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
            browser.bookmarks = ['/one/a.txt', '/two', '/two/b.txt']
            browser.bookmark_tags = {'/two': {'1'}, '/two/b.txt': {'1'}}
            menu = tui.BookmarksView(browser)
            browser.push(menu)
            menu.set_tab('1')
            task = asyncio.create_task(browser.app.run_async())

            async def send(keys):
                pipe.send_text(keys)
                await asyncio.sleep(.12)

            try:
                with patch.object(browser, 'copy_text') as copy, patch('sys.platform', 'linux'), \
                     patch.object(tui.subprocess, 'run') as run, patch('vfs.desktop.activate_file_manager'), \
                     patch('vfs.desktop.reveal_file') as reveal:
                    await send('\x18\x06')
                    copy.assert_called_once_with(str(folder))
                    self.assertEqual(run.call_args.args[0], ['xdg-open', str(folder)])
                    await send(' \x1b[B\x18\x06')
                    copy.assert_called_with(str(file))
                    reveal.assert_called_once_with(str(file))
                    self.assertEqual(menu.marked, {'/two'})
                    menu.set_tab('')
                    menu.set_tab('9')
                    await send('\x18\x06')
                    self.assertEqual(copy.call_count, 2)
                    self.assertEqual(run.call_count, 1)
                    self.assertEqual(reveal.call_count, 1)
                    self.assertIs(browser.screen_stack[-1][0], menu)
            finally:
                browser.app.exit()
                await task

    async def test_repeat_motion_previews_only_after_last_key(self):
        paths = [f'/one/{n}.txt' for n in range(5)]
        fs = VirtualFS({'files': {p[1:]: {'same:3'} for p in paths}})
        with create_pipe_input() as pipe, patch.object(fs, 'start_in_current_directory'):
            browser = tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
            browser.bookmarks = paths
            menu = tui.BookmarksView(browser)
            browser.push(menu)
            task = asyncio.create_task(browser.app.run_async(set_exception_handler=False))
            try:
                await asyncio.sleep(.08)
                with patch.object(menu, 'load_preview', wraps=menu.load_preview) as load:
                    pipe.send_text('\x1b[B' * 4)
                    await asyncio.sleep(.1)
                    self.assertEqual(menu.current(), paths[4])
                    self.assertEqual(menu.path.text, browser.display_path(paths[4]))
                    self.assertEqual([c.args[0] for c in load.call_args_list], paths[1:3])
                    pipe.send_text(' ')
                    await asyncio.sleep(.14)
                    self.assertEqual(menu.marked, {paths[4]})
                    self.assertEqual(load.call_count, 2)
                    await asyncio.sleep(.14)
                    self.assertEqual([c.args[0] for c in load.call_args_list], [paths[1], paths[2], paths[4]])
                    self.assertEqual(json.loads(self.bookmark_file.read_text())['selected_index'], 4)
                    pipe.send_text('\x1b[A' * 3)
                    await asyncio.sleep(.08)
                    self.assertEqual(load.call_args.args[0], paths[2])
                    self.assertEqual(menu.current(), paths[1])
                    menu.close()
                    await asyncio.sleep(.25)
                    self.assertEqual(load.call_count, 5)
                    self.assertEqual(json.loads(self.bookmark_file.read_text())['selected_index'], 1)
            finally:
                browser.app.exit()
                await task

    async def test_restore_tab_after_opening_file_and_directory(self):
        fs = VirtualFS({'files': {'one/a.txt': {'a:1'}, 'two/b.txt': {'b:1'}}})
        with create_pipe_input() as pipe, patch.object(fs, 'start_in_current_directory'):
            browser = tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
            browser.bookmarks = ['/one', '/two/b.txt', '/one/a.txt']
            browser.bookmark_tags = {'/one': {'2'}, '/two/b.txt': {'3'}}
            menu = tui.BookmarksView(browser)
            browser.push(menu)
            menu.toggle_labels()
            for tab, path in [('2', '/one'), ('3', '/two/b.txt'), ('u', '/one/a.txt')]:
                menu.set_tab(tab)
                menu.choose()
                self.assertFalse(browser.screen_stack)
                self.assertEqual(fs.pwd() if tab == '2' else browser.selected_path(), path)
                menu = tui.BookmarksView(browser)
                browser.push(menu)
                self.assertEqual(menu.tab, tab)
                self.assertEqual(menu.visible, [path])
                self.assertEqual(menu.current(), path)
            menu.set_tab('')
            self.assertNotIn('selected_tab', json.loads(self.bookmark_file.read_text()))
            menu.toggle_labels()
            menu.set_tab('2')
            menu.set_tab('3')
            menu.choose()
            self.assertEqual(tui.BookmarksView(browser).tab, '23')

    async def test_remember_multi_groups_and_filtered_cursor(self):
        paths = ['/other', '/nine', '/gap', '/one', '/both']
        self.bookmark_file.write_text(json.dumps({
            'bookmarks': paths, 'tags': {'/nine': '9', '/one': '1', '/both': '19'},
        }))
        with create_pipe_input() as pipe:
            def reopen():
                return tui.BookmarksView(tui.DriveBrowser(VirtualFS({'files': {}}), input=pipe, output=DummyOutput()))

            menu = reopen()
            menu.set_tab('9')
            menu.set_tab('1')
            menu.table.move(1)
            self.assertEqual(menu.current(), '/one')
            self.assertEqual(tui.BookmarksView(menu.browser).tab, '91')
            menu = reopen()
            self.assertEqual(menu.visible, ['/nine', '/one', '/both'])
            self.assertEqual(menu.current(), '/one')
            menu.toggle_labels()
            menu.set_tab('9')
            menu = reopen()
            self.assertFalse(menu.show_tags)
            self.assertEqual(menu.tab, '9')
            menu.toggle_labels()
            self.assertEqual(menu.tab, '91')
            menu.set_tab('')
            self.assertEqual(reopen().visible, paths)
            menu.set_tab('u')
            menu.set_tab('9')
            menu = reopen()
            self.assertEqual(menu.visible, ['/other', '/nine', '/gap', '/both'])
            menu.set_tab('9')
            self.assertEqual(menu.visible, ['/other', '/gap'])
            menu.mark('+')
            menu.toggle_tag('2')
            self.assertFalse(menu.visible)
            self.assertFalse(menu.marked)
            self.assertEqual(reopen().visible, [])
            self.assertNotIn('u', set().union(*menu.browser.bookmark_tags.values()))

    async def test_bookmark_tabs_without_ctrl_digits(self):
        from types import SimpleNamespace
        paths = [f'/dir/file{d}' for d in '123456789']
        self.bookmark_file.write_text(tui.json.dumps({
            'bookmarks': paths,
            'tags': {path: path[-1] for path in paths},
        }))
        with create_pipe_input() as pipe:
            output = DummyOutput()
            writes = []
            output.write_raw = writes.append
            browser = tui.DriveBrowser(VirtualFS({'files': {}}), input=pipe, output=output)
            menu = tui.BookmarksView(browser)
            browser.push(menu)
            keys = {getattr(key, 'value', key) for binding in menu.keys.bindings for key in binding.keys}
            self.assertTrue(keys.isdisjoint({prefix + d for prefix in ('c-', 'c-s-') for d in '123456789'}))
            self.assertTrue(keys.isdisjoint({'c-@', 'c-\\', 'c-]', 'c-^', 'c-_', 'c-h'}))
            task = asyncio.create_task(browser.app.run_async())

            async def send(keys):
                pipe.send_text(keys)
                await asyncio.sleep(.08)

            try:
                await asyncio.sleep(.1)
                event = SimpleNamespace(event_type=tui.MouseEventType.MOUSE_UP, button=tui.MouseButton.LEFT)
                for index, (_, _, handler) in enumerate(menu.tabs()[:10]):
                    menu.set_tab('')
                    handler(event)
                    self.assertEqual(menu.visible, [paths[index - 1]] if index else paths)
                await send('8')
                self.assertEqual(menu.visible, paths[7:])
                menu.tabs()[9][2](event)
                self.assertEqual(menu.visible, paths[7:8])
                await send('8')
                self.assertEqual(menu.visible, paths)
                await send('19`')
                self.assertEqual(menu.visible, paths[8:])
                await send('2')
                self.assertEqual(menu.visible, paths[1:2])
                menu.tabs()[11][2](event)
                self.assertTrue(menu.show_tags)
                self.assertEqual(menu.visible, [paths[0], paths[8]])
                for index in (1, 9, 11):
                    self.assertEqual(menu.tabs()[index][0], 'bg:#000000 fg:#ffffff bold')
                await send('0\x1b[1;2D\x1b[1;2D\x1b[1;2D*')
                self.assertEqual(menu.marked, {paths[7]})
                self.assertTrue(all('fg:#ffd700' in style for style, _ in menu.rows()[0]))
                self.assertNotIn('*', ''.join(text for _, text in menu.rows()[0]))
                await send('*u')
                self.assertFalse(menu.marked)
                self.assertEqual(menu.tab, '8u')
                menu.tabs()[10][2](event)
                self.assertEqual(menu.tab, '8')
                await send('0')
                self.assertEqual(menu.visible, paths)
                await send('h')
                view = browser.screen_stack[-1][0]
                labels = [entry.key for entry in view.entries]
                self.assertEqual(len(labels), len(set(labels)))
                self.assertEqual({label for label in labels if label.startswith('Ctrl+')}, {'Ctrl+X', 'Ctrl+F'})
                view.select(labels.index('1–9'))
                await send('\r')
                self.assertEqual([entry.key for entry in view.filtered], list('123456789'))
                await send('h')
                for editor in [menu.number, menu.path]:
                    browser.app.layout.focus(editor)
                    editor.text = '123'
                    editor.buffer.cursor_position = 3
                    await send('\x7f\x08')
                    self.assertEqual(editor.text, '1')
                    self.assertEqual(menu.tab, '')
                self.assertEqual(browser.bookmark_tags, {p: {p[-1]} for p in paths})
                self.assertNotIn('\x1b[>1u', writes)
                self.assertNotIn('\x1b[>4;2m', writes)
            finally:
                browser.app.exit()
                await task

    async def test_jump_skips_sibling_directory_bookmarks(self):
        paths = ['/home/file', '/home/www/a', '/home/www/b', '/home/www/c',
                 '/home/src/bin', '/home/src/docs']
        fs = VirtualFS({'files': {p[1:] + '/item': {'same:3'} for p in paths[1:]}})
        with create_pipe_input() as pipe:
            browser = tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
            browser.bookmarks = paths
            browser.bookmark_index = 2
            menu = tui.BookmarksView(browser)
            self.assertTrue(fs.get_from_path(paths[2]).is_dir)
            menu.jump_folder(1)
            self.assertEqual(menu.current(), paths[4])
            menu.jump_folder(-1)
            self.assertEqual(menu.current(), paths[3])
            menu.jump_folder(-1)
            self.assertEqual(menu.current(), paths[0])

    async def test_search_filter_and_number_width(self):
        paths = [f'/bjqpx/{i}.txt' for i in range(12)]
        paths[4] = '/other/4.txt'
        fs = VirtualFS({'files': {p[1:]: {'same:3'} for p in paths}})
        with create_pipe_input() as pipe:
            browser = tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
            browser.bookmarks = paths.copy()
            task = asyncio.create_task(browser.app.run_async())

            async def send(keys):
                pipe.send_text(keys)
                await asyncio.sleep(.12)

            try:
                await send('j')
                menu = browser.screen_stack[-1][0]
                self.assertEqual(menu.rows()[0][1][1], ' 1. ')
                await send('v')
                self.assertEqual(menu.rows()[0][1][1], ' 1. ')
                await send('/1.TXT')
                self.assertEqual(menu.current(), paths[1])
                self.assertEqual(menu.visible, paths)
                await send('\x1b[B')
                self.assertEqual(menu.current(), paths[11])
                await send('\x1b[Bz\r')
                self.assertTrue(menu.no_match)
                self.assertTrue(browser.app.layout.has_focus(menu.query))
                await send('\x7f\r')
                self.assertFalse(browser.screen_stack)
                self.assertEqual(browser.selected_path(), paths[1])
                await send('j')
                menu = browser.screen_stack[-1][0]
                await send('fbjqpx/1')
                self.assertEqual(menu.visible, [paths[1], *paths[10:]])
                await send('z\r')
                self.assertFalse(menu.visible)
                self.assertTrue(browser.app.layout.has_focus(menu.query))
                await send('\x7f\t')
                self.assertEqual(menu.visible, [paths[1], *paths[10:]])
                await send('\x1b')
                await asyncio.sleep(.55)
                self.assertEqual(menu.visible, paths)
                self.assertEqual(menu.current(), paths[1])
                browser.bookmarks.append('/other')
                await send('fother\x1b[B\r')
                self.assertFalse(browser.screen_stack)
                self.assertEqual(fs.pwd(), '/other')
                self.assertEqual(browser.bookmarks[browser.bookmark_index], '/other')
            finally:
                browser.app.exit()
                await task

    async def test_tag_tabs_folder_keys_and_selection(self):
        paths = ['/one/a.txt', '/one/b.txt', '/two/c.txt', '/three/d.txt']
        fs = VirtualFS({'files': {p[1:]: {'same:3'} for p in paths}})
        with create_pipe_input() as pipe:
            browser = tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
            browser.bookmarks = paths.copy()
            task = asyncio.create_task(browser.app.run_async())

            async def send(keys):
                pipe.send_text(keys)
                await asyncio.sleep(.08)

            try:
                await send('j')
                menu = browser.screen_stack[-1][0]
                await send('\x1b[1;2B')
                self.assertEqual(menu.current(), paths[2])
                await send('\x1b[1;2A')
                self.assertEqual(menu.current(), paths[1])
                await send('\x1b[1;2A')
                self.assertEqual(menu.current(), paths[1])  # No previous folder.
                await send('\x1b[1;2B')
                self.assertEqual(menu.current(), paths[2])
                await send('\x1b[1;2A')
                self.assertEqual(menu.current(), paths[1])
                self.assertEqual(menu.rows()[0][3][1], ' ' * 10)
                await send('\x1b1\x1b2\x1b3\x1b3')
                self.assertEqual(browser.bookmark_tags[paths[1]], {'1', '2'})
                await send('v')
                self.assertFalse(menu.show_tags)
                self.assertEqual(menu.rows()[0][3][1], '  ')
                self.assertEqual(menu.rows()[1][3][1], ' 1')
                self.assertFalse(json.loads(self.bookmark_file.read_text())['show_tags'])
                await send('h')
                self.assertIsInstance(browser.screen_stack[-1][0], tui.HelpView)
                await send('h')
                await send('\x1bOP')
                self.assertIsInstance(browser.screen_stack[-1][0], tui.HelpView)
                await send('\x1bOP')
                await send('!')
                self.assertEqual(menu.marked, {paths[1]})
                await send('!')
                self.assertFalse(menu.marked)
                await send('\x1b[2~ ')
                self.assertEqual(menu.marked, set(paths[1:3]))
                await send('\x1b[B\x1b3')
                self.assertEqual(menu.current(), paths[3])
                self.assertEqual(browser.bookmark_tags, {paths[1]: set('123'), paths[2]: {'3'}})
                self.assertEqual(json.loads(self.bookmark_file.read_text())['tags'],
                                 {paths[1]: '123', paths[2]: '3'})
                await send('\x1b1')
                self.assertEqual(browser.bookmark_tags, {paths[1]: set('23'), paths[2]: {'3'}})
                self.assertEqual(menu.marked, set(paths[1:3]))
                # Add 1 to the lower row, then mark bottom-up with the cursor below both.
                await send('-\x1b[A\x1b1 \x1b[A \x1b[B\x1b[B')
                self.assertEqual(browser.bookmark_tags, {paths[1]: set('23'), paths[2]: set('13')})
                await send('\x1b1')
                self.assertEqual(json.loads(self.bookmark_file.read_text())['tags'],
                                 {paths[1]: '123', paths[2]: '13'})
                await send('-\x1b[A\x1b1\x1b[A\x1b[1;2C')
                self.assertEqual(menu.visible, [paths[1]])
                self.assertFalse(menu.marked)
                await send('\x1b[1;2D')
                self.assertEqual(menu.visible, paths)
                await send('\x1b[1;2C')
                self.assertEqual(menu.visible, [paths[1]])
                await send('0\x1b[1;2D')
                self.assertEqual(menu.tab, 'u')
                await send('0\x1b[1;2C\x1b[1;2C\x1b[1;2C')
                self.assertEqual(menu.visible, paths[1:3])
                await send('+i')
                self.assertFalse(menu.marked)
                await send('+-')
                self.assertFalse(menu.marked)
                with patch.object(tui, 'get_real_path', side_effect=lambda p: '/' if p == paths[2] else '/missing-drive-test'):
                    all_drives = [('class:green', '●'), ('class:red', '●'), ('', ' all drives')]
                    self.assertEqual(menu.tabs()[-3:], all_drives)
                    await send('o')
                    self.assertEqual(menu.visible, [paths[2]])
                    self.assertEqual(menu.tabs()[-2:], [('class:green', '●'), ('', ' online only')])
                    self.assertNotIn(('class:red', '●'), menu.tabs())
                    with create_pipe_input() as other:
                        reopened = tui.DriveBrowser(fs, input=other, output=DummyOutput())
                        self.assertEqual(tui.BookmarksView(reopened).visible, [paths[2]])
                    await send('o')
                    self.assertEqual(menu.tabs()[-3:], all_drives)
                    self.assertNotIn('online_only', json.loads(self.bookmark_file.read_text()))
                with create_pipe_input() as other:
                    restored = tui.DriveBrowser(fs, input=other, output=DummyOutput())
                    self.assertEqual(restored.bookmark_tags[paths[1]], set('123'))
                    self.assertFalse(tui.BookmarksView(restored).show_tags)
                await send('v')
                self.assertTrue(json.loads(self.bookmark_file.read_text()).get('show_tags', True))
                self.assertEqual(menu.visible, paths)
                await send('3')
                with patch.dict(browser.bookmark_tags, {paths[2]: set('239')}):
                    self.assertEqual([row[3][1] for row in menu.rows()], [' 123      ', '  23     9'])
                await send('+\x1b[3~')
                self.assertEqual(browser.bookmarks, [paths[0], paths[3]])
                self.assertFalse(browser.bookmark_tags)
                await send('0')
                self.assertEqual(menu.visible, browser.bookmarks)
            finally:
                browser.app.exit()
                await task

    async def test_preview_bookmark_button_targets_displayed_item(self):
        from types import SimpleNamespace
        fs = VirtualFS({'files': {'one/a.txt': {'same:3'}, 'two/b.txt': {'other:3'}}})
        fs.enter('one')
        with create_pipe_input() as pipe, patch.object(fs, 'start_in_current_directory'):
            browser = tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
            node = fs.get_from_path('/two/b.txt')
            browser.show_info(preview_node=node)
            event = SimpleNamespace(event_type=tui.MouseEventType.MOUSE_UP,
                                    button=tui.MouseButton.LEFT)
            fragments = browser.preview_bookmark_fragments()
            self.assertEqual(fragments[1][:2], ('#888888', 'B'))
            self.assertEqual(''.join(fragment[1] for fragment in fragments), '● B b.txt')
            fragments[1][2](event)
            self.assertEqual(browser.bookmarks, ['/two/b.txt'])
            self.assertEqual(browser.preview_bookmark_fragments()[1][:2], ('#00ffff bold', 'B'))
            self.assertIn('/two/b.txt', self.bookmark_file.read_text())
            browser.click_preview_bookmark(event)
            self.assertEqual(browser.bookmarks, [])
            self.assertEqual(browser.preview_bookmark_fragments()[1][:2], ('#888888', 'B'))

    # VERIFY KEYS AND DUPLICATE [
    async def test_keys_and_duplicate(self):
        fs = VirtualFS({'files': {'one/a.txt': {'same:3'}, 'two/b.txt': {'same:3'}}, 'hashes': {'same:3': {'one/a.txt', 'two/b.txt'}}})
        fs.enter('one')
        with create_pipe_input() as pipe, patch.object(fs, 'start_in_current_directory'):
            browser = tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
            task = asyncio.create_task(browser.app.run_async())
            # SEND KEYBOARD INPUT TO THE RUNNING TEST APPLICATION [
            async def send(keys):
                pipe.send_text(keys)
                await asyncio.sleep(.08)
            # SEND KEYBOARD INPUT TO THE RUNNING TEST APPLICATION ]
            try:
                await asyncio.sleep(.03)
                for view in [None, tui.HelpView(browser, 'Help', ['help']), tui.ActionsView(browser)]:
                    if view:
                        browser.push(view)
                    if not browser.bookmarks:
                        await send('b')
                    await send('b')
                    self.assertEqual(browser.bookmarks, [])
                    await send('b')
                    self.assertEqual(browser.bookmarks, ['/one'])
                    await send('j')
                    await send('\r')
                    self.assertFalse(browser.screen_stack)
                    self.assertEqual(fs.pwd(), '/one')
                scanner = tui.ScannerView(browser, startup=False)
                with patch.object(scanner, 'start'):
                    browser.push(scanner)
                browser.app.layout.focus(scanner.limit)
                await send('b')
                self.assertEqual(browser.bookmarks, [])
                await send('b')
                await send('j')
                await send('\r')
                for _ in range(100):
                    if not browser.screen_stack:
                        break
                    await asyncio.sleep(.01)
                self.assertFalse(browser.screen_stack)
                self.assertEqual(browser.bookmarks, ['/one'])
                await send('j')
                menu = browser.screen_stack[-1][0]
                await send('b')
                self.assertIn('No bookmarks', menu.list.text)
                menu.path.text = '/one'
                menu.save()
                self.assertIn('1. /one', menu.list.text)
                await send('\r')
                browser.refresh('a.txt')
                browser.open()
                self.assertTrue(browser.info_paths)
                row, path = next((row, path) for row, path in browser.info_paths.items()
                                 if path == '/two/b.txt')
                browser.app.layout.focus(browser.info)
                browser.info.buffer.cursor_position = browser.info.buffer.document.translate_row_col_to_index(row, 0)
                self.assertEqual(browser.selected_path(), path)
                await send('\r')
                self.assertEqual(fs.pwd(), '/two')
                self.assertEqual(browser.current_name(), 'b.txt')
            finally:
                browser.app.exit()
                await task
    # VERIFY KEYS AND DUPLICATE ]
    # VERIFY FILE BOOKMARK PREVIEW EDIT REMOVE AND JUMP [
    async def test_file_bookmark_preview_edit_remove_and_jump(self):
        fs = VirtualFS({'files': {'one/a.txt': {'same:3'}, 'two/b.txt': {'same:3'}},
                        'hashes': {'same:3': {'one/a.txt', 'two/b.txt'}}})
        fs.enter('one')
        with create_pipe_input() as pipe, patch.object(fs, 'start_in_current_directory'):
            browser = tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
            browser.refresh('a.txt')
            task = asyncio.create_task(browser.app.run_async())
            # SEND KEYBOARD INPUT TO THE RUNNING TEST APPLICATION [
            async def send(keys):
                pipe.send_text(keys)
                await asyncio.sleep(.08)
            # SEND KEYBOARD INPUT TO THE RUNNING TEST APPLICATION ]
            try:
                await asyncio.sleep(.03)
                await send('b')
                self.assertEqual(browser.bookmarks, ['/one/a.txt'])
                await send('j')
                menu = browser.screen_stack[-1][0]
                self.assertIn('/one/a.txt', menu.details.text)
                self.assertIn('Size:', menu.details.text)
                await send('e')
                menu.path.text = '/two/b.txt'
                await send('\r')
                self.assertEqual(browser.bookmarks, ['/two/b.txt'])
                self.assertIn('/two/b.txt', menu.details.text)
                await send('\r')
                self.assertEqual(fs.pwd(), '/two')
                self.assertEqual(browser.current_name(), 'b.txt')
                self.assertIn('/two/b.txt', browser.info.text)
                await send('j')
                await send('\x1b[3~')
                self.assertEqual(browser.bookmarks, [])
            finally:
                browser.app.exit()
                await task
    # VERIFY FILE BOOKMARK PREVIEW EDIT REMOVE AND JUMP ]
    # VERIFY LOCAL TEXT AND IMAGE PREVIEWS [
    async def test_local_text_and_image_previews(self):
        import tempfile
        from PIL import Image
        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe:
            root = Path(directory)
            text = root / 'note.txt'
            text.write_text('Bookmark preview content\n', encoding='utf-8')
            image = root / 'picture.png'
            Image.new('RGB', (8, 6), 'red').save(image)
            browser = tui.DriveBrowser(VirtualFS({'files': {}}), path=directory,
                                       input=pipe, output=DummyOutput())
            browser.refresh(text.name)
            browser.toggle_bookmark()
            self.assertEqual(browser.bookmarks, [str(text)])
            menu = tui.BookmarksView(browser)
            browser.push(menu)
            self.assertIn('Bookmark preview content', menu.details.text)
            menu.path.text = str(image)
            menu.save()
            self.assertIn('Image: 8 x 6', menu.details.text)
            menu.path.text = '/missing/bookmark'
            menu.save()
            self.assertEqual(browser.bookmarks, [str(image)])
            self.assertIn('existing absolute VFS path', menu.details.text)
    # VERIFY LOCAL TEXT AND IMAGE PREVIEWS ]
    # VERIFY BOOKMARK MARKER IN TABLE AND GRID UPDATES AFTER EDITS [
    async def test_bookmark_marker_in_table_and_grid_updates_after_edits(self):
        fs = VirtualFS({'files': {'one/a.txt': {'same:3'}, 'one/picture.png': {'image:4'}}})
        fs.enter('one')
        with create_pipe_input() as pipe, patch.object(fs, 'start_in_current_directory'):
            browser = tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
            browser.refresh('a.txt')
            # RENDERED FOR TEST BOOKMARK MARKER IN TABLE AND GRID UPDATES AFTER EDITS [
            def rendered():
                content = browser.control.create_content(60, 24)
                fragments = [part for i in range(content.line_count) for part in content.get_line(i)]
                markers = [(style, text) for style, text in fragments if text == 'B']
                if browser.bookmarks:
                    self.assertTrue(markers)
                    for style, _ in markers:
                        attrs = browser.style().get_attrs_for_style_str(style)
                        self.assertEqual(attrs.color, '00ffff')
                        self.assertTrue(attrs.bold)
                return '\n'.join(''.join(part[1] for part in content.get_line(i))
                                 for i in range(content.line_count))
            # RENDERED FOR TEST BOOKMARK MARKER IN TABLE AND GRID UPDATES AFTER EDITS ]
            for mode in (1, 2, 3):
                browser.display_mode = mode
                browser.refresh('a.txt')
                browser.toggle_bookmark()
                self.assertIn('B 📄 ' + 'a.txt', rendered())
                browser.toggle_bookmark()
                self.assertNotIn('B 📄 ' + 'a.txt', rendered())
            browser.graphics_mode = True
            browser.toggle_bookmark()
            self.assertIn('B ' + 'a.txt', rendered())
            menu = tui.BookmarksView(browser)
            browser.push(menu)
            menu.path.text = '/one/picture.png'
            menu.save()
            self.assertNotIn('B ' + 'a.txt', rendered())
            self.assertIn('B ' + tui.fit_filename('picture.png', browser.grid_tile_width - 4), rendered())
            menu.remove()
            self.assertNotIn('B ' + tui.fit_filename('picture.png', browser.grid_tile_width - 4), rendered())
    # VERIFY BOOKMARK MARKER IN TABLE AND GRID UPDATES AFTER EDITS ]
    # VERIFY PERSISTENCE AFTER NEW BROWSER [
    async def test_persistence_after_new_browser(self):
        # BUILD A BROWSER TEST FIXTURE [
        def make():
            fs = VirtualFS({'files': {'one/a.txt': {'same:3'}}})
            fs.enter('one')
            with patch.object(fs, 'start_in_current_directory'):
                return tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
        # BUILD A BROWSER TEST FIXTURE ]
        with create_pipe_input() as pipe:
            browser = make()
            browser.refresh('a.txt')
            browser.toggle_bookmark()
            restored = make()
            self.assertEqual(restored.bookmarks, ['/one/a.txt'])
            menu = tui.BookmarksView(restored)
            restored.push(menu)
            menu.remove()
            self.assertEqual(make().bookmarks, [])
    # VERIFY PERSISTENCE AFTER NEW BROWSER ]
    # VERIFY BOOKMARK VIDEO USES QUICKVIEW PLAYER AND CONTROLS [
    async def test_bookmark_video_uses_quickview_player_and_controls(self):
        from queue import Queue
        from types import SimpleNamespace
        from unittest.mock import Mock
        fs = VirtualFS({'files': {'one/clip.mov': {'video:3'}, 'one/a.txt': {'text:3'}}})
        fs.enter('one')
        with create_pipe_input() as pipe, patch.object(fs, 'start_in_current_directory'):
            browser = tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
            browser.bookmarks = ['/one/clip.mov', '/one/a.txt']
            fake = SimpleNamespace(events=Queue(), thread=Mock(), start=Mock(), close=Mock(), seek=Mock())
            poster = {'native': None, 'lines': [[('', 'POSTER')]], 'record': {'file_id': '/one/clip.mov'}}
            full_info = fs.get_full_info
            online = patch.object(fs, 'get_full_info', side_effect=lambda node: dict(full_info(node), exists=True))
            with online, patch.object(tui, 'VideoPreview', return_value=fake), patch.object(tui, 'prepare_grid_thumbnail', return_value=poster):
                menu = tui.BookmarksView(browser)
                browser.push(menu)
                task = asyncio.create_task(browser.app.run_async())
                try:
                    await asyncio.sleep(.08)
                    self.assertEqual(browser.video_path, '/one/clip.mov')
                    fake.start.assert_not_called()
                    browser.app.layout.focus(browser.play_button)
                    pipe.send_text('\r')
                    await asyncio.sleep(.08)
                    fake.start.assert_called_once()
                    fake.events.put(('frame', {'native': None, 'lines': [[('', 'FRAME')]], '_duration': 30}))
                    await asyncio.sleep(.08)
                    self.assertIn('FRAME', browser.video_area.text)
                    browser.seek_video(5)
                    fake.seek.assert_called_with(5)
                    browser.app.layout.focus(menu.table)
                    pipe.send_text('\x1b[B')
                    await asyncio.sleep(.08)
                    fake.close.assert_called()
                    self.assertIsNone(browser.video_player)
                    self.assertIn('/one/a.txt', menu.details.text)
                    menu.close()
                    self.assertFalse(browser.screen_stack)
                finally:
                    browser.app.exit()
                    await task
    # VERIFY BOOKMARK VIDEO USES QUICKVIEW PLAYER AND CONTROLS ]
    # VERIFY PARENT ROW BOOKMARKS CURRENT DIRECTORY AND MARKS IT [
    async def test_parent_row_bookmarks_current_directory_and_marks_it(self):
        fs = VirtualFS({'files': {'one/child/a.txt': {'same:3'}}})
        fs.enter('one')
        fs.enter('child')
        with create_pipe_input() as pipe, patch.object(fs, 'start_in_current_directory'):
            browser = tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
            browser.refresh('..')
            self.assertEqual(browser.current_name(), '..')
            task = asyncio.create_task(browser.app.run_async())
            try:
                await asyncio.sleep(.03)
                pipe.send_text('b')
                await asyncio.sleep(.08)
                self.assertEqual(browser.bookmarks, ['/one/child'])
                for graphics in (False, True):
                    browser.graphics_mode = graphics
                    content = browser.control.create_content(60, 24)
                    line = ''.join(part[1] for part in content.get_line(0))
                    self.assertIn('B', line)
                    self.assertIn('..', line)
                browser.graphics_mode = False
                browser.bookmarks = ['/one']  # Parent is a different bookmark.
                content = browser.control.create_content(60, 24)
                self.assertNotIn('B', ''.join(part[1] for part in content.get_line(0)))
                browser.bookmarks = ['/one/child']
                pipe.send_text('b')
                await asyncio.sleep(.08)
                self.assertEqual(browser.bookmarks, [])
            finally:
                browser.app.exit()
                await task
    # VERIFY PARENT ROW BOOKMARKS CURRENT DIRECTORY AND MARKS IT ]
    # VERIFY CURSOR RESTORED ON REOPEN RESTART AND DELETION [
    async def test_cursor_restored_on_reopen_restart_and_deletion(self):
        import json
        fs = VirtualFS({'files': {'one/a.txt': {'a:3'}, 'one/b.txt': {'b:3'}}})
        fs.enter('one')
        with create_pipe_input() as pipe, patch.object(fs, 'start_in_current_directory'):
            # Legacy list files still load.
            self.bookmark_file.write_text(json.dumps(['/one/a.txt', '/one/b.txt']))
            # BUILD A BROWSER TEST FIXTURE [
            def make():
                return tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
            # BUILD A BROWSER TEST FIXTURE ]
            browser = make()
            menu = tui.BookmarksView(browser)
            browser.push(menu)
            menu.table.move(1)
            self.assertEqual(browser.bookmark_index, 1)
            menu.close()
            reopened = tui.BookmarksView(browser)
            browser.push(reopened)
            self.assertEqual(reopened.table.index, 1)
            self.assertIn('/one/b.txt', reopened.details.text)
            restarted = make()
            restored = tui.BookmarksView(restarted)
            restarted.push(restored)
            self.assertEqual(restored.table.index, 1)
            restored.remove()
            self.assertEqual(restored.table.index, 0)
            self.assertEqual(make().bookmark_index, 0)
            restarted.go_bookmark(0)
            self.assertEqual(make().bookmark_index, 0)
    # VERIFY CURSOR RESTORED ON REOPEN RESTART AND DELETION ]
    # VERIFY CONFIG ALIAS BOOKMARK LOADING EDITING AND NAVIGATION [
    async def test_equal_panes_and_live_online_markers(self):
        from prompt_toolkit.data_structures import Size

        class Output(DummyOutput):
            size = Size(rows=30, columns=120)

            def get_size(self):
                return self.size

        root = Path(self.storage.name) / 'mounted'
        root.mkdir()
        target = root / ('long-name-' * 15 + '.txt')
        target.write_text('preview content')
        with patch.dict(tui.aliases, {'disk': str(root)}, clear=True), create_pipe_input() as pipe:
            fs = VirtualFS({'files': {}})
            output = Output()
            browser = tui.DriveBrowser(fs, path=str(root), input=pipe, output=output)
            browser.bookmarks = ['/disk/' + target.name, '/disk/missing.txt', '/disk']
            menu = tui.BookmarksView(browser)
            browser.push(menu)
            task = asyncio.create_task(browser.app.run_async())
            try:
                for columns in (120, 80, 121):
                    output.size = Size(rows=30, columns=columns)
                    with patch.object(browser.app.renderer, 'erase') as erase:
                        for _ in range(5):
                            browser.app._on_resize()
                        erase.assert_not_called()
                    await asyncio.sleep(.1)
                    positions = browser.app.renderer._last_screen.visible_windows_to_write_positions
                    left_window = next(w for w in positions if w.content is menu.table)
                    left = positions[left_window]
                    right = positions[menu.details.window]
                    self.assertLessEqual(abs(left.width - right.width), 1)
                    self.assertLessEqual(abs(left.width - (columns // 2 - 2)), 1)
                rows = menu.rows()
                self.assertIn(('class:green', '●'), rows[0])
                self.assertIn(('class:red', '●'), rows[1])
                self.assertIn(('class:green', '●'), rows[2])
                target.unlink()
                self.assertIn(('class:red', '●'), menu.rows()[0])
                target.write_text('back online')
                self.assertIn(('class:green', '●'), menu.rows()[0])
                self.assertEqual(browser.bookmarks[0], '/disk/' + target.name)
            finally:
                browser.app.exit()
                await task

    async def test_config_alias_bookmark_loading_editing_and_navigation(self):
        import json
        root = Path(self.storage.name) / 'mounted disk'
        root.mkdir()
        file = root / 'clip.txt'
        file.write_text('alias preview')
        mappings = {'/report/old-disk': {'local': str(root), 'alias': 'disk'}}
        with patch.dict(tui.aliases, {'disk': str(root)}, clear=True), \
                patch.dict(tui.prefixes, mappings, clear=True), create_pipe_input() as pipe:
            self.bookmark_file.write_text(json.dumps({'bookmarks': ['/report/old-disk/clip.txt', str(file)],
                                                     'selected_index': 0}))
            fs = VirtualFS({'files': {}})
            browser = tui.DriveBrowser(fs, path=str(root), input=pipe, output=DummyOutput())
            self.assertEqual(browser.bookmarks, ['/disk/clip.txt'])
            task = asyncio.create_task(browser.app.run_async())
            try:
                await asyncio.sleep(.03)
                pipe.send_text('j')
                await asyncio.sleep(.08)
                menu = browser.screen_stack[-1][0]
                self.assertIn('alias preview', menu.details.text)
                menu.path.text = str(file)
                menu.save()
                self.assertEqual(browser.bookmarks, ['/disk/clip.txt'])
                pipe.send_text('\r')
                await asyncio.sleep(.08)
                self.assertFalse(browser.screen_stack)
                self.assertEqual(fs.pwd(), '/disk')
                self.assertEqual(browser.current_name(), 'clip.txt')
            finally:
                browser.app.exit()
                await task
    # VERIFY CONFIG ALIAS BOOKMARK LOADING EDITING AND NAVIGATION ]
    # VERIFY UNAVAILABLE BOOKMARK STAYS OPEN AND ALIAS BOUNDARIES [
    async def test_unavailable_bookmark_stays_open_and_alias_boundaries(self):
        with patch.dict(tui.aliases, {'disk': '/mount/data', 'nested': '/mount/data/sub'}, clear=True), \
                patch.dict(tui.prefixes, {}, clear=True), create_pipe_input() as pipe:
            self.assertEqual(tui.normalize_bookmark_path('/mount/data/sub/file'), '/nested/file')
            self.assertEqual(tui.normalize_bookmark_path('/mount/database/file'), '/mount/database/file')
            self.assertEqual(tui.normalize_bookmark_path('/disk/sub/file'), '/disk/sub/file')
            fs = VirtualFS({'files': {}})
            with patch.object(fs, 'start_in_current_directory'):
                browser = tui.DriveBrowser(fs, input=pipe, output=DummyOutput())
            browser.bookmarks = ['/disk/definitely-missing-file']
            menu = tui.BookmarksView(browser)
            browser.push(menu)
            menu.choose()
            self.assertIs(browser.screen_stack[-1][0], menu)
            self.assertIn('config.sh', menu.details.text)
            self.assertEqual(fs.pwd(), '/')
    # VERIFY UNAVAILABLE BOOKMARK STAYS OPEN AND ALIAS BOUNDARIES ]
# VERIFY BOOKMARK BEHAVIOR ]
