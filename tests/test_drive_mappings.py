"""Loaded drive configuration is inspectable without changing its mappings."""
import asyncio
import os
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from prompt_toolkit.input import create_pipe_input, DummyInput
from prompt_toolkit.output import DummyOutput
from vfs import VirtualFS

spec = importlib.util.spec_from_file_location('mapping_tui', Path(__file__).resolve().parents[1] / 'drive-tui.py')
tui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tui)


class DriveMappingsTests(unittest.IsolatedAsyncioTestCase):
    def test_fragment_prefix_and_database_have_independent_presence_colors(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(tui.aliases, {'USER': directory}, clear=True), \
                patch.dict(tui.prefixes, {}, clear=True), \
                patch.object(tui, 'HISTORY_PATH', Path(directory) / 'history.llog'):
            main = str(Path(directory) / 'main.sqlite')
            proposed = str(Path(directory) / 'user.sqlite')
            fs = VirtualFS(None, 'sqlite', db_path=main, fragments={'/USER': proposed})
            try:
                browser = tui.DriveBrowser(fs, path=directory, input=DummyInput(), output=DummyOutput())
                view = tui.DriveMappingsView(browser)
                row = next(row for row in view.lines if len(row) == 3 and row[0][1] == '/USER')
                self.assertEqual(row[0], ('class:green bold class:literal', '/USER'))
                self.assertEqual(row[2], ('class:red bold class:literal', proposed))
                self.assertFalse(Path(proposed).exists())
            finally:
                fs.db.conn.close()

    def setUp(self):
        mounts = patch('vfs.mounts.mounted_drives', return_value=[])
        mounts.start()
        self.addCleanup(mounts.stop)

    async def test_discovered_map_survives_unmount_restart_and_colors_sqlite_presence(self):
        from vfs.adapter.sqlite import SQLiteDBAdapter
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(tui.aliases, {}, clear=True), \
                patch.dict(tui.prefixes, {}, clear=True), \
                patch.dict(tui.disabled_prefixes, {}, clear=True), \
                patch.object(tui, 'HISTORY_PATH', Path(directory) / 'history.llog'):
            main = str(Path(directory) / 'main.sqlite')
            fs = VirtualFS(None, 'sqlite', db_path=main)
            browser = tui.DriveBrowser(fs, path=directory, input=DummyInput(), output=DummyOutput())
            with patch('vfs.mounts.mounted_drives', return_value=['/mnt/transient']):
                view = tui.DriveMappingsView(browser)
            filename = view.fragment_routes['/mnt/transient']
            self.assertFalse(Path(filename).exists())
            self.assertEqual(fs.db.fragment_routes(), {})
            fs.db.conn.close()
            # Restart with no mounts and no explicit config or activation.
            fs = VirtualFS(None, 'sqlite', db_path=main)
            try:
                browser = tui.DriveBrowser(fs, path=directory, input=DummyInput(), output=DummyOutput())
                view = tui.DriveMappingsView(browser)
                await view.load_fragment_stats()
                text = '\n'.join(''.join(value for _, value in row) for row in view.lines)
                self.assertIn('/mnt/transient → ' + filename, text)
                self.assertNotIn('Configured drives', text)
                self.assertEqual(view.fragment_style('/mnt/transient'), 'class:red bold class:literal')
                Path(filename).parent.mkdir()
                fragment = SQLiteDBAdapter(filename)
                fragment.conn.close()
                view = tui.DriveMappingsView(browser)
                self.assertEqual(view.fragment_style('/mnt/transient'), 'class:red bold class:literal')
                self.assertEqual(view.fragment_database_style('/mnt/transient'), 'class:green bold class:literal')
                self.assertIn(('class:green bold class:literal', filename),
                              [part for row in view.lines for part in row])
                await view.load_fragment_stats()
                self.assertEqual(fs.db.fragment_routes(), {})
                saved = dict(fs.db.conn.execute('SELECT prefix,filename FROM fragment_map_inventory'))
                self.assertEqual(saved['/mnt/transient'], filename)
                Path(filename).unlink()
                missing = tui.DriveMappingsView(browser)
                self.assertIn(('class:red bold class:literal', filename),
                              [part for row in missing.lines for part in row])
            finally:
                fs.db.conn.close()

    def test_root_lists_new_configured_alias_without_visiting_or_scanning(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(tui.aliases, {'USER': directory, 'offline': directory + '/absent'}, clear=True), \
                patch.dict(tui.prefixes, {}, clear=True):
            fs = VirtualFS({'files': {'/root/saved': {'md5:saved:7'}}})
            children = {node.name: node for node in fs.list_nodes(fs.db.get_root())}
            self.assertIn('USER', children)
            self.assertIn('offline', children)
            self.assertIn('root', children)  # Saved records survive a config rename.
            self.assertEqual(children['USER'].id, '/USER')
            self.assertTrue(children['offline'].is_dir)
            self.assertIsNone(fs.db.get_child(fs.db.get_root(), 'USER'))
            self.assertEqual(fs.get_from_path('/offline').id, '/offline')

    async def test_f7_opens_loaded_mappings_and_closes(self):
        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe, \
                patch.dict(tui.aliases, {'disk': directory, 'offline': '0'}, clear=True), \
                patch.dict(tui.prefixes, {'/source': {'alias': 'disk', 'local': directory}}, clear=True), \
                patch.dict(tui.disabled_prefixes, {'/disabled': '/disabled'}, clear=True), \
                patch.object(tui, 'HISTORY_PATH', Path(directory) / 'history.llog'):
            browser = tui.DriveBrowser(VirtualFS({'files': {}}), path=directory,
                                       input=pipe, output=DummyOutput())
            before = dict(tui.aliases), dict(tui.prefixes), dict(tui.disabled_prefixes)
            task = asyncio.create_task(browser.app.run_async(set_exception_handler=False))
            try:
                await asyncio.sleep(.04)
                pipe.send_text('\x1b[18~')
                await asyncio.sleep(.04)
                view = browser.screen_stack[-1][0]
                self.assertIsInstance(view, tui.DriveMappingsView)
                text = '\n'.join(''.join(value for _, value in row) for row in view.lines)
                self.assertIn('disk · /source → ' + directory, text)
                self.assertIn('offline · — → 0', text)
                self.assertIn('/disabled → 0', text)
                self.assertIn(browser.startup_path, text)
                self.assertIn('~0:/ → ' + os.path.expanduser('~'), text)
                self.assertIn(':/ → /', text)
                self.assertIn(('class:green class:literal', directory), [part for row in view.lines for part in row])
                for prefix in ('@:', '~0:/', ':/'):
                    self.assertIn(('ansicyan bold class:literal', prefix), [part for row in view.lines for part in row])
                self.assertEqual((dict(tui.aliases), dict(tui.prefixes), dict(tui.disabled_prefixes)), before)
                pipe.send_text('\x1b[18~')
                await asyncio.sleep(.04)
                self.assertFalse(browser.screen_stack)
            finally:
                browser.app.exit()
                await task

    def test_config_skips_commented_mappings(self):
        from vfs.config import load_config
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(tui.aliases, {}, clear=True), \
                patch.dict(tui.prefixes, {}, clear=True), \
                patch.dict(tui.disabled_prefixes, {}, clear=True):
            config = Path(directory) / 'config.sh'
            config.write_text('''# MAP DRIVES [
#/mnt/offline /absent skipped
  #/mnt/disabled 0 skipped_disabled
# a comment with an unmatched " quote
/mnt/live /local live # trailing comment
"/mnt/hash#source" "/local/hash#path" hash
# MAP DRIVES ]
''')
            load_config(config)
            self.assertEqual(tui.aliases, {'live': '/local', 'hash': '/local/hash#path'})
            self.assertEqual(set(tui.prefixes), {'/mnt/live', '/mnt/hash#source'})
            self.assertEqual(tui.disabled_prefixes, {})

    def test_empty_mappings(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(tui.aliases, {}, clear=True), patch.dict(tui.prefixes, {}, clear=True), \
                patch.dict(tui.disabled_prefixes, {}, clear=True), \
                patch.object(tui, 'HISTORY_PATH', Path(directory) / 'history.llog'):
            browser = tui.DriveBrowser(VirtualFS({'files': {}}), path=directory,
                                       input=DummyInput(), output=DummyOutput())
            view = tui.DriveMappingsView(browser)
            text = '\n'.join(''.join(value for _, value in row) for row in view.lines)
            self.assertIn('@: → ' + browser.startup_path, text)
            self.assertIn('~0:/ → ' + os.path.expanduser('~'), text)
            self.assertNotIn('No drive mappings', text)

    def test_home_namespace_storage_and_resolution(self):
        from vfs.paths import catalog_source_path, catalog_identity_path, get_real_path
        with patch.dict(tui.aliases, {}, clear=True), patch.dict(tui.prefixes, {}, clear=True):
            self.assertEqual(catalog_source_path('~/media'), '/~0:/media')
            self.assertEqual(catalog_identity_path('~/media'), '/~0:/media')
            self.assertEqual(get_real_path('/~0:/media'), os.path.expanduser('~/media'))
            self.assertEqual(tui.normalize_bookmark_path('~/media'), '/~0:/media')
            with tempfile.TemporaryDirectory() as directory, patch.object(tui, 'HISTORY_PATH', Path(directory) / 'history.llog'):
                browser = tui.DriveBrowser(VirtualFS({'files': {}}), input=DummyInput(), output=DummyOutput())
                self.assertEqual(browser.parse_display_path('@:media'), '/~:/media')
                self.assertEqual(get_real_path('@:media'), os.path.join(os.getcwd(), 'media'))
                browser.startup_path = directory
                browser.show_path_prefixes = True
                self.assertEqual(browser.display_path('~/media'), '~0:/media')
                self.assertEqual(browser.parse_display_path('~0:/media'), '/~0:/media')

    def test_home_alias_and_disk_routes_share_catalog_identity(self):
        from vfs.paths import get_real_path
        with tempfile.TemporaryDirectory() as directory, patch.dict(tui.aliases, {'root': directory}, clear=True), patch.object(tui.os.path, 'expanduser', wraps=tui.os.path.expanduser) as expand:
            original = expand._mock_wraps
            expand.side_effect = lambda value: directory if value == '~' else original(value)
            Path(directory, 'media').mkdir()
            Path(directory, 'media/file').write_text('hello')
            fs = VirtualFS({'files': {'/root/media/file': {'hash:5'}}})
            routes = ['/root/media/file', '/~0:/media/file', '/:' + directory + '/media/file', directory + '/media/file']
            nodes = [fs.get_from_path(path) for path in routes]
            self.assertEqual({node.id for node in nodes}, {'/root/media/file'})
            self.assertTrue(all(node.info.get('hashinfo') == 'hash:5' for node in nodes))
            disk_parent = fs.get_from_path('/:' + str(Path(directory).parent))
            home = next(node for node in fs.list_nodes(disk_parent) if node.name == Path(directory).name)
            self.assertEqual(home.id, '/root')
            self.assertEqual(get_real_path(home.id), directory)
            fs.cwd = home
            fs.enter('..')
            self.assertEqual(get_real_path(fs.pwd()), str(Path(directory).parent))
            for route in ('/root', '/~0:'):
                fs.cwd = fs.get_from_path(route)
                fs.enter('..')
                self.assertEqual(fs.pwd(), '/')
            for route in ('/:' + directory, directory):
                fs.cwd = fs.get_from_path(route)
                fs.enter('media')
                fs.enter('..')
                self.assertEqual(fs.cwd.id, '/root')
                fs.enter('..')
                self.assertEqual(get_real_path(fs.pwd()), str(Path(directory).parent))
            with patch.dict(tui.aliases, {}, clear=True):
                for route in ('/:' + directory, directory):
                    fs.cwd = fs.get_from_path(route)
                    fs.enter('media')
                    fs.enter('..')
                    fs.enter('..')
                    self.assertEqual(get_real_path(fs.pwd()), str(Path(directory).parent))
            top = fs.list_nodes(fs.db.get_root())
            self.assertNotIn('tmp', [node.name for node in top])

    async def test_f7_sql_map_survives_config_removal_and_is_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            local = root / 'mounted'
            local.mkdir()
            (local / 'photos').mkdir()
            main = str(root / 'main.sqlite')
            disk = str(root / 'disk.sqlite')
            photos = str(root / 'photos.sqlite')
            offline = str(root / 'offline.sqlite')
            routes = {'/disk': disk, '/disk/photos': photos, '/offline': offline}
            mappings = {'disk': str(local), 'offline': str(root / 'absent')}
            with patch.dict(tui.aliases, mappings, clear=True), patch.dict(tui.prefixes, {}, clear=True):
                fs = VirtualFS(None, 'sqlite', db_path=main, fragments=routes, refragment=True)
                fs.db.conn.close()
                # No fragments requested on reopen: only persisted SQL routes remain active.
                fs = VirtualFS(None, 'sqlite', db_path=main)
                try:
                    with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                        browser = tui.DriveBrowser(fs, path=str(local), input=DummyInput(), output=DummyOutput())
                    fs.db.add_scanned_file('/disk/placed', 'md5:placed', 1_000_000_000)
                    fs.db.stores[''].add_scanned_file('/disk/pending', 'md5:pending', 2_000_000_000)
                    fs.db.stores[''].add_scanned_file('/disk/photos/old', 'md5:old', 3_000_000)
                    fs.db.add_scanned_file('/offline/saved', 'md5:offline', 7_000_000)
                    changes = fs.db.conn.total_changes
                    with patch.object(fs.db, 'get_children', side_effect=AssertionError('F7 migrated a directory')), \
                            patch.object(tui.os.path, 'ismount', side_effect=lambda path: path == str(local)):
                        view = tui.DriveMappingsView(browser)
                        await view.load_fragment_stats()
                    text = '\n'.join(''.join(value for _, value in row) for row in view.lines)
                    stats = [''.join(value for _, value in row) for row in view.lines[view.fragment_start + 1:] if row and row[0][1].startswith('/')]
                    self.assertEqual(stats, ['/ : 0/0, 0/0',
                                             '/disk : 1/2, 2.0 GB/3.0 GB',
                                             '/disk/photos : 1/1, 3.0 MB/3.0 MB',
                                             '/offline : 0/1, 0/7.0 MB'])
                    self.assertLess(text.index(':/ → /'), text.index('/disk :'))
                    self.assertIn('Alias · source prefix → local path', text)
                    self.assertIn('Namespaces', text)
                    parts = [part for row in view.lines for part in row]
                    self.assertIn(('class:red bold class:literal', '/offline'), parts)
                    self.assertNotIn('Configured drives', text)
                    self.assertIn(('class:red class:literal', str(root / 'absent')), parts)
                    self.assertIn('Fragments · path : files-to-move/files, bytes-to-move/bytes', text)
                    for prose in ('SQLite drive map', 'Split routing', '-refragment', ' · active', ' · mounted'):
                        self.assertNotIn(prose, text)
                    from vfs.mounts import fragment_statistics
                    report = fragment_statistics({'db_path': main}, {})
                    self.assertEqual(report['/disk']['files_to_move'], 1)
                    self.assertEqual(report['/disk']['bytes'], 3_000_000_000)
                    self.assertEqual(fs.db.conn.total_changes, changes)
                    self.assertEqual(fs.db.fragment_routes(), routes)
                    # The map used by writes is the same map shown by F7.
                    fs.db.add_scanned_file('/disk/photos/new', 'md5:new', 3)
                    self.assertTrue(fs.db.stores['/disk/photos'].get_hash_dups('md5:new:3'))
                    self.assertFalse(fs.db.stores['/disk'].get_hash_dups('md5:new:3'))
                    self.assertTrue(fs.db.stores[''].get_hash_dups('md5:pending:2000000000'))
                finally:
                    fs.db.conn.close()

    def test_numeric_tokens_and_zero_size(self):
        view = object.__new__(tui.DriveMappingsView)
        view.lines = [[('class:red class:literal', 'Drive12 alpha123 12 0.5/0')]]
        rendered = view.display_lines()[0]
        for style, char in rendered[:16]:
            self.assertNotIn('fg:#ffd700', style)
        self.assertTrue(all('fg:#ffd700' in style for style, char in rendered[17:]
                            if char.isdigit() or char == '.'))
        self.assertEqual(view.fragment_size(0), '0')
        self.assertEqual(view.fragment_size(1_000_000), '1.0 MB')

    async def test_offline_alias_is_in_fragments_without_configured_section(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.dict(tui.aliases, {'offline': str(root / 'absent')}, clear=True), \
                    patch.dict(tui.prefixes, {}, clear=True), \
                    patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                fs = VirtualFS(None, 'sqlite', db_path=str(root / 'main.sqlite'))
                try:
                    fs.db.add_scanned_file('/offline/saved', 'md5:saved', 9_000_000)
                    browser = tui.DriveBrowser(fs, path=directory, input=DummyInput(), output=DummyOutput())
                    view = tui.DriveMappingsView(browser)
                    titles = [row for row in view.lines if row and row[0][0] == 'class:header']
                    for step, value in enumerate((' : ·/?, ?/?', ' : ?/·, ?/?',
                                                  ' : ?/?, ·/?', ' : ?/?, ?/·')):
                        view.animate_fragment_step(step)
                        self.assertEqual(view.lines[view.fragment_start + 1][-1][1], value)
                    self.assertEqual(titles, [row for row in view.lines if row and row[0][0] == 'class:header'])
                    await view.load_fragment_stats()
                    text = '\n'.join(''.join(value for _, value in row) for row in view.lines)
                    self.assertIn('/offline : 1/1, 9.0 MB/9.0 MB', text)
                    self.assertNotIn('Configured drives', text)
                    self.assertIn(('class:red bold class:literal', '/offline'),
                                  [part for row in view.lines for part in row])
                    self.assertEqual(fs.db.fragment_routes(), {})
                    reopened = tui.DriveMappingsView(browser)
                    reopened.animate_fragment_step(4)
                    cached = '\n'.join(''.join(value for _, value in row) for row in reopened.display_lines())
                    self.assertIn('/offline : ·1/?1, ?9.0 MB/?9.0 MB', cached)
                    fs.db.add_scanned_file('/offline/new', 'md5:new', 1_000_000)
                    await reopened.load_fragment_stats()
                    text = '\n'.join(''.join(value for _, value in row) for row in reopened.lines)
                    self.assertIn('/offline : 2/2, 10.0 MB/10.0 MB', text)
                finally:
                    fs.db.conn.close()

    async def test_f7_auto_map_includes_offline_configured_drive(self):
        from vfs.mounts import fragment_map
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(tui.aliases, {'offline': directory + '/absent'}, clear=True), \
                patch.dict(tui.prefixes, {}, clear=True), \
                patch.dict(tui.disabled_prefixes, {}, clear=True), \
                patch.object(tui, 'HISTORY_PATH', Path(directory) / 'history.llog'):
            main = directory + '/main.sqlite'
            routes = fragment_map({'db_path': main, 'db_fragments_auto': True}, [])
            fs = VirtualFS(None, 'sqlite', db_path=main, fragments=routes)
            try:
                browser = tui.DriveBrowser(fs, path=directory, input=DummyInput(), output=DummyOutput())
                view = tui.DriveMappingsView(browser)
                await view.load_fragment_stats()
                text = '\n'.join(''.join(value for _, value in row) for row in view.lines)
                self.assertIn('/offline → ' + routes['/offline'], text)
                self.assertIn('/offline : 0/0, 0/0', text)
                self.assertIn(('class:red bold class:literal', '/offline'),
                              [part for row in view.lines for part in row])
                self.assertFalse(Path(routes['/offline']).exists())
                self.assertEqual(fs.db.fragment_routes(), {})
            finally:
                fs.db.conn.close()

    async def test_f7_includes_unactivated_planned_stats_without_creating_fragments(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            main, proposed = str(root / 'main.sqlite'), str(root / 'proposed.sqlite')
            fs = VirtualFS(None, 'sqlite', db_path=main, fragments={'/proposed': proposed})
            try:
                with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                    browser = tui.DriveBrowser(fs, path=directory, input=DummyInput(), output=DummyOutput())
                view = tui.DriveMappingsView(browser)
                await view.load_fragment_stats()
                text = '\n'.join(''.join(value for _, value in row) for row in view.lines)
                self.assertIn('/proposed : 0/0, 0/0', text)
                self.assertNotIn('-refragment', text)
                self.assertIn(f'/proposed → {proposed}', text)
                self.assertIn(f'/ → {main}', text)
                self.assertLess(text.index('/proposed →'), text.index('/proposed :'))
                self.assertFalse(Path(proposed).exists())
                self.assertEqual(fs.db.fragment_routes(), {})
            finally:
                fs.db.conn.close()

    async def test_f7_loads_fragment_stats_in_background_from_real_key_input(self):
        with tempfile.TemporaryDirectory() as directory, create_pipe_input() as pipe:
            root = Path(directory)
            fragment = root / 'planned.sqlite'
            fs = VirtualFS(None, 'sqlite', db_path=str(root / 'main.sqlite'),
                           fragments={'/planned': str(fragment)})
            try:
                fs.db.add_scanned_file('/planned/file', 'md5:sample', 5_000_000)
                with patch.object(tui, 'HISTORY_PATH', root / 'history.llog'):
                    browser = tui.DriveBrowser(fs, path=directory, input=pipe, output=DummyOutput())
                app_task = asyncio.create_task(browser.app.run_async(set_exception_handler=False))
                try:
                    await asyncio.sleep(.04)
                    pipe.send_text('\x1b[18~')
                    for _ in range(200):
                        if browser.screen_stack:
                            view = browser.screen_stack[-1][0]
                            text = '\n'.join(''.join(value for _, value in row) for row in view.lines)
                            if '/planned : 1/1, 5.0 MB/5.0 MB' in text:
                                break
                        await asyncio.sleep(.01)
                    self.assertIn('/planned : 1/1, 5.0 MB/5.0 MB', text)
                    self.assertFalse(fragment.exists())
                    pipe.send_text('\x1b[18~')
                    for _ in range(100):
                        if not browser.screen_stack:
                            break
                        await asyncio.sleep(.01)
                    self.assertFalse(browser.screen_stack)
                    self.assertTrue(view.closed)
                finally:
                    browser.app.exit()
                    await asyncio.wait_for(app_task, 3)
            finally:
                fs.db.conn.close()
