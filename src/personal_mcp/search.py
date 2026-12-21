"""Read an explicitly reviewed, immutable selection from a local conversation store."""

import os
import re
import stat
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_FLOOR, localcontext

from .data import decode, digest, encode, load
from .lexical import Lexical, excerpt_start, shortlist
from .records import MAX_BYTES
from .storage import STORE_LIMIT, read_file, signature, target

FORMAT = "personal-mcp/search/1"
HASH = re.compile("[0-9a-f]{64}")
OUTDATED = "Search unavailable. Check the selection and store locally, then restart."
ERRORS = (ValueError, TypeError, LookupError, OSError, OverflowError, RecursionError, MemoryError)


class Outdated(ValueError):
    pass


def require(condition):
    if not condition:
        raise ValueError


@dataclass(frozen=True, order=True, slots=True)
class Instant:
    second: datetime
    fraction: str

    def isoformat(self):
        base = self.second.isoformat()
        if not self.fraction:
            return base
        return base[:-6] + "." + self.fraction.ljust(6, "0") + "+00:00"


def stamp(value):
    """Compare exact fractional digits rather than rounded microseconds."""
    if type(value) in (int, float):
        epoch = Decimal(str(value))
        seconds = int(epoch.to_integral_value(rounding=ROUND_FLOOR))
        moment = datetime.fromtimestamp(seconds, timezone.utc)
        with localcontext() as context:
            context.prec = 350  # Also handle a negative subnormal before the epoch.
            fraction = format(epoch - seconds, "f").partition(".")[2]
    else:
        require(isinstance(value, str) and len(value) <= 350)
        match = re.fullmatch(
            r"(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{8})[Tt ]"
            r"(?:[0-9]{2}:[0-9]{2}(?::[0-9]{2})?|[0-9]{4}(?:[0-9]{2})?)"
            r"(?:[.,]([0-9]{1,324}))?(?:Z|[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9])",
            value,
        )
        require(match and not value.endswith(("-00:00", "-0000")))
        if match[1]:
            # Fractional minutes cannot be interpreted as fractional seconds.
            require(re.search(r"[Tt ](?:[0-9]{6}|[0-9]{2}:[0-9]{2}:[0-9]{2})[.,]", value))
        moment = datetime.fromisoformat(value).astimezone(timezone.utc)
        fraction = match[1] or ""
    return Instant(moment.replace(microsecond=0), fraction.rstrip("0"))


def instant(value):
    try:
        return stamp(value)
    except (ValueError, OverflowError, OSError):
        return None


def label(value):
    require(isinstance(value, str) and value.strip() and value.isprintable()
            and len(value.encode()) <= 256)
    return value


@dataclass(frozen=True, slots=True)
class Row:
    product: str
    thread: str
    message: str
    role: str
    created: Instant | None
    updated: Instant | None
    project: str | None
    verified: bool
    links: tuple
    source: str
    pointer: str
    parts: tuple

    @classmethod
    def selected(cls, entry, grant, grants):
        require(isinstance(grant, dict)
                and not grant.keys() - {"project", "owner_verified", "links", "source"})
        project = label(grant["project"]) if "project" in grant else None
        verified = grant.get("owner_verified", False)
        links = grant.get("links", [])
        require(type(verified) is bool and isinstance(links, list)
                and all(HASH.fullmatch(key) for key in links))
        sources = entry["sources"]
        if "source" in grant:
            require(HASH.fullmatch(grant["source"]))
            source = sources[grant["source"]]
        else:
            source, = sources.values()
        require(HASH.fullmatch(source["source_sha256"]) and len(source["pointer"].encode()) <= 1024)
        record = entry["record"]
        require(record["product"] in ("chatgpt", "claude")
                and record["role"] in ("user", "human", "assistant")
                and isinstance(record["parts"], list) and any(record["parts"])
                and all(isinstance(p, str) for p in record["parts"]))
        require(not verified or record["role"] in ("user", "human"))
        return cls(record["product"], label(record["thread_id"]), label(record["message_id"]),
                   record["role"], instant(record["created_at"]), instant(record["updated_at"]),
                   project, verified, tuple(k for k in links if k in grants),
                   source["source_sha256"], source["pointer"],
                   tuple(record["parts"]))


def selection(scope, reviewed, policy_bytes, store_bytes):
    require(HASH.fullmatch(reviewed) and digest(policy_bytes) == reviewed)
    policy = decode(policy_bytes)
    require(isinstance(policy, dict) and policy["format"] == FORMAT and policy["scope"] == scope
            and not policy.keys() - {"format", "scope", "store_sha256", "coverage",
                                     "versions", "aliases"}
            and policy["store_sha256"] == digest(store_bytes))
    coverage = policy["coverage"]
    require(coverage in ("complete", "partial", "unsynced"))
    aliases = policy.get("aliases", [])
    require(isinstance(aliases, list) and len(aliases) <= 256)
    for pair in aliases:
        require(isinstance(pair, list) and len(pair) == 2)
        for term in pair:
            label(term)
    grants = policy["versions"]
    require(isinstance(grants, dict) and grants)
    state = load(store_bytes)
    require(scope == state["scope"])
    # Reject a stale selection as a whole. Never silently shrink the corpus.
    rows = {key: Row.selected(state["versions"][key], grant, grants)
            for key, grant in grants.items()}
    return coverage, aliases, rows


def pin(path):
    with target(path, ".json") as (directory, leaf):
        data, sig = read_file(directory, leaf, STORE_LIMIT)
        parent = os.fstat(directory)
        return data, (path, parent.st_dev, parent.st_ino, sig)


def check_file(path, dev, ino, expected):
    """Re-walk the physical path and require current read access without reading the body."""
    with target(path, ".json") as (directory, leaf):
        parent = os.fstat(directory)
        require((parent.st_dev, parent.st_ino) == (dev, ino)
                and signature(directory, leaf) == expected)
        fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_mode & 0o444
                    and (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
                         info.st_ctime_ns) == expected and signature(directory, leaf) == expected)
        finally:
            os.close(fd)


class Search:
    def __init__(self, scope, store, allow, reviewed):
        policy, first = pin(allow)
        data, second = pin(store)
        self.files = first, second
        self.coverage, self.aliases, self.rows = selection(scope, reviewed, policy, data)
        del policy, data
        self.scopes = OrderedDict()
        self.index = None
        self.check()
        if self.coverage != "unsynced":
            ordered = sorted(self.rows, key=lambda k: (self.rows[k].message, k))
            self.index = Lexical({k: "".join(self.rows[k].parts) for k in ordered})
            self.check()

    def check(self):
        try:
            require(self.files)
            for pin_info in self.files:
                check_file(*pin_info)
        except ERRORS:
            self.files = self.index = None
            self.rows.clear()
            self.aliases.clear()
            self.scopes.clear()
            raise Outdated from None

    def call(self, tool, args):
        self.check()
        try:
            require(tool in ("search_records", "read_version")
                    and all(value is not None for value in args.values()))
            if self.coverage == "unsynced":
                return {"coverage": "unsynced", "status": "restart_after_sync"}
            if tool == "search_records":
                result = self._search(**args)
            else:
                result = self._read(**args)
            require(len(encode(result)) <= MAX_BYTES)
            return result
        finally:
            self.check()

    def _filtered(self, project, product, role, thread, owner_only, since, until, unknown_time):
        filters = project, product, role, thread, owner_only, since, until, unknown_time
        if filters in self.scopes:
            self.scopes.move_to_end(filters)
            return self.scopes[filters]
        keys = {}
        unknown = unverified = False
        for key in self.index.texts:
            r = self.rows[key]
            if ((project and r.project != project) or (product and r.product != product)
                    or (role and r.role != role) or (thread and r.thread != thread)):
                continue
            if owner_only and not r.verified:
                unverified = True
                continue
            if unknown_time and r.created is not None:
                continue
            if since or until:
                if r.created is None:
                    unknown = True
                    continue
                if (since and r.created < since) or (until and r.created >= until):
                    continue
            keys[key] = None
        warnings = []
        if unknown:
            warnings.append("unknown_time_excluded")
        if unverified:
            warnings.append("owner_verification_missing")
        if len(self.scopes) >= 4:
            self.scopes.popitem(last=False)
        result = self.index.scope(keys), warnings
        self.scopes[filters] = result
        return result

    def _search(self, query, *, mode="ranked", project=None, product=None, role=None,
               thread=None, since=None, until=None, owner_only=False, unknown_time=False,
               aliases=True, links=True):
        require(isinstance(query, str) and query.strip() and len(query.encode()) <= 2048
                and len(query.split()) <= 32 and mode in ("ranked", "wide", "literal"))
        require(all(type(x) is bool for x in (aliases, links, owner_only, unknown_time)))
        require(product in (None, "chatgpt", "claude") and role in (None, "user", "human", "assistant"))
        for value in (project, thread):
            if value is not None:
                label(value)
        require(all(v is None or isinstance(v, str) for v in (since, until)))
        low = stamp(since) if since is not None else None
        high = stamp(until) if until is not None else None
        require(not (low and high and low >= high) and not (unknown_time and (low or high)))
        scope, warnings = self._filtered(project, product, role, thread, owner_only, low, high,
                                        unknown_time)
        if mode == "literal":
            rank = scope.literal(query)
        else:
            rank = scope.search(query, self.aliases if aliases else ())
            if mode == "ranked":
                rank = shortlist(rank)
        # Keep independent provenance but prevent repeated copies from
        # occupying the entire first page ahead of a conflicting statement.
        distinct, repeated, seen = [], [], set()
        for candidate in rank:
            body = self.index.texts[candidate[0]]
            (repeated if body in seen else distinct).append(candidate)
            seen.add(body)
        positions = {key: pos for key, _, pos in rank}
        shown = {}
        omitted = False

        def add(key, linked):
            nonlocal omitted
            if key in shown:
                return
            if len(shown) == 5:
                omitted = True
                return
            text = self.index.texts[key]
            pos = positions.get(key, 0)
            start = excerpt_start(text, pos)
            if mode == "literal":
                start = min(pos, max(0, len(text) - 240))
            shown[key] = self.passage(key, start, 240)
            if linked:
                shown[key]["linked"] = True

        for key, _, _ in distinct + repeated:
            add(key, False)
            # A direct match may already be visible through another link.
            # Visit its edges once, without recursing through link-only hits.
            if links and mode != "literal" and key in shown:
                for target_key in self.rows[key].links:
                    if target_key in scope.keys:
                        add(target_key, True)
                    if omitted:
                        break
            if omitted:
                break
        result = {"coverage": self.coverage, "hits": list(shown.values())}
        if warnings:
            result["warnings"] = warnings
        if omitted or len(encode(result)) > 16 * 1024:
            result["warnings"] = [*warnings, "more_matches"]
            while len(encode(result)) > 16 * 1024:
                result["hits"].pop()
        return result

    def passage(self, version, start, length):
        row = self.rows[version]
        text = self.index.texts[version]
        return dict(version=version, product=row.product, thread=row.thread, message=row.message,
                    project=row.project, role=row.role, owner_verified=row.verified,
                    created=row.created.isoformat() if row.created else None,
                    updated=row.updated.isoformat() if row.updated else None,
                    start=start, total=len(text), text=text[start:start+length])

    def _read(self, version, *, start=0, length=4096):
        require(HASH.fullmatch(version) and version in self.rows and type(start) is int
                and 0 <= start < len(self.index.texts[version])
                and type(length) is int and 1 <= length <= MAX_BYTES)
        row = self.rows[version]
        offset = start
        for part, piece in enumerate(row.parts):
            if offset < len(piece):
                break
            offset -= len(piece)
        while True:
            result = self.passage(version, start, length)
            end = start + len(result["text"])
            result.update(coverage=self.coverage, source_sha256=row.source, pointer=row.pointer,
                          part=part, offset=offset, next=end if end < result["total"] else None)
            if len(encode(result)) <= MAX_BYTES:
                return result
            require(length > 1)
            length //= 2
