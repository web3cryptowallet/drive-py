"""Mounted-drive fragment discovery and persistent activation behavior."""
from pathlib import Path
import json
import subprocess
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from vfs.adapter.fragmented import FragmentedSQLiteDBAdapter
from vfs.mounts import fragment_map, mounted_drives


class MountFragmentTests(unittest.TestCase):
    def test_inventory_retains_unmounted_proposals_and_custom_filenames(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch('vfs.mounts.aliases', {}), patch('vfs.mounts.prefixes', {}), \
                patch('vfs.mounts.disabled_prefixes', {}):
            main = str(Path(directory) / 'main.sqlite')
            db = FragmentedSQLiteDBAdapter(main)
            db.conn.close()
            settings = {'db_path': main, 'db_fragments_auto': True}
            mounted = fragment_map(settings, ['/mnt/drive'])
            self.assertEqual(fragment_map(settings, []), mounted)
            self.assertFalse(Path(mounted['/mnt/drive']).exists())
            custom = str(Path(directory) / 'custom.sqlite')
            explicit = {**settings, 'db_fragments': {'/mnt/drive': custom}}
            self.assertEqual(fragment_map(explicit, ['/mnt/drive'])['/mnt/drive'], custom)
            self.assertEqual(fragment_map(settings, ['/mnt/drive'])['/mnt/drive'], custom)
            db = FragmentedSQLiteDBAdapter(main)
            try:
                self.assertEqual(db.fragment_routes(), {})
                self.assertEqual(db.fragments_config['/mnt/drive'], custom)
                self.assertEqual(dict(db.conn.execute(
                    'SELECT prefix,filename FROM fragment_map_inventory'))['/mnt/drive'], custom)
            finally:
                db.conn.close()

    def test_statistics_progress_every_three_seconds_is_cumulative(self):
        from vfs.mounts import fragment_statistics
        with tempfile.TemporaryDirectory() as directory:
            main = str(Path(directory) / 'main.sqlite')
            db = FragmentedSQLiteDBAdapter(main)
            for index in range(4):
                db.add_scanned_file(f'/disk/file{index}', f'MD5:{index}', 3)
            db.conn.close()
            before = Path(main).read_bytes()
            progress = []
            with patch('vfs.mounts.time.monotonic', side_effect=[0, 2, 3, 5, 6]):
                report = fragment_statistics({'db_path': main}, {},
                                             progress=lambda *values: progress.append(values))
            self.assertEqual(progress[0], ('/', 0, 0))
            self.assertEqual([(files, size) for path, files, size in progress], [(0, 0), (2, 6), (4, 12)])
            self.assertTrue(all(path.startswith('/disk/file') for path, _, _ in progress[1:]))
            self.assertEqual(report['/']['files'], 4)
            self.assertEqual(report['/']['bytes'], 12)
            self.assertEqual(Path(main).read_bytes(), before)

    def test_configured_offline_routes_match_mounted_routes(self):
        settings = {'db_fragments_auto': True, 'db_dir': 'catalog'}
        with patch('vfs.mounts.aliases', {'offline': '/mnt/absent', 'disabled': '0'}), \
                patch('vfs.mounts.prefixes', {
                    '/source': {'alias': 'other', 'local': '/mnt/other-absent'}}), \
                patch('vfs.mounts.disabled_prefixes', {}):
            offline = fragment_map(settings, [])
            self.assertEqual(set(offline), {'/offline', '/other'})
            self.assertEqual(offline, fragment_map(settings, ['/mnt/absent', '/mnt/other-absent']))

    def test_mountinfo_filters_and_decodes(self):
        lines = [
            '1 0 8:1 / / rw - ext4 /dev/sda1 rw',
            '2 1 8:2 / /media/My\\040Disk rw - ext4 /dev/sdb1 rw',
            '3 1 0:2 / /mnt/share rw - nfs server:/share rw',
            '4 1 0:3 / /proc rw - proc proc rw',
            '5 1 8:1 /hosts /etc/hosts rw - ext4 /dev/sda1 rw',
            '6 1 0:4 / /run/user/1 rw - tmpfs tmpfs rw',
            '7 1 0:5 / /mnt/temp rw - tmpfs tmpfs rw',
            '8 1 8:2 / /media/My\\040Disk rw - ext4 /dev/sdb1 rw',
            '9 1 7:1 / /snap/app/1 rw - squashfs /dev/loop1 rw',
            '10 1 8:1 /home/user/project /work/project rw - ext4 /dev/sda1 rw',
            '11 1 8:1 / /tmp rw - ext4 /dev/sda1 rw',
            'invalid',
        ]
        with tempfile.TemporaryDirectory() as tmp:
            filename = Path(tmp) / 'mountinfo'
            filename.write_text('\n'.join(lines))
            self.assertEqual(mounted_drives(filename), ['/media/My Disk', '/mnt/share'])

    def test_aliases_disabled_explicit_and_stable_names(self):
        settings = {'db_fragments_auto': True, 'db_dir': 'catalog',
                    'db_fragments': {'/disk/photos': 'custom.sqlite'}}
        with patch('vfs.mounts.aliases', {'disk': '/media/disk'}), \
             patch('vfs.mounts.prefixes', {}), \
             patch('vfs.mounts.disabled_prefixes', {'/mnt/off': '/mnt/off'}):
            mounts = ['/media/disk', '/media/disk/photos', '/mnt/off', '/mnt/other']
            routes = fragment_map(settings, mounts)
            self.assertEqual(set(routes), {'/disk', '/disk/photos', '/mnt/other'})
            self.assertEqual(routes['/disk/photos'], 'custom.sqlite')
            self.assertEqual(routes, fragment_map(settings, list(reversed(mounts))))
            self.assertTrue(routes['/disk'].startswith('catalog/fragments/'))
            self.assertNotEqual(routes['/disk'], routes['/mnt/other'])

    def test_opt_in_and_no_activation_until_requested(self):
        with patch('vfs.mounts.mounted_drives') as discover:
            self.assertEqual(fragment_map({'db_path': '/nonexistent/catalog.sqlite', 'db_fragments': {'/manual': 'manual.sqlite'}}),
                             {'/manual': 'manual.sqlite'})
            discover.assert_not_called()
        with tempfile.TemporaryDirectory() as tmp, \
             patch('vfs.mounts.aliases', {}), patch('vfs.mounts.prefixes', {}), \
             patch('vfs.mounts.disabled_prefixes', {}):
            settings = {'db_dir': tmp, 'db_fragments_auto': True}
            routes = fragment_map(settings, ['/mnt/disk'])
            main = str(Path(tmp) / 'drivevfs')
            db = FragmentedSQLiteDBAdapter(main, routes)
            self.assertEqual(db.routes, {})
            self.assertFalse(Path(routes['/mnt/disk']).exists())
            db.conn.close()
            db = FragmentedSQLiteDBAdapter(main, routes, refragment=True)
            db.add_scanned_file('/mnt/disk/file', 'MD5:abc', 3)
            self.assertEqual(db.stores['/mnt/disk'].get_hash_dups('MD5:abc:3'), {'/mnt/disk/file'})
            db.conn.close()
            db = FragmentedSQLiteDBAdapter(main, fragment_map(settings, []))
            self.assertIn('/mnt/disk', db.routes)
            self.assertEqual(db.get_hash_dups('MD5:abc:3'), {'/mnt/disk/file'})
            db.conn.close()

    def test_cli_map_does_not_open_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'config.sh').write_text('# SETTINGS JSON [\n' + json.dumps({
                'db_fragments_auto': True, 'db_dir': 'missing-directory',
                'db_fragments': {'/manual': 'manual.sqlite'}}) + '\n# SETTINGS JSON ]\n')
            result = subprocess.run([sys.executable,
                str(Path(__file__).resolve().parents[1] / 'drive-tui.py'),
                '-c', 'sqlite', '--map-fragments'], cwd=root, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['/manual'], 'manual.sqlite')
            self.assertFalse((root / 'missing-directory').exists())
            self.assertFalse((root / 'drivevfs').exists())

    def test_statistics_planned_owners_across_registered_stores(self):
        from vfs.mounts import fragment_statistics
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            main = root / 'main.sqlite'
            disk = root / 'disk.sqlite'
            proposed = root / 'new.sqlite'
            db = FragmentedSQLiteDBAdapter(str(main), {'/disk': str(disk)}, True)
            db.add_scanned_file('/disk/a', 'MD5:a', 2)
            db.add_scanned_file('/disk/photos/b', 'MD5:b', 3)
            db.add_scanned_file('/diskette/c', 'MD5:c', 5)
            db.add_scanned_file('/other/d', 'MD5:d', 7)
            db.conn.close()
            before = {p.name: p.read_bytes() for p in (main, disk)}
            settings = {'db_path': str(main)}
            report = fragment_statistics(settings, {'/disk/photos': str(proposed),
                                                    '/other': str(root / 'other.sqlite')})
            self.assertEqual((report['/disk']['files'], report['/disk']['bytes']), (1, 2))
            self.assertEqual((report['/disk/photos']['files'], report['/disk/photos']['bytes']), (1, 3))
            self.assertEqual((report['/other']['files'], report['/other']['bytes']), (1, 7))
            self.assertEqual((report['/']['files'], report['/']['bytes']), (1, 5))
            self.assertEqual((report['/disk']['files_to_move'], report['/disk']['bytes_to_move']), (0, 0))
            self.assertEqual((report['/disk/photos']['files_to_move'], report['/disk/photos']['bytes_to_move']), (1, 3))
            self.assertEqual((report['/other']['files_to_move'], report['/other']['bytes_to_move']), (1, 7))
            self.assertEqual(report['/']['files_to_move'], 0)
            self.assertFalse(proposed.exists())
            self.assertEqual(before, {p.name: p.read_bytes() for p in (main, disk)})
            with self.assertRaises(ValueError):
                fragment_statistics(settings, {'/disk': str(proposed)})
            disk.unlink()
            with self.assertRaises(sqlite3.OperationalError) as error:
                fragment_statistics(settings, {})
            self.assertIn('unable to open database', str(error.exception))
            self.assertFalse(disk.exists())

    def test_statistics_cli_requires_existing_catalog_and_reports_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = {'db_filename': 'main.sqlite',
                        'db_fragments': {'/disk': 'disk.sqlite', '/empty': 'empty.sqlite'}}
            (root / 'config.sh').write_text('# SETTINGS JSON [\n' + json.dumps(settings)
                                           + '\n# SETTINGS JSON ]\n')
            command = [sys.executable, str(Path(__file__).resolve().parents[1] / 'drive-tui.py'),
                       '-c', 'sqlite', '--map-fragments', '--fragment-stats']
            result = subprocess.run(command, cwd=root, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / 'main.sqlite').exists())
            db = FragmentedSQLiteDBAdapter(str(root / 'main.sqlite'))
            db.add_scanned_file('/disk/a', 'MD5:a', 11)
            db.conn.close()
            result = subprocess.run(command, cwd=root, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(result.stderr, '/\t0\t0 bytes\n')
            self.assertEqual(report['/disk'], {'database': 'disk.sqlite', 'files': 1, 'bytes': 11,
                                              'files_to_move': 1, 'bytes_to_move': 11})
            self.assertEqual(report['/empty']['files'], 0)
            self.assertFalse((root / 'disk.sqlite').exists())
            # Accelerate only the report clock to exercise actual CLI streams.
            code = '''import itertools, runpy, sys
from unittest.mock import patch
script = sys.argv.pop(1)
sys.path.insert(0, str(__import__('pathlib').Path(script).parent))
ticks = itertools.count(0, 3)
with patch('vfs.mounts.time.monotonic', side_effect=lambda: next(ticks)):
    runpy.run_path(script, run_name='__main__')
'''
            result = subprocess.run([sys.executable, '-c', code, *command[1:]],
                                    cwd=root, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), report)
            self.assertTrue(result.stderr.startswith('/\t0\t0 bytes\n/disk/a\t1\t'), result.stderr)
            self.assertIn('11', result.stderr)

    def test_move_counts_drop_after_partial_and_complete_migration(self):
        from vfs.mounts import fragment_statistics
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = {'db_path': str(root / 'main')}
            routes = {'/disk': str(root / 'disk')}
            db = FragmentedSQLiteDBAdapter(settings['db_path'])
            db.add_scanned_file('/disk/one/a', 'MD5:a', 2)
            db.add_scanned_file('/disk/two/b', 'MD5:b', 3)
            db.conn.close()
            report = fragment_statistics(settings, routes)['/disk']
            self.assertEqual((report['files_to_move'], report['bytes_to_move']), (2, 5))
            db = FragmentedSQLiteDBAdapter(settings['db_path'], routes, True)
            db.refragment(directory='/disk/one')
            db.conn.close()
            report = fragment_statistics(settings, routes)['/disk']
            self.assertEqual((report['files'], report['bytes']), (2, 5))
            self.assertEqual((report['files_to_move'], report['bytes_to_move']), (1, 3))
            db = FragmentedSQLiteDBAdapter(settings['db_path'])
            db.refragment()
            db.conn.close()
            report = fragment_statistics(settings, routes)['/disk']
            self.assertEqual((report['files'], report['bytes']), (2, 5))
            self.assertEqual((report['files_to_move'], report['bytes_to_move']), (0, 0))
