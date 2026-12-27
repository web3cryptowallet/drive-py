"""Session-local Files coverage. Never add discoveries to the catalog."""
from collections import deque
from contextlib import closing
from pathlib import Path
import os
import sqlite3

from .paths import get_real_path

TRACKED = 1
NEW = 2
MIXED = TRACKED | NEW


def inspect_folder(path, databases, known, excluded):
    """Read one level on a worker, using thread-owned SQLite connections."""
    names = set()
    children = []
    real = get_real_path(path)
    if os.path.islink(real):
        return 0, children
    with os.scandir(real) as entries:
        for entry in entries:
            child = path.rstrip('/') + '/' + entry.name
            if child in excluded:
                continue
            names.add(entry.name)
            if entry.is_dir(follow_symlinks=False):
                children.append(child)
    for database in databases:
        uri = Path(database).resolve().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True, timeout=.2)) as conn:
            known.update(name for name, in conn.execute(
                'SELECT name FROM nodes WHERE parent_id=?', (path,)))
            if database == databases[0]:
                # A verified scanner entry can precede catalog insertion.
                keys = [path.rstrip('/') + '/' + name for name in names - known]
                for start in range(0, len(keys), 400):
                    batch = keys[start:start + 400]
                    placeholders = ','.join('?' for _ in batch)
                    rows = conn.execute(
                        f"SELECT key FROM scan_state WHERE kind='entry' AND key IN ({placeholders}) "
                        "AND json_extract(value,'$.state')='verified'", batch)
                    known.update(key.rpartition('/')[2] for key, in rows)
    mask = TRACKED if names & known else 0
    if names - known:
        mask |= NEW
    return mask, children


class LazyScan:
    def __init__(self):
        self.queues = [deque()]
        self.pending = set()
        self.done = set()
        self.coverage = {}
        self.active = None
        self.cwd = None

    def enqueue(self, queue, path):
        if path not in self.pending and path not in self.done:
            queue.append(path)
            self.pending.add(path)

    def visit(self, cwd, roots):
        previous, self.cwd = self.cwd, cwd
        if not cwd:
            return
        returning = previous and previous.startswith(cwd.rstrip('/') + '/')
        if previous != cwd and not returning and previous is not None:
            # Keep this queue above the older traversal even after Back.
            priority = deque()
            for queue in self.queues:
                for _ in range(len(queue)):
                    path = queue.popleft()
                    if path == cwd or path.startswith(cwd + '/'):
                        priority.append(path)
                    else:
                        queue.append(path)
            self.queues.append(priority)
            if self.active and (self.active == cwd or self.active.startswith(cwd + "/")):
                self.owner = priority
            self.enqueue(priority, cwd)
        queue = self.queues[0] if returning else self.queues[-1]
        if returning and previous not in self.done and previous not in self.pending:
            self.queues.append(deque())
            self.enqueue(self.queues[-1], previous)
        for path in roots:
            self.enqueue(queue, path)

    def take(self):
        while len(self.queues) > 1 and not self.queues[-1]:
            self.queues.pop()
        if self.queues[-1]:
            self.owner = self.queues[-1]
            self.active = self.owner.popleft()
        return self.active

    def finish(self, mask, children):
        path = self.active
        self.pending.remove(path)
        self.done.add(path)
        self.active = None
        self.coverage[path] = self.coverage.get(path, 0) | mask
        parent = path.rpartition('/')[0]
        while parent:
            self.coverage[parent] = self.coverage.get(parent, 0) | mask
            parent = parent.rpartition('/')[0]
        for child in children:
            self.enqueue(self.owner, child)
