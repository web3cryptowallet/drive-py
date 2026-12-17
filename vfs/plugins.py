"""Opt-in, trusted Python extensions for the file browser."""
import inspect
from pathlib import Path
import re
import runpy
import sys
from types import MappingProxyType


def _label(text):
    if not isinstance(text, str) or not text.strip() or not text.isprintable() or '[' in text:
        raise ValueError('expected a nonempty plain-text label without markup')
    return text.strip()


class TreeDocument:
    """Plugin result with path, text, entries(text), toggle(text, entry) and save(text)."""


class Registration:
    """Stage one module's contributions until register() succeeds."""

    def __init__(self, reserved, types, filesystems):
        self.filesystems = MappingProxyType(filesystems)
        self._pending_filesystems = {}
        self._reserved = reserved
        self._types = types
        self.commands = {}
        self.new_files = set()
        self.types = {}
        self.readers = {}

    def filesystem(self, kind, handler):
        kind = _label(kind).lower()
        if kind in self.filesystems or kind in self._pending_filesystems:
            raise ValueError(f'duplicate filesystem {kind}')
        if inspect.iscoroutinefunction(handler):
            raise ValueError('expected a synchronous filesystem handler')
        inspect.signature(handler).bind({})
        self._pending_filesystems[kind] = handler

    def command(self, key, description, handler, *, new_file=False):
        if not re.fullmatch(r'[a-zA-Z]|F(?:[1-9]|1[0-2])', key):
            raise ValueError(f'invalid key {key!r}')
        if key in self._reserved or key in self.commands:
            raise ValueError(f'key already bound: {key}')
        if inspect.iscoroutinefunction(handler):
            raise ValueError('expected a synchronous handler')
        inspect.signature(handler).bind(Path('.'))
        self.commands[key] = (_label(description), handler)
        if new_file:
            self.new_files.add(key)

    def file_type(self, extension, name, preview='string', *, reader=None):
        suffix = extension.lower()
        if not re.fullmatch(r'\.[a-z0-9_+-]+', suffix) or preview not in ('string', 'hex', None):
            raise ValueError(f'invalid file type {extension!r} or preview {preview!r}')
        if suffix in self._types or suffix in self.types:
            raise ValueError(f'duplicate extension {suffix}')
        if reader is not None:
            if inspect.iscoroutinefunction(reader):
                raise ValueError('expected a synchronous reader')
            inspect.signature(reader).bind(Path('.'))
            self.readers[suffix] = reader
        self.types[suffix] = (_label(name), preview)


class Plugins:
    def __init__(self, directories, reserved=()):
        self.commands = {}
        self.new_files = set()
        self.types = {}
        self.readers = {}
        self.filesystems = {}
        self.plugin_types = {}
        self.plugin_names = {}
        self.empty = set()
        self.loaded = []
        self.descriptions = {}
        self.errors = []
        if not isinstance(directories, (tuple, list)):
            self.error('plugin_dirs', 'expected an array of directory names')
            return
        seen = set()
        for directory in directories:
            try:
                if not isinstance(directory, str) or not directory.strip():
                    raise ValueError('expected a directory name')
                paths = sorted(Path(directory).expanduser().iterdir())
            except (OSError, RuntimeError, ValueError) as exc:
                self.error(directory, exc)
                continue
            for path in paths:
                if path.name.startswith(('_', '.')) or path.suffix != '.py':
                    continue
                try:
                    source = path.resolve(strict=True)
                    if source in seen or not source.is_file():
                        continue
                    seen.add(source)
                    api = Registration(set(reserved).union(self.commands), self.types, self.filesystems)
                    module = runpy.run_path(str(source))
                    register = module.get('register')
                    if not callable(register) or inspect.iscoroutinefunction(register):
                        raise ValueError('expected def register(api)')
                    register(api)
                    kind = module.get('PLUGIN_TYPE', 'fs' if api._pending_filesystems else 'ext')
                    if not isinstance(kind, str) or not re.fullmatch(r'[a-z][a-z0-9_-]*(?:::[a-z][a-z0-9_-]*)*', kind):
                        raise ValueError('invalid PLUGIN_TYPE')
                    name = module.get('PLUGIN_NAME', source.stem)
                    if 'PLUGIN_NAME' in module and (not isinstance(name, str)
                            or not re.fullmatch(r'[a-z][a-z0-9_-]*', name)):
                        raise ValueError('invalid PLUGIN_NAME')
                    description = ' '.join(str(module.get('__doc__') or '').split())
                    details = [description or 'No description provided.']
                    details.append('Plugin type: ' + kind)
                    if api._pending_filesystems:
                        details.append('Filesystems: ' + ', '.join(api._pending_filesystems))
                    if api.types:
                        details.append('Extensions: ' + ', '.join(api.types))
                    details.extend(f'{key}: {label}' for key, (label, _) in api.commands.items())
                    self.plugin_types[source] = kind
                    self.plugin_names[source] = name
                    self.descriptions[source] = '\n\n'.join(details)
                    if not (api.types or api.commands or api._pending_filesystems):
                        self.empty.add(source)
                    self.filesystems.update(api._pending_filesystems)
                    self.readers.update(api.readers)
                    self.commands.update(api.commands)
                    self.new_files.update(api.new_files)
                    self.types.update(api.types)
                    self.loaded.append(source)
                except (Exception, SystemExit) as exc:
                    self.error(path, exc)

    def error(self, source, exc):
        message = f'{source}: {exc}'
        self.errors.append(message)
        print(f'Plugin error: {message}', file=sys.stderr)

    def display_name(self, path):
        return f'{self.plugin_types[path]}::{self.plugin_names[path]}' + (' (new)' if path in self.empty else '')

    def help_lines(self):
        if not (self.loaded or self.errors):
            return []
        return ['', '[bold]Plugins[/bold]',
                *(f'{self.display_name(path)} — {details.splitlines()[0]}' for path, details in self.descriptions.items()),
                *(f'{ext} — {name} ({mode})' for ext, (name, mode) in self.types.items() if mode),
                *(f'Plugin error: {error}' for error in self.errors),
                *(f'[#ff8800]{key}[/#ff8800]: {desc}' for key, (desc, _) in self.commands.items())]
