"""Configured catalogs are shared by browser export and maintenance commands."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class DatabasePathTests(unittest.TestCase):
    def run_command(self, directory, script, *args):
        result = subprocess.run([sys.executable, str(ROOT / script), *args],
                                cwd=directory, env={**os.environ, 'HOME': str(directory)},
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_configured_default_and_home_paths(self):
        for configured in (None, 'catalog.sqlite', '~/home.sqlite'):
            with self.subTest(configured=configured), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                settings = {} if configured is None else {'db_path': configured}
                (root / 'config.sh').write_text('# SETTINGS JSON [\n' + json.dumps(settings)
                                               + '\n# SETTINGS JSON ]\n')
                self.run_command(root, 'drive-tui.py', '-c', 'sqlite',
                                 '-export-livelog', 'export')
                filename = root / ('drivevfs' if configured is None else
                                   configured.removeprefix('~/'))
                self.assertTrue(filename.is_file())
                manifest = json.loads((root / 'export/db-paths.json').read_text())
                self.assertEqual(manifest[0]['database'], str(filename))
                self.run_command(root, 'migrate-paths.py')
                if configured is not None:
                    self.assertFalse((root / 'drivevfs').exists())
                    # An explicit maintenance argument overrides the configured default.
                    self.run_command(root, 'migrate-paths.py', str(filename),
                                     '--config', 'missing-config.sh')

    def test_separate_directory_and_filename(self):
        for directory in ('', '.', '~', 'catalogs', '~/catalogs', 'linked', '~/linked'):
            with self.subTest(directory=directory), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / 'catalogs').mkdir()
                (root / 'linked').symlink_to('catalogs', target_is_directory=True)
                settings = {'db_dir': directory, 'db_filename': 'main.sqlite',
                            'db_path': 'unused.sqlite'}
                (root / 'config.sh').write_text('# SETTINGS JSON [\n' + json.dumps(settings)
                                               + '\n# SETTINGS JSON ]\n')
                self.run_command(root, 'drive-tui.py', '-c', 'sqlite',
                                 '-export-livelog', 'export')
                filename = (root / ('main.sqlite' if directory in ('', '.', '~')
                                    else 'catalogs/main.sqlite'))
                self.assertTrue(filename.is_file())
                manifest = json.loads((root / 'export/db-paths.json').read_text())
                self.assertEqual(manifest[0]['database'], str(filename))
                self.run_command(root, 'migrate-paths.py')
                self.assertFalse((root / 'unused.sqlite').exists())
                self.assertFalse((root / 'drivevfs').exists())

    def test_filename_cannot_override_directory(self):
        from vfs.config import database_path
        for filename in ('', '.', '..', '/elsewhere', 'sub/file', 'sub\\file'):
            with self.subTest(filename=filename), self.assertRaises(ValueError):
                database_path({'db_dir': 'catalogs', 'db_filename': filename})
