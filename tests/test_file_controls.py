"""File preview modes, confirmed deletion, live presence and instance exclusion."""
import asyncio
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock

from prompt_toolkit.input import DummyInput, create_pipe_input
from prompt_toolkit.output import DummyOutput
from vfs import VirtualFS
from vfs.instance_lock import DatabaseInstanceLock, DatabaseLockObserver

spec = importlib.util.spec_from_file_location('file_controls', Path(__file__).resolve().parents[1] / 'drive-tui.py')
tui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tui)


class FileControlsTests(unittest.IsolatedAsyncioTestCase):
    async def test_delete_dialog_borders_align_and_width_fits_content(self):
        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe:
            root = Path(directory)
            with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                browser = tui.DriveBrowser(VirtualFS({'files': {}}), path=directory,
                                           input=pipe, output=DummyOutput())
            bound = {tuple(getattr(key, 'value', key) for key in binding.keys)
                     for binding in browser.app.key_bindings.bindings}
            self.assertIn(('c-delete',), bound)
            task = asyncio.create_task(browser.app.run_async(set_exception_handler=False))
            try:
                await asyncio.sleep(.05)
                for view in (tui.QueueRemoveConfirmView(browser, ('/a',)),
                             tui.RemoveDBConfirmView(browser, ('/a',), disk=True),
                             tui.RemoveDBConfirmView(browser, ('/a',))):
                    browser.push(view)
                    await asyncio.sleep(.05)
                    screen = browser.app.renderer.last_rendered_screen
                    size = browser.app.output.get_size()
                    lines = [''.join(screen.data_buffer[y][x].char for x in range(size.columns))
                             for y in range(size.rows)]
                    top = next(y for y, line in enumerate(lines) if '┌' in line and 'Delete' in line)
                    left, right = lines[top].index('┌'), lines[top].index('┐')
                    bottom = next(y for y in range(top + 1, len(lines)) if lines[y][left] == '└')
                    self.assertEqual(lines[bottom][right], '┘')
                    for line in lines[top + 1:bottom]:
                        self.assertIn((line[left], line[right]), [('│', '│'), ('├', '┤')], line)
                    shadow = screen.data_buffer[bottom + 1][right + 2]
                    self.assertIn('class:delete-shadow', shadow.style)
                    for x in (right + 2, right + 3):
                        cell = screen.data_buffer[top + 1][x]
                        for style in browser.styles:
                            attrs = style.get_attrs_for_style_str(cell.style)
                            self.assertEqual(attrs.bgcolor, '171421')
                            self.assertEqual(attrs.color, '5e5c64')
                    self.assertFalse(any(not line[left + 1:right].strip()
                                         for line in lines[top + 1:bottom]))
                    self.assertIn('fg:#ffff55', screen.data_buffer[top][lines[top].index('Delete')].style)
                    self.assertTrue(any('[ Cancel ]' in line for line in lines[top:bottom]))
                    # Resolve actual fragment styles: button.arrow/text can
                    # otherwise override the focused parent window palette.
                    if isinstance(view, tui.RemoveDBConfirmView):
                        focused = next(line for line in lines[top:bottom] if '[ Remove ]' in line)
                        y = lines.index(focused)
                        start = focused.index('[ Remove ]')
                        for x in range(start, start + len('[ Remove ]')):
                            for style in browser.styles:
                                attrs = style.get_attrs_for_style_str(screen.data_buffer[y][x].style)
                                self.assertEqual(attrs.bgcolor, 'ffffff')
                                self.assertEqual(attrs.color, '111111')
                    if isinstance(view, tui.RemoveDBConfirmView) and view.disk:
                        option = next(line for line in lines if 'Remove file now' in line)
                        self.assertEqual(option[left + 1:right].rstrip().endswith('list)'), True)
                        self.assertEqual(len(option[left + 1:right]) - len(option[left + 1:right].rstrip()), 1)
                    view.close()
            finally:
                browser.app.exit()
                await task

    async def test_ctrl_delete_keyboard_confirmation_and_escape_stops_progress(self):
        from threading import Event
        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe:
            root = Path(directory)
            (root / 'folder').mkdir()
            entered, release = Event(), Event()
            with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                browser = tui.DriveBrowser(VirtualFS({'files': {}}), path=directory,
                                           input=pipe, output=DummyOutput())
            browser.refresh('folder', update_info=False)
            app_task = asyncio.create_task(browser.app.run_async(set_exception_handler=False))

            async def until(predicate):
                for _ in range(200):
                    if predicate():
                        return
                    await asyncio.sleep(.01)
                self.fail('Queue dialog keyboard action did not complete')

            def slow_listing(path):
                entered.set()
                release.wait(3)
                return '/fake/folder'

            try:
                await asyncio.sleep(.04)
                pipe.send_text('\x1b[3;5~')
                await until(lambda: bool(browser.screen_stack))
                dialog = browser.screen_stack[-1][0]
                self.assertIsInstance(dialog, tui.QueueRemoveConfirmView)
                self.assertTrue(dialog.delete_files.checked)
                self.assertTrue(dialog.delete_duplicates.checked)
                self.assertTrue(browser.app.layout.has_focus(dialog.submit))
                # Disable selected roots, retaining duplicate traversal for cancellation.
                dialog.delete_files.checked = False
                with patch.object(tui.os.path, 'realpath', side_effect=slow_listing):
                    pipe.send_text('\r')
                    await until(entered.is_set)
                    pipe.send_text('\x1b')
                    await until(lambda: dialog.cancelled)
                    self.assertTrue(dialog.running)
                    release.set()
                    await until(lambda: not dialog.running)
                self.assertIn('Added 0 entries to db (cancelled)', dialog.message)
                pipe.send_text('\r')
                await until(lambda: not browser.screen_stack)
                self.assertEqual(browser.actions, [])
                pipe.send_text('\x1b[3;2~')
                await asyncio.sleep(.08)
                self.assertFalse(browser.screen_stack)
                self.assertEqual(browser.actions, [])
            finally:
                release.set()
                browser.app.exit()
                await app_task

    async def test_bulk_queue_confirmation_counts_and_cancellation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('a', 'b'):
                (root / name).write_text('data')
            browser = self.browser(root)
            browser.scan_selection = {str(root / 'a'), str(root / 'b')}
            browser.confirm_queue_remove()
            dialog = browser.screen_stack[-1][0]
            self.assertEqual(dialog.paths, (str(root / 'a'), str(root / 'b')))
            self.assertFalse(dialog.delete_files.checked)
            self.assertFalse(dialog.delete_duplicates.checked)
            dialog.close()
            self.assertEqual(browser.actions, [])
            browser.confirm_queue_remove()
            dialog = browser.screen_stack[-1][0]
            dialog.delete_files.checked = True
            browser.actions.append(('remove', str(root / 'a')))
            dialog.confirm()
            self.assertIn('Adding to queue...', dialog.message)
            await dialog.task
            self.assertEqual(dialog.added, 1)
            self.assertIn('Added 1 entries to db', dialog.message)
            self.assertTrue((root / 'a').exists())
            self.assertTrue((root / 'b').exists())
            dialog.close()
            browser.actions.clear()
            browser.confirm_queue_remove()
            dialog = browser.screen_stack[-1][0]
            dialog.delete_files.checked = True
            dialog.confirm()
            dialog.close()  # Escape's handler stops before the first addition.
            await dialog.task
            self.assertEqual(browser.actions, [])
            self.assertIn('(cancelled)', dialog.message)
            dialog.close()
            await self.finish(browser)

    async def test_bulk_queue_duplicates_only_and_directory_traversal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'folder').mkdir()
            (root / 'folder' / 'source').write_text('data')
            (root / 'duplicate').write_text('data')
            browser = self.browser(root)
            browser.refresh('folder', update_info=False)
            browser.confirm_queue_remove()
            dialog = browser.screen_stack[-1][0]
            dialog.delete_duplicates.checked = True
            node = browser.vfs.get_from_path(str(root / 'folder' / 'source'))
            node.info['hashinfo'] = 'md5:same:4'
            with patch.object(browser.vfs, 'get_from_path', wraps=browser.vfs.get_from_path) as lookup, \
                    patch.object(browser.vfs, 'get_hash_dups', return_value={node.id, str(root / 'duplicate')}):
                original = lookup._mock_wraps
                lookup.side_effect = lambda path: node if path == node.id else original(path)
                dialog.confirm()
                await dialog.task
            self.assertEqual(browser.actions, [('remove', str(root / 'duplicate'))])
            self.assertEqual(dialog.added, 1)
            dialog.close()
            await self.finish(browser)

    def browser(self, root):
        with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
            return tui.DriveBrowser(VirtualFS({'files': {}}), path=str(root), input=DummyInput(), output=DummyOutput())

    async def finish(self, browser):
        tasks = list(browser.app._background_tasks)
        if tasks:
            await asyncio.wait_for(asyncio.gather(*tasks), 3)

    async def test_preview_defaults_cycle_reset_and_panel_swap(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'a.txt').write_text('hello\x1b[31m\n' * 1000)
            (root / 'b.unknown').write_bytes(bytes(range(256)))
            browser = self.browser(root)
            browser.refresh('a.txt', update_info=False)
            browser.open()
            self.assertEqual(browser.file_preview_mode, 'string')
            self.assertIn('hello', browser.info.text)
            browser.cycle_file_preview()
            self.assertEqual(browser.file_preview_mode, 'image')
            browser.cycle_file_preview()
            self.assertEqual(browser.file_preview_mode, 'hex')
            browser.open()
            self.assertEqual(browser.file_preview_mode, 'string')
            browser.refresh('b.unknown', update_info=False)
            browser.open()
            self.assertEqual(browser.file_preview_mode, 'hex')
            self.assertIn('00000000', browser.info.text)
            self.assertEqual(browser.navigation_store.get('ui', 'preview_formats')['.txt'], 'string')
            panes = list(browser.panel_split.children)
            browser.swap_panels()
            self.assertEqual(browser.panel_split.children, panes[::-1])
            rows = tui.file_content_preview(str(root / 'a.txt'), 'string', 20, 4)
            self.assertLessEqual(len(rows), 4)
            self.assertTrue(all(len(row) <= 20 and '\x1b' not in row for row in rows))
            await self.finish(browser)

    def test_hex_ascii_right_and_width_adapts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'sample.bin'
            path.write_bytes(b'AB\x00\x1b~' * 1000)
            for width in (1, 6, 16, 17, 36, 80, 120, 200):
                rows = tui.file_content_preview(str(path), 'hex', width, 4)
                self.assertEqual(len(rows), 4)
                self.assertTrue(all(len(row) <= width for row in rows))
                if width >= 17:
                    count = (width - 11) // 4
                    self.assertEqual(len(rows[0][11 + 3 * count:]), count)
                    self.assertIn('41', rows[0][:11 + 3 * count])
                    self.assertTrue(rows[1].startswith(f'{count:08x}'))
            row = tui.file_content_preview(str(path), 'hex', 80, 1)[0]
            self.assertNotIn('|', row)
            self.assertIn('  AB..~', row)
            self.assertLess(row.index('41 42 00 1b 7e'), row.index('  AB..~'))

    async def test_hex_refits_on_pane_resize_without_resetting_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'a.txt').write_text('hello world' * 1000)
            browser = self.browser(root)
            browser.refresh('a.txt', update_info=False)
            browser.open()
            browser.preview_override = 'hex'
            browser.show_info()
            browser.info.window.render_info = SimpleNamespace(window_width=120)
            self.assertTrue(browser.refit_image_on_resize(browser.app))
            self.assertEqual(browser.file_preview_mode, 'hex')
            first = next(line for line in browser.info.text.splitlines() if line.startswith('00000000'))
            count = (119 - 11) // 4
            self.assertEqual(len(first[11 + 3 * count:]), count)
            await self.finish(browser)

    async def test_shift_page_keys_change_file_offset_in_fixed_preview(self):
        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe:
            root = Path(directory)
            (root / 'a.txt').write_text(''.join(f'line {index:04d} é好\n' for index in range(1000)))
            (root / 'b.bin').write_bytes(bytes(range(256)) * 40)
            with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                browser = tui.DriveBrowser(VirtualFS({'files': {}}), path=directory, input=pipe, output=DummyOutput())
            task = asyncio.create_task(browser.app.run_async(set_exception_handler=False))
            try:
                await asyncio.sleep(.05)
                for name, mode in [('a.txt', 'string'), ('b.bin', 'hex')]:
                    browser.refresh(name, update_info=False)
                    browser.open()
                    await asyncio.sleep(.05)
                    self.assertEqual(browser.file_preview_mode, mode)
                    first = browser.info.text
                    self.assertNotIn('Preview:', first)
                    start, end = browser.file_preview_range
                    before = first.split('\n')
                    next_offset = browser.file_preview_next
                    selected, scroll = browser.selected, browser.info.window.vertical_scroll
                    browser.app.layout.focus(browser.control)
                    pipe.send_text('\x1b[6;2~')
                    await asyncio.sleep(.05)
                    self.assertEqual(browser.file_preview_offset, next_offset)
                    after = browser.info.text.split('\n')
                    self.assertNotEqual(before[start:end], after[start:end])
                    self.assertEqual(before[:start], after[:start])
                    self.assertEqual(before[end:], after[end:])
                    self.assertEqual(len(before), len(after))
                    self.assertEqual(browser.info.window.vertical_scroll, scroll)
                    self.assertEqual(browser.selected, selected)
                    if mode == 'hex':
                        self.assertTrue(after[start].startswith(f'{next_offset:08x}'))
                    self.assertTrue(browser.app.layout.has_focus(browser.info))
                    pipe.send_text('\x1b[5;2~')
                    await asyncio.sleep(.05)
                    self.assertEqual(browser.file_preview_offset, 0)
                    self.assertEqual(browser.info.text, first)
                    browser.page_file_preview(-1)
                    self.assertEqual(browser.file_preview_offset, 0)
            finally:
                browser.app.exit()
                await task

    def test_file_pages_reach_later_offsets_and_preserve_utf8_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'pages'
            path.write_bytes(b'A' * 65536 + b'END')
            rows, end = tui.file_content_preview(str(path), 'hex', 80, 4, offset=65536, with_offset=True)
            self.assertTrue(rows[0].startswith('00010000'))
            self.assertIn('END', rows[0])
            self.assertEqual(end, 65539)
            self.assertEqual(tui.file_content_preview(str(path), 'hex', 80, 4, offset=end, with_offset=True), ([], end))
            path.write_text('é好x\nabc\nEND', encoding='utf-8')
            rows, offset = tui.file_content_preview(str(path), 'string', 3, 2, with_offset=True)
            self.assertEqual(rows, ['é好', 'x'])
            rows, end = tui.file_content_preview(str(path), 'string', 3, 2, offset=offset, with_offset=True)
            self.assertEqual(rows, ['abc', 'END'])
            self.assertEqual(end, path.stat().st_size)

    async def test_delete_immediate_and_queue_independent_of_database(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / 'remove.txt'
            target.write_text('data')
            browser = self.browser(root)
            browser.refresh('remove.txt', update_info=False)
            browser.trash_selected(disk=True)
            dialog = browser.screen_stack[-1][0]
            self.assertTrue(dialog.remove_now.checked)
            self.assertTrue(dialog.remove_db.checked)
            dialog.remove_now.checked = False
            dialog.remove_db.checked = False
            dialog.confirm()
            await self.finish(browser)
            self.assertTrue(target.exists())
            self.assertIn(('remove', str(target)), browser.actions)
            browser.trash_paths((str(target),), disk=True, remove_db=False)
            await self.finish(browser)
            self.assertFalse(target.exists())
            target.write_text('untracked')
            browser.trash_paths((str(target),), disk=True)
            await self.finish(browser)
            self.assertFalse(target.exists())
            self.assertFalse(browser.clipboard_notice_error)

    async def test_external_deletion_updates_files_and_duplicates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = root / 'a.txt', root / 'b.txt'
            first.write_text('same'); second.write_text('same')
            browser = self.browser(root)
            for path in (first, second):
                browser.vfs.db.add_scanned_file(str(path), 'md5:' + '0' * 32, 4)
            browser.refresh('a.txt', update_info=False)
            browser.open()
            second.unlink()
            browser.start_disk_monitor()
            await asyncio.sleep(.1)
            row = next(row for row in browser.rows if row['node'].id == str(second))
            self.assertEqual(row['indicator'], 'red')
            self.assertEqual(browser.scan_row_marker(row), '!')
            index = next(index for index, path in browser.info_paths.items() if path == str(second))
            self.assertEqual(browser.info_lexer.colors[index], 'red')
            for task in list(browser.app._background_tasks):
                task.cancel()
            await asyncio.gather(*list(browser.app._background_tasks), return_exceptions=True)

    async def test_real_f3_swap_and_delete_checkbox_keys(self):
        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe:
            root = Path(directory)
            target = root / 'a.txt'
            target.write_text('hello')
            with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                browser = tui.DriveBrowser(VirtualFS({'files': {}}), path=directory, input=pipe, output=DummyOutput())
            browser.refresh('a.txt', update_info=False)
            task = asyncio.create_task(browser.app.run_async(set_exception_handler=False))
            try:
                await asyncio.sleep(.05)
                pipe.send_text('\r')
                await asyncio.sleep(.05)
                self.assertEqual(browser.file_preview_mode, 'string')
                pipe.send_text('\x1bOR')
                await asyncio.sleep(.05)
                self.assertEqual(browser.file_preview_mode, 'image')
                panes = list(browser.panel_split.children)
                pipe.send_text('\x15')
                await asyncio.sleep(.05)
                self.assertEqual(browser.panel_split.children, panes[::-1])
                pipe.send_text('\x1b[3~')
                await asyncio.sleep(.05)
                dialog = browser.screen_stack[-1][0]
                self.assertTrue(dialog.disk)
                # Remove -> Cancel -> immediate checkbox; Space clears it.
                pipe.send_text('\t\t ')
                await asyncio.sleep(.05)
                self.assertFalse(dialog.remove_now.checked)
                pipe.send_text('\x1b')
                await asyncio.sleep(.6)
                self.assertFalse(browser.screen_stack)
                self.assertTrue(target.exists())
            finally:
                browser.app.exit()
                await task

    async def test_confirmation_overlay_keeps_one_footer_through_f1(self):
        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe:
            root = Path(directory)
            (root / 'a.txt').write_text('keep')
            with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                browser = tui.DriveBrowser(VirtualFS({'files': {}}), path=directory, input=pipe, output=DummyOutput())
            browser.refresh('a.txt', update_info=False)
            task = asyncio.create_task(browser.app.run_async(set_exception_handler=False))
            def assert_one_footer():
                screen = browser.app.renderer.last_rendered_screen
                size = browser.app.output.get_size()
                lines = [''.join(screen.data_buffer[y][x].char for x in range(size.columns))
                         for y in range(size.rows)]
                footers = [y for y, line in enumerate(lines) if line.startswith('F1 ') and 'F10' in line]
                self.assertEqual(footers, [size.rows - 1], lines)
            try:
                await asyncio.sleep(.05)
                assert_one_footer()
                for key in ('\x04', '\x1b[3~'):
                    pipe.send_text(key)
                    await asyncio.sleep(.05)
                    self.assertIsInstance(browser.screen_stack[-1][0], tui.RemoveDBConfirmView)
                    assert_one_footer()
                    pipe.send_text('\x1bOP')
                    await asyncio.sleep(.05)
                    self.assertIsInstance(browser.screen_stack[-1][0], tui.HelpView)
                    assert_one_footer()
                    pipe.send_text('\x1bOP')
                    await asyncio.sleep(.05)
                    self.assertIsInstance(browser.screen_stack[-1][0], tui.RemoveDBConfirmView)
                    assert_one_footer()
                    pipe.send_text('n')
                    await asyncio.sleep(.05)
                    self.assertFalse(browser.screen_stack)
                    assert_one_footer()
                self.assertEqual((root / 'a.txt').read_text(), 'keep')
            finally:
                browser.app.exit()
                await task

    def lock_process(self, path):
        code = ('from vfs.instance_lock import DatabaseInstanceLock; '
                'import sys; lock = DatabaseInstanceLock(sys.argv[1]); '
                'print(lock.pid, flush=True); sys.stdin.readline(); lock.close()')
        process = subprocess.Popen([sys.executable, '-c', code, path],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        self.assertEqual(int(process.stdout.readline()), process.pid)
        return process

    def test_lock_indicator_click_and_process_status(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'catalog')
            lock = DatabaseInstanceLock(path)
            browser = SimpleNamespace(vfs=SimpleNamespace(instance_lock=lock), show_notification=Mock())
            control = tui.TitleControl(browser)
            self.assertFalse(any('bg:#cc0000' in style for style, _ in control.create_content(80, 1).get_line(0)))
            lock.close()
            process = self.lock_process(path)
            observer = DatabaseLockObserver(path)
            browser.vfs.instance_lock = observer
            event = SimpleNamespace(event_type=tui.MouseEventType.MOUSE_UP,
                                    button=tui.MouseButton.LEFT,
                                    position=SimpleNamespace(x=1))
            try:
                self.assertTrue(observer.status()['external'])
                self.assertEqual(observer.status()['pid'], process.pid)
                fragments = control.create_content(80, 1).get_line(0)
                self.assertTrue(any('#00cc55' in style and '●' in text for style, text in fragments))
                control.mouse_handler(event)
                message = browser.show_notification.call_args.args[0]
                self.assertIn(str(process.pid), message)
                self.assertIn(observer.path, message)
                self.assertIn('🟢 Process: running', message)
                with patch('vfs.instance_lock.os.kill', side_effect=ProcessLookupError):
                    fragments = control.create_content(80, 1).get_line(0)
                    self.assertTrue(any('#ff5555' in style and '●' in text for style, text in fragments))
                    control.mouse_handler(event)
                    self.assertIn('🔴 Process: not running', browser.show_notification.call_args.args[0])
                with patch('vfs.instance_lock.os.kill', side_effect=PermissionError):
                    self.assertTrue(observer.status()['running'])
                browser.show_notification.reset_mock()
                event.position.x = 20
                self.assertIs(control.mouse_handler(event), NotImplemented)
                browser.show_notification.assert_not_called()
            finally:
                process.communicate('release\n', timeout=3)
            self.assertFalse(observer.status()['held'])
            self.assertFalse(observer.status()['external'])
            self.assertFalse(observer.status()['running'])
            self.assertFalse(any('bg:#cc0000' in style for style, _ in control.create_content(80, 1).get_line(0)))

    async def test_waits_for_other_process_then_acquires(self):
        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe:
            path = str(Path(directory) / 'catalog')
            process = self.lock_process(path)
            waiting = tui.DatabaseLockWaitView(path, input=pipe, output=DummyOutput())
            task = asyncio.create_task(waiting.app.run_async(set_exception_handler=False))
            try:
                await asyncio.sleep(.1)
                self.assertFalse(task.done())
                process.communicate('release\n', timeout=3)
                lock = await asyncio.wait_for(task, 3)
                try:
                    self.assertTrue(lock.status()['held'])
                    self.assertFalse(lock.status()['external'])
                finally:
                    lock.close()
            finally:
                if process.poll() is None:
                    process.communicate('release\n', timeout=3)
                if not task.done():
                    waiting.app.exit()
                    await task
            self.assertFalse(Path(path).exists())  # Wait UI never opens SQLite.

    def test_lock_excludes_process_and_releases(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'catalog')
            lock = DatabaseInstanceLock(path)
            code = 'from vfs.instance_lock import DatabaseInstanceLock; DatabaseInstanceLock(__import__("sys").argv[1])'
            result = subprocess.run([sys.executable, '-c', code, path], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b'locked by another app instance', result.stderr)
            lock.close()
            result = subprocess.run([sys.executable, '-c', code, path], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
