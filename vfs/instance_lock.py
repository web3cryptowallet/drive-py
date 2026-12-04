"""Process lifetime lock for a SQLite application instance (Linux/Unix)."""
import errno
import fcntl
import os


class DatabaseLocked(RuntimeError):
    """Another cooperating process currently owns the lock."""


def process_running(pid):
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class DatabaseLockObserver:
    """Read another owner's status without modifying its sidecar or database."""
    def __init__(self, database):
        self.database = os.path.realpath(os.path.expanduser(database))
        self.path = self.database + '.lock'

    def status(self):
        pid, held = None, False
        try:
            with open(self.path, 'r') as stream:
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN):
                        raise
                    held = True
                else:
                    fcntl.flock(stream, fcntl.LOCK_UN)
                try:
                    pid = int(stream.read(64).strip())
                    if pid <= 0:
                        pid = None
                except ValueError:
                    pass
        except FileNotFoundError:
            pass
        return dict(database=self.database, path=self.path, pid=pid,
                    running=process_running(pid), held=held,
                    external=held and pid != os.getpid())


class DatabaseInstanceLock:
    def __init__(self, database):
        self.database = os.path.realpath(os.path.expanduser(database))
        self.path = self.database + '.lock'
        self.pid = os.getpid()
        self.file = open(self.path, 'a+')
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            self.file.close()
            if error.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            raise DatabaseLocked(f'Database locked by another app instance: {database}') from error
        self.file.seek(0)
        self.file.truncate()
        self.file.write(str(self.pid) + '\n')
        self.file.flush()

    def status(self):
        """Inspect the recorded owner without treating a leftover sidecar as held."""
        return dict(database=self.database, path=self.path, pid=self.pid,
                    running=process_running(self.pid), held=not self.file.closed,
                    external=False)

    def close(self):
        # Keep the inode: unlinking allows a third process to bypass a waiter.
        self.file.close()
