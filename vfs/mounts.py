"""Discover Linux data mounts and build stable, opt-in fragment routes."""
import hashlib
import os
from pathlib import Path
import re
import time

from .config import database_path
from .paths import aliases, disabled_prefixes, prefixes


def mounted_drives(filename='/proc/self/mountinfo'):
    """Return data mountpoints, excluding root, pseudo filesystems and system trees."""
    result = set()
    for line in Path(filename).read_text().splitlines():
        left, separator, right = line.partition(' - ')
        fields, details = left.split(), right.split()
        if not separator or len(fields) < 5 or len(details) < 2:
            continue
        decode = lambda value: re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), value)
        mount, source = decode(fields[4]), decode(details[1])
        filesystem = details[0]
        if mount == '/' or any(mount == p or mount.startswith(p + '/')
                               for p in ('/proc', '/sys', '/dev', '/run', '/etc', '/snap', '/tmp')):
            continue
        if filesystem == 'squashfs' or (fields[3] != '/' and filesystem != 'btrfs'):
            continue
        if not (source.startswith('/dev/') or filesystem in
                ('nfs', 'nfs4', 'cifs', 'smb3', 'fuse.sshfs')):
            continue
        result.add(mount)
    return sorted(result)


def remember_fragment_map(settings, routes, *, overrides=None):
    """Remember proposals in an existing coordinator without activating stores."""
    import sqlite3
    from contextlib import closing
    from .adapter.fragmented import catalog_path
    main = Path(database_path(settings)).expanduser().resolve()
    if not main.is_file():
        return dict(routes)
    with closing(sqlite3.connect(main.as_uri() + '?mode=rw', uri=True)) as conn, conn:
        has_inventory = conn.execute("SELECT 1 FROM sqlite_master WHERE name='fragment_map_inventory'").fetchone()
        remembered = (dict(conn.execute('SELECT prefix, filename FROM fragment_map_inventory'))
                      if has_inventory else {})
        active = (dict(conn.execute('SELECT prefix, filename FROM db_fragments'))
                  if conn.execute("SELECT 1 FROM sqlite_master WHERE name='db_fragments'").fetchone()
                  else {})
        # Registered routing is authoritative; proposals never rename active stores.
        normalize = lambda values: {catalog_path(p): str(Path(f).expanduser().resolve())
                                     for p, f in values.items()}
        explicit = normalize(overrides or {})
        for prefix, filename in explicit.items():
            if prefix in active and Path(active[prefix]).resolve() != Path(filename):
                raise ValueError(f'Cannot change database filename for existing fragment {prefix}')
        merged = {**normalize(routes), **remembered, **explicit, **active}
        if any(prefix in ('', '/') for prefix in merged):
            raise ValueError('Fragment prefixes must be non-root catalog paths')
        if not has_inventory:
            conn.execute('CREATE TABLE fragment_map_inventory '
                         '(prefix TEXT PRIMARY KEY, filename TEXT NOT NULL)')
        changed = [(p, f) for p, f in merged.items() if remembered.get(p) != f]
        if changed:
            conn.executemany('INSERT INTO fragment_map_inventory VALUES (?, ?) '
                             'ON CONFLICT(prefix) DO UPDATE SET filename=excluded.filename', changed)
    # Keep current input spelling where it still names the saved destination.
    return {p: str(routes[p]) if p in routes and Path(routes[p]).expanduser().resolve() == Path(f)
            else f for p, f in merged.items()}


def fragment_map(settings, mounts=None):
    """Discover and remember proposals without activating fragment databases."""
    explicit = settings.get('db_fragments', {})
    if not settings.get('db_fragments_auto', False):
        return remember_fragment_map(settings, explicit, overrides=explicit)
    if mounts is None:
        mounts = mounted_drives()
    directory = Path(database_path(settings)).parent / 'fragments'
    routes = {}
    candidates = [(alias, os.path.realpath(os.path.expanduser(local)))
                  for alias, local in aliases.items() if local != '0']
    candidates += [(entry['alias'], os.path.realpath(os.path.expanduser(entry['local'])))
                   for source, entry in prefixes.items() if entry['local'] != '0'
                   and not any(source == p or source.startswith(p.rstrip('/') + '/')
                               for p in disabled_prefixes)]
    configured = {'/' + alias.strip('/') for alias, local in candidates
                  if not any(local == p or local.startswith(p.rstrip('/') + '/')
                             for p in disabled_prefixes)}
    discovered = set()
    for mount in sorted(set(mounts)):
        physical = os.path.realpath(mount)
        if any(mount == p or mount.startswith(p.rstrip('/') + '/')
               for p in disabled_prefixes):
            continue
        prefix = mount
        for alias, local in sorted(candidates, key=lambda item: (-len(item[1]), item[0])):
            if physical == local or physical.startswith(local.rstrip('/') + '/'):
                prefix = '/' + alias.strip('/') + physical[len(local):]
                break
        prefix = '/' + prefix.strip('/')
        discovered.add(prefix)
    for prefix in sorted(configured | discovered):
        if prefix == '/':
            continue
        digest = hashlib.sha256(prefix.encode()).hexdigest()[:16]
        label = re.sub(r'[^a-zA-Z0-9._-]', '_', Path(prefix).name)[:48] or 'drive'
        routes[prefix] = str(directory / f'{label}-{digest}.sqlite')
    # Normalize explicit prefixes through the same adapter contract before merging.
    from .adapter.fragmented import catalog_path
    routes.update({catalog_path(prefix): filename for prefix, filename in explicit.items()})
    return remember_fragment_map(settings, routes, overrides=explicit)


def fragment_statistics(settings, routes, *, progress=None):
    """Count planned totals and records whose physical database must change."""
    import sqlite3
    from contextlib import ExitStack, closing
    from .adapter.fragmented import catalog_path
    scanned_files = scanned_bytes = 0
    last_progress = time.monotonic() if progress is not None else 0
    if progress is not None:
        progress('/', 0, 0)

    def open_catalog(stack, filename):
        path = Path(filename).expanduser().resolve()
        conn = stack.enter_context(closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)))
        conn.execute('BEGIN')
        return conn

    with ExitStack() as stack:
        main = open_catalog(stack, database_path(settings))
        registered = (dict(main.execute('SELECT prefix, filename FROM db_fragments'))
                      if main.execute("SELECT 1 FROM sqlite_master WHERE name='db_fragments'").fetchone()
                      else {})
        planned = dict(registered)
        for prefix, filename in routes.items():
            prefix = catalog_path(prefix)
            if prefix in ('', '/'):
                raise ValueError('Fragment prefixes must be non-root catalog paths')
            if prefix in registered and Path(filename).expanduser().resolve() != Path(registered[prefix]).resolve():
                raise ValueError(f'Cannot change database filename for existing fragment {prefix}')
            planned[prefix] = filename
        destinations = {'/': database_path(settings), **planned}
        report = {prefix: {'database': filename, 'files': 0, 'bytes': 0,
                           'files_to_move': 0, 'bytes_to_move': 0}
                  for prefix, filename in destinations.items()}
        targets = {prefix: Path(filename).expanduser().resolve()
                   for prefix, filename in destinations.items()}
        ordered = sorted(planned, key=len, reverse=True)
        connections = [(targets['/'], main)] + [
            (Path(filename).expanduser().resolve(), open_catalog(stack, filename))
            for filename in registered.values()]
        for source, conn in connections:
            cursor = conn.execute('SELECT id, size FROM nodes WHERE is_dir=0')
            while rows := cursor.fetchmany(1000):
                for identity, size in rows:
                    owner = next((prefix for prefix in ordered
                                  if identity == prefix or identity.startswith(prefix + '/')), '/')
                    report[owner]['files'] += 1
                    report[owner]['bytes'] += size or 0
                    if source != targets[owner]:
                        report[owner]['files_to_move'] += 1
                        report[owner]['bytes_to_move'] += size or 0
                    if progress is not None:
                        scanned_files += 1
                        scanned_bytes += size or 0
                        now = time.monotonic()
                        if now - last_progress >= 3:
                            progress(identity, scanned_files, scanned_bytes)
                            last_progress = now
        return report


def configured_drive_statistics(settings, paths):
    """Read configured alias totals across saved stores without activating routes."""
    import sqlite3
    from contextlib import ExitStack, closing
    with ExitStack() as stack:
        def open_store(filename):
            uri = Path(filename).expanduser().resolve().as_uri() + '?mode=ro'
            conn = stack.enter_context(closing(sqlite3.connect(uri, uri=True)))
            conn.execute('BEGIN')
            return conn
        main = open_store(database_path(settings))
        registered = (dict(main.execute('SELECT prefix, filename FROM db_fragments'))
                      if main.execute("SELECT 1 FROM sqlite_master WHERE name='db_fragments'").fetchone()
                      else {})
        stores = [main] + [open_store(filename) for filename in registered.values()]
        result = {}
        for path in paths:
            count = size = 0
            for conn in stores:
                files, total = conn.execute(
                    'SELECT count(*), coalesce(sum(size), 0) FROM nodes '
                    'WHERE is_dir=0 AND (id=? OR substr(id,1,?)=?)',
                    (path, len(path) + 1, path + '/')).fetchone()
                count += files
                size += total
            result[path] = (count, size)
        return result


def save_drive_statistics(settings, report, totals):
    """Persist only completed F7 snapshots, independently of catalog transactions."""
    import json
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(database_path(settings))) as conn, conn:
        conn.execute('CREATE TABLE IF NOT EXISTS f7_statistics_cache '
                     '(id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)')
        conn.execute('INSERT OR REPLACE INTO f7_statistics_cache VALUES (1, ?)',
                     (json.dumps({'report': report, 'totals': totals}),))
