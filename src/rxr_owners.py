"""Live Rex shell markers published by rxr.zsh, independent of pane history."""
import fcntl
import os
import re
import stat
import struct
import sys


_UNKNOWN = ('', '')
_MARKER = re.compile(r'\.shell-[1-9][0-9]*')
_BLOCK = re.compile(rb'(block:[0-9A-Za-z][0-9A-Za-z_-]*)\n')
_OPEN = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY


def _owned(fd, pid):
    """Ask for the actual whole-file writer. A failed lock attempt can't identify it."""
    # F_GETLK takes a native struct flock. A read query ignores the shared lock
    # a new shell takes on the old marker while replacing it.
    if sys.platform == 'darwin':
        layout = struct.Struct('qqihh')
        query = layout.pack(0, 0, 0, fcntl.F_RDLCK, os.SEEK_SET)
        start, length, owner, kind, _ = layout.unpack(fcntl.fcntl(fd, fcntl.F_GETLK, query))
    elif sys.platform == 'linux':
        layout = struct.Struct('hhqqi4x')
        query = layout.pack(fcntl.F_RDLCK, os.SEEK_SET, 0, 0, 0)
        kind, _, start, length, owner = layout.unpack(fcntl.fcntl(fd, fcntl.F_GETLK, query))
    else:
        return False
    return kind == fcntl.F_WRLCK and start == length == 0 and str(owner) == pid


def shell_owner(state, pid):
    """Return (block, generation), None for legacy lookup, or ('', '') on uncertainty."""
    pid = str(pid)
    name = '.shell-' + pid
    if not _MARKER.fullmatch(name):
        return _UNKNOWN
    path = os.path.join(state, name)
    try:
        fd = os.open(path, os.O_RDONLY | _OPEN)
    except FileNotFoundError:
        return None
    except OSError:
        return _UNKNOWN

    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.geteuid() or info.st_nlink != 1 or info.st_size > 4096):
            return _UNKNOWN
        data = os.read(fd, info.st_size)
        match = _BLOCK.fullmatch(data)
        if not match or len(data) != info.st_size or not _owned(fd, pid):
            return _UNKNOWN
        current = os.lstat(path)
        if not os.path.samestat(info, current) or info.st_ctime_ns != current.st_ctime_ns:
            return _UNKNOWN
        generation = '%d.%d.%d' % (info.st_dev, info.st_ino, info.st_mtime_ns)
        return match[1].decode('ascii'), generation
    except OSError:
        return _UNKNOWN
    finally:
        os.close(fd)


def _remove_stale(path):
    fd = os.open(path, os.O_RDWR | _OPEN)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
            return
        # Conflict with both the live writer and the publisher's shared lock.
        # Lock just one byte so GC can never look like a live shell.
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1)
        if os.path.samestat(info, os.lstat(path)):
            os.unlink(path)
    finally:
        os.close(fd)


def clean_owners(state):
    """Remove unlocked PID markers. A busy lock or a failed check leaves the file alone."""
    try:
        names = os.listdir(state)
    except OSError:
        return
    for name in names:
        if not _MARKER.fullmatch(name):
            continue
        try:
            _remove_stale(os.path.join(state, name))
        except OSError:
            pass
