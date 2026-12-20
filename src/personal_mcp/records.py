"""Validate the allowlist and reopen each record for every request."""

import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator

IDENTIFIER = re.compile(r"[a-z][a-z0-9-]{0,47}")
MAX_BYTES = 65_536
Identity = tuple[int, int]


@dataclass(frozen=True)
class Record:
    path: str
    identity: Identity

    def read(self) -> str:
        return _snapshot(self.path, self.identity)[1]


def allowlist(specs: list[str]) -> dict[str, Record]:
    records = {}
    seen = set()
    for spec in specs:
        key, _, path = spec.partition("=")
        if not IDENTIFIER.fullmatch(key) or key in records:
            raise ValueError
        if not path.endswith((".md", ".txt")) or ".." in path.split("/"):
            raise ValueError
        identity, _ = _snapshot(path)
        if identity in seen:
            raise ValueError
        seen.add(identity)
        records[key] = Record(path, identity)
    return records


@contextmanager
def _parent(path: str) -> Iterator[tuple[int, str]]:
    # The process never changes its working directory. Walk one component
    # at a time so O_NOFOLLOW applies to every directory, including ancestors.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    *parts, leaf = path.split("/")
    directory = os.open("/" if path.startswith("/") else ".", flags)
    try:
        for part in parts:
            if part in ("", "."):
                continue
            child = os.open(part, flags, dir_fd=directory)
            previous, directory = directory, child
            os.close(previous)
        yield directory, leaf
    finally:
        os.close(directory)


def _signature(info: os.stat_result, expected: Identity | None):
    identity = info.st_dev, info.st_ino
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError
    if expected is not None and identity != expected:
        raise ValueError
    if info.st_size > MAX_BYTES:
        raise ValueError
    return identity, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _snapshot(path: str, expected: Identity | None = None) -> tuple[Identity, str]:
    with _parent(path) as (directory, leaf):
        def inspect_path():
            return _signature(os.stat(leaf, dir_fd=directory, follow_symlinks=False), expected)

        before = inspect_path()
        fd = os.open(leaf, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
        try:
            if _signature(os.fstat(fd), expected) != before:
                raise ValueError
            data = os.read(fd, MAX_BYTES + 1)
            if len(data) != before[1] or b"\0" in data:
                raise ValueError
            if _signature(os.fstat(fd), expected) != before or inspect_path() != before:
                raise ValueError
        finally:
            os.close(fd)
    return before[0], data.decode("utf-8")
