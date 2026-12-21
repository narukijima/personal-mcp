"""One private snapshot and one independently retained commit witness."""

import fcntl
import hmac
import os
import secrets
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .data import decode, digest, encode
from .records import IDENTIFIER, _parent
from .search import require
from .storage import STORE_LIMIT, read_file

HEADER = b"personal-memory\0v1\n"
LIVE = "current.pmem"
NEXT = "next.pmem"
ROOT = "witness"
TEMP = "writing"
ANCHOR = ".personal-memory-registration"
REGISTERING = HEADER + b"registering\n"
STAGE = ".personal-memory-registering"


def clock():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def tag(witness, domain, value):
    return hmac.digest(bytes.fromhex(witness["key"]), encode([domain, value]), "sha256").hex()


def home():
    return str(Path.home() / ".personal-memory-witness")


def private(info):
    require(info.st_uid == os.geteuid() and not info.st_mode & 0o077)


@contextmanager
def folder(path):
    require(os.path.isabs(path) and ".." not in path.split("/"))
    with _parent(path + "/_") as (fd, _):
        private(os.fstat(fd))
        yield fd


def read(fd, name):
    private(os.stat(name, dir_fd=fd, follow_symlinks=False))
    return read_file(fd, name, STORE_LIMIT)[0]


def create(fd, name, data):
    require(len(data) <= STORE_LIMIT)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=fd), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(fd)


def install(fd, source, dest):
    os.replace(source, dest, src_dir_fd=fd, dst_dir_fd=fd)
    os.fsync(fd)


def envelope(info, prefix=HEADER):
    body = encode(info)
    return prefix + digest(body).encode() + b"\n" + body


def unseal(raw, prefix=HEADER):
    require(raw.startswith(prefix))
    checksum, body = raw[len(prefix):].split(b"\n", 1)
    require(checksum == digest(body).encode())
    return decode(body)


def seal(w, info):
    create(w, TEMP, envelope(info))
    install(w, TEMP, ROOT)


def exists(fd, name):
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def empty_snapshot(uid):
    return HEADER + encode(dict(uid=uid, generation=0, sources={}, decisions={}, grants=[],
                                blocked={}, fragments=[], retired=[], cuts=[], holds=[]))


def location(fd):
    info = os.fstat(fd)
    return [info.st_dev, info.st_ino]


@contextmanager
def registration_lock():
    # The witness directory may not exist yet. Serialize first registration
    # and its recovery on the stable parent, always before locking the witness.
    with _parent(home()) as (parent, leaf):
        fcntl.flock(parent, fcntl.LOCK_EX)
        yield parent, leaf


def initialize(name, path):
    require(IDENTIFIER.fullmatch(name) and path == os.path.abspath(path))
    with registration_lock() as (parent, leaf), folder(path) as d:
        if any(exists(parent, k) for k in (ANCHOR, STAGE, leaf)):
            raise FileExistsError
        require(not os.listdir(d) and os.path.commonpath([home(), path]) != path)
        uid = secrets.token_hex(16)
        info = dict(name=name, path=path, uid=uid, generation=0,
                    key=secrets.token_hex(32), sha=digest(empty_snapshot(uid)),
                    log={}, pending=None, time=clock())
        intent = dict(witness=info, directory=location(d))
        create(parent, STAGE, envelope(intent, REGISTERING))
        install(parent, STAGE, ANCHOR)
        finish_registration(parent, leaf, intent)


def install_initial(fd, temp, dest, expected):
    # Only an exact prefix of our own initial write may be discarded.
    if exists(fd, dest):
        require(not exists(fd, temp) and read(fd, dest) == expected)
    else:
        if exists(fd, temp):
            require(expected.startswith(read(fd, temp)))
            os.unlink(temp, dir_fd=fd)
        create(fd, temp, expected)
        install(fd, temp, dest)
    os.fsync(fd)


def finish_registration(parent, leaf, intent):
    info = intent["witness"]
    initial = empty_snapshot(info["uid"])
    require(info["generation"] == 0 and info["sha"] == digest(initial)
            and info["log"] == {} and info["pending"] is None and clock() >= info["time"])
    require(read(parent, ANCHOR) == envelope(intent, REGISTERING))
    with folder(info["path"]) as d:
        require(location(d) == intent["directory"] and set(os.listdir(d)) <= {NEXT, LIVE})
        if not exists(parent, leaf):
            require(not os.listdir(d))
            os.mkdir(leaf, mode=0o700, dir_fd=parent)
        os.fsync(parent)
        with folder(home()) as w:
            fcntl.flock(w, fcntl.LOCK_EX)
            require(set(os.listdir(w)) <= {TEMP, ROOT})
            if os.listdir(w):
                require(read(d, LIVE) == initial)
            install_initial(d, NEXT, LIVE, initial)
            install_initial(w, TEMP, ROOT, envelope(info))
            current(w, d, info)
            ready = HEADER + info["uid"].encode()
            if exists(parent, STAGE):
                require(ready.startswith(read(parent, STAGE)))
                os.unlink(STAGE, dir_fd=parent)
            create(parent, STAGE, ready)
            install(parent, STAGE, ANCHOR)
            require(read(parent, ANCHOR) == ready)


def registration(name, reviewed=None):
    """Inspect or explicitly resume a first registration. Never repair an active anchor."""
    with registration_lock() as (parent, leaf):
        if not exists(parent, ANCHOR):
            # The first atomic publish never happened. No data writes were possible.
            require(not exists(parent, leaf) and exists(parent, STAGE))
            raw = read(parent, STAGE)
            require(REGISTERING.startswith(raw) or raw.startswith(REGISTERING))
            if reviewed is None:
                return dict(phase="unpublished", check=digest(raw))
            require(reviewed == digest(raw))
            os.unlink(STAGE, dir_fd=parent)
            os.fsync(parent)
            return dict(status="unregistered")
        raw = read(parent, ANCHOR)
        if not raw.startswith(REGISTERING):
            require(reviewed is None)
            return None  # Normal recovery still requires a matching ready anchor and witness.
        intent = unseal(raw, REGISTERING)
        info = intent["witness"]
        require(info["name"] == name)
        if reviewed is None:
            return dict(phase="registering", directory=info["path"], check=digest(raw))
        require(reviewed == digest(raw))
        finish_registration(parent, leaf, intent)
        return dict(status="ready", generation=0)


def unpack(data, info):
    require(data.startswith(HEADER) and digest(data) == info["sha"])
    state = decode(data[len(HEADER):])
    require(state["uid"] == info["uid"] and state["generation"] == info["generation"])
    return state


def current(w, d, info):
    require(not info["pending"] and os.listdir(w) == [ROOT] and os.listdir(d) == [LIVE])
    return unpack(read(d, LIVE), info)


@contextmanager
def locked(name, *, write=False):
    with folder(home()) as w:
        fcntl.flock(w, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        info = unseal(read(w, ROOT))
        with _parent(home()) as (parent, _):
            require(read(parent, ANCHOR) == HEADER + info["uid"].encode())
        require(info["name"] == name and clock() >= info["time"])
        with folder(info["path"]) as d:
            yield w, d, info


def finish(w, d, info):
    pending = info["pending"]
    require(os.listdir(w) == [ROOT] and set(os.listdir(d)) <= {LIVE, NEXT})
    if NEXT in os.listdir(d):
        require(digest(read(d, NEXT)) == pending["sha"])
        if LIVE in os.listdir(d):
            require(digest(read(d, LIVE)) == info["sha"])
        install(d, NEXT, LIVE)
    require(os.listdir(d) == [LIVE])
    unpack(read(d, LIVE), dict(info, **pending))
    os.fsync(d)
    info["log"][pending["op"]] = [pending["plan"], pending["generation"], pending["time"]]
    info.update(sha=pending["sha"], generation=pending["generation"],
                time=pending["time"], pending=None)
    seal(w, info)
    current(w, d, info)


def receipt(info, op):
    plan, generation, timestamp = info["log"][op]
    return dict(op=op, status="committed", generation=generation, time=timestamp, plan=plan)


def commit(w, d, info, state, op, plan):
    if op in info["log"]:
        require(info["log"][op][0] == plan)
        return receipt(info, op)
    require(state["generation"] == info["generation"] + 1 and not info["pending"])
    data = HEADER + encode(state)
    create(d, NEXT, data)
    now = clock()
    require(now >= info["time"])
    info["pending"] = dict(op=op, plan=plan, sha=digest(data), time=now,
                           generation=state["generation"])
    seal(w, info)
    finish(w, d, info)
    return receipt(info, op)


def status(name, op):
    with locked(name) as (w, d, info):
        if info["pending"]:
            return dict(op=op, status="pending" if info["pending"]["op"] == op else "unknown")
        current(w, d, info)
        os.fsync(d)
        os.fsync(w)
        if op in info["log"]:
            return receipt(info, op)
        return dict(op=op, status="uncommitted")


def recover(name, snapshot=None, reviewed=None):
    """Owner-only, forward recovery. Never elect a snapshot by its generation alone."""
    with locked(name, write=True) as (w, d, info):
        if reviewed is not None:
            require(reviewed == tag(info, "recover", info))
        require(set(os.listdir(w)) <= {ROOT, TEMP} and set(os.listdir(d)) <= {LIVE, NEXT})
        if TEMP in os.listdir(w):
            read(w, TEMP)
            os.unlink(TEMP, dir_fd=w)
            os.fsync(w)
        expected = info["pending"] or info
        if snapshot:
            with _parent(snapshot) as (fd, leaf):
                raw = read(fd, leaf)
            unpack(raw, dict(info, **expected))
            if LIVE in os.listdir(d):
                read(d, LIVE)
            if NEXT in os.listdir(d):
                read(d, NEXT)
                os.unlink(NEXT, dir_fd=d)
            create(d, NEXT, raw)
            install(d, NEXT, LIVE)
        if info["pending"]:
            require(clock() >= expected["time"])
            finish(w, d, info)
        elif NEXT in os.listdir(d):
            unpack(read(d, LIVE), info)
            read(d, NEXT)
            os.unlink(NEXT, dir_fd=d)
            os.fsync(d)
        current(w, d, info)
        os.fsync(w)
        os.fsync(d)
        return dict(status="ready", generation=info["generation"])
