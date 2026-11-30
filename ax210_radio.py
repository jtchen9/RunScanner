"""Process-shared AX210 exclusion: shared payload leases, exclusive scan leases.

Locks are advisory. Every cooperating scan/payload launcher must acquire one.
There is no network configuration or service manipulation in this module.
"""
import os
from pathlib import Path
import subprocess
import sys

LOCK_DIR = Path(__file__).resolve().parent / '.cache'
BUSY_EXIT = 75


class RadioBusy(RuntimeError):
    pass


def _open_lock(path):
    path = Path(path)
    try:
        path.parent.mkdir(mode=0o755)
    except FileExistsError:
        pass
    else:
        # A sudo capture may be the first creator. Keep the cache writable by
        # the codebase owner, rather than letting sudo's restrictive umask win.
        if os.geteuid() == 0:
            owner = path.parent.parent.stat()
            os.chown(path.parent, owner.st_uid, owner.st_gid)
        path.parent.chmod(0o755)
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        return os.open(path, flags)
    try:
        # flock on local Linux files works with a read-only descriptor. Both
        # pi and sudo capture can use this file; it contains no writable state.
        os.fchmod(fd, 0o644)
        return fd
    except BaseException:
        os.close(fd)
        raise


class RadioLease:
    def __init__(self, role, lock_dir=None):
        if role not in ('scan', 'traffic'):
            raise ValueError('radio role must be scan or traffic')
        self.role = role
        self.fd = self.gate_fd = None
        self.held = self.gate_held = False
        directory = Path(lock_dir) if lock_dir is not None else LOCK_DIR
        try:
            self.gate_fd = _open_lock(directory / 'ax210-traffic-intent.lock')
            self.fd = _open_lock(directory / 'ax210-radio.lock')
        except BaseException:
            self.close()
            raise

    def try_acquire(self):
        import fcntl
        if self.held:
            return True
        if self.fd is None:
            raise RuntimeError('radio lease already closed')
        if self.role == 'traffic':
            try:
                if not self.gate_held:
                    fcntl.flock(self.gate_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    self.gate_held = True
                fcntl.flock(self.fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                # Retain intent while waiting for the current scan to finish.
                return False
        else:
            try:
                fcntl.flock(self.gate_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            finally:
                # Scan holds intent only during acquisition. A waiting payload
                # can therefore prevent the next scan without interrupting this one.
                fcntl.flock(self.gate_fd, fcntl.LOCK_UN)
        self.held = True
        return True

    @property
    def pass_fds(self):
        if not self.held:
            raise RuntimeError('radio lease not acquired')
        return (self.fd,)

    def close(self):
        for name in ('fd', 'gate_fd'):
            fd = getattr(self, name, None)
            if fd is not None:
                os.close(fd)
                setattr(self, name, None)
        self.held = self.gate_held = False
        # Do not LOCK_UN the resource: an inherited child descriptor must keep
        # the lease alive if its parent exits before the radio operation does.

    def __enter__(self):
        try:
            if not self.try_acquire():
                raise RadioBusy('AX210 busy with traffic or another scan')
            return self
        except BaseException:
            self.close()
            raise

    def __exit__(self, *exc):
        self.close()


def main():
    if len(sys.argv) < 4 or sys.argv[1:3] != ['scan', '--']:
        raise SystemExit('Usage: ax210_radio.py scan -- COMMAND [ARGS...]')
    try:
        with RadioLease('scan') as lease:
            result = subprocess.run(sys.argv[3:], pass_fds=lease.pass_fds)
            return result.returncode if result.returncode >= 0 else 128 - result.returncode
    except RadioBusy:
        print('SCAN_DEFERRED: AX210 busy with traffic or another scan', file=sys.stderr)
        return BUSY_EXIT


if __name__ == '__main__':
    raise SystemExit(main())
