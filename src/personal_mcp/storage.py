"""Bounded local I/O for a trusted, private directory on macOS or Linux."""

import fcntl
import os
import secrets
import stat
import time
from contextlib import contextmanager

from .records import _parent

SOURCE_LIMIT = 64 * 1024 * 1024
STORE_LIMIT = 256 * 1024 * 1024


@contextmanager
def target(path, suffix, *, lock=False):
    if not path.endswith(suffix) or ".." in path.split("/"):
        raise ValueError
    with _parent(path) as (directory, leaf):
        if lock:
            # Lock the stable directory, not the inode we are about to replace.
            deadline = time.monotonic() + 3
            while True:
                try:
                    fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
        yield directory, leaf


def signature(directory, leaf):
    info = os.stat(leaf, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def read_file(directory, leaf, limit):
    before = signature(directory, leaf)
    if before[2] > limit:
        raise ValueError
    fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != before[:2] or not stat.S_ISREG(info.st_mode):
            raise ValueError
        data = stream.read(before[2] + 1)
        if len(data) != before[2] or signature(directory, leaf) != before:
            raise ValueError
    return data, before


def publish(directory, leaf, data, previous=None):
    """Install a complete file. Only a verified store update may replace a file."""
    if len(data) > STORE_LIMIT:
        raise ValueError
    temp = ".personal-" + secrets.token_hex(16)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(temp, flags, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        if previous is None:
            # Atomic no-clobber, even if another writer just claimed the name.
            os.link(temp, leaf, src_dir_fd=directory, dst_dir_fd=directory,
                    follow_symlinks=False)
        else:
            if signature(directory, leaf) != previous:
                raise ValueError
            os.replace(temp, leaf, src_dir_fd=directory, dst_dir_fd=directory)
            temp = None
    finally:
        if temp is not None:
            os.unlink(temp, dir_fd=directory)
    os.fsync(directory)
