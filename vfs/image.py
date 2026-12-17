"""Read-only disk image sessions shared by navigation and the scanner."""
import base64
from contextvars import ContextVar
import io
import json
import os
from pathlib import Path
import select
import stat
import subprocess
import weakref
from threading import RLock

from .nodes import VFSNode


image_open_progress = ContextVar("image_open_progress", default=None)


class ImageFile(io.RawIOBase):
    def __init__(self, image, path):
        self.image = image
        self.path = path
        self.offset = 0

    def seek(self, offset, whence=0):
        if whence or offset < 0:
            raise ValueError('Expected absolute byte offset')
        self.offset = offset
        return offset

    def read(self, size):
        data = base64.b64decode(self.image.request('read', self.path, self.offset, size))
        self.offset += len(data)
        return data


def stop_reader(process):
    try:
        process.stdin.close()
    except BrokenPipeError:
        pass
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
    process.stdout.close()


class DiskImage:
    def __init__(self, source, python, helper, handlers):
        self.source = source
        self.original = source.stat()
        self.root = f'/fs-{source.suffix[1:].lower()}>:{source}'
        self.lock = RLock()
        self.stats = {self.root: os.stat_result((stat.S_IFDIR, 0, 0, 1, 0, 0, 0, 0, 0, 0))}
        self.directories = {}
        self.process = subprocess.Popen(
            [python, Path(__file__).with_name('image_worker.py'), source, helper, *handlers],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self._close = weakref.finalize(self, stop_reader, self.process)
        try:
            self.list(self.root)
        except BaseException:
            self.close()
            raise

    def use_alias(self, alias):
        root = '/' + alias + ':' + self.source.name
        self.stats = {root + path[len(self.root):]: value for path, value in self.stats.items()}
        self.directories = {root + path[len(self.root):]: value
                            for path, value in self.directories.items()}
        self.root = root

    def close(self):
        with self.lock:
            self._close()

    def request(self, action, path, offset=0, size=0):
        with self.lock:
            if self.process.poll() is not None:
                raise OSError('Image reader stopped. Reopen the image.')
            current = self.source.stat()
            if (not os.path.samestat(current, self.original) or current.st_size != self.original.st_size
                    or current.st_mtime_ns != self.original.st_mtime_ns):
                raise OSError('Image changed. Reopen it before continuing.')
            relative = path[len(self.root):] or '/'
            if '..' in relative.split('/'):
                raise OSError('Invalid image path')
            self.process.stdin.write((json.dumps([action, relative, offset, size]) + '\n').encode())
            self.process.stdin.flush()
            pending = bytearray()
            while True:
                if not select.select([self.process.stdout], [], [], 60)[0]:
                    self.process.kill()
                    raise OSError('Image reader timed out')
                chunk = self.process.stdout.read1(65536)
                if not chunk:
                    raise OSError('Image reader stopped')
                pending.extend(chunk)
                while (end := pending.find(b'\n')) >= 0:
                    reply = json.loads(pending[:end])
                    del pending[:end + 1]
                    if 'progress' not in reply:
                        break
                    update = image_open_progress.get()
                    if update:
                        update(reply['progress'])
                else:
                    continue
                break
            if 'error' in reply:
                raise OSError(reply['error'])
            return reply['data']

    def list(self, path):
        with self.lock:
            if path not in self.directories:
                if not stat.S_ISDIR(self.stat(path).st_mode):
                    raise NotADirectoryError(path)
                names = []
                for name, mode, size, stamp in self.request('list', path):
                    names.append(name)
                    self.stats[path + '/' + name] = os.stat_result(
                        (mode, 0, 0, 1, 0, 0, size, stamp, stamp, stamp))
                self.directories[path] = names
            return self.directories[path]

    def stat(self, path):
        if path not in self.stats:
            parent = path.rpartition('/')[0]
            if parent != self.root and not parent.startswith(self.root + '/'):
                raise FileNotFoundError(path)
            self.list(parent)
        if path not in self.stats:
            raise FileNotFoundError(path)
        return self.stats[path]

    def info(self, path):
        st = self.stat(path)
        return dict(exists=True, is_dir=stat.S_ISDIR(st.st_mode), is_file=stat.S_ISREG(st.st_mode),
                    is_symlink=stat.S_ISLNK(st.st_mode), size=st.st_size, modified=st.st_mtime)

    def node(self, path, catalog=None):
        info = self.info(path)
        parent, _, name = path.rpartition('/')
        return VFSNode(path, name, info['is_dir'], parent_id=parent,
                       size=(catalog.size if catalog else 0) if info['is_dir'] else info['size'],
                       total_files=catalog.total_files if catalog else 0,
                       info=dict(catalog.info, status='tracked') if catalog else {'status': 'new'})

    def open(self, path):
        return ImageFile(self, path)
