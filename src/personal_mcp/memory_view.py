"""Evaluate facts at an effective instant and record cutoff, then filter disclosure."""

from collections import Counter
from heapq import heappop, heappush

from .data import encode
from .search import label, require, stamp


class Narrow(ValueError):
    """The authorized result needs a smaller selection."""


def utc(value):
    require(isinstance(value, str))
    instant = stamp(value)
    require(len(instant.fraction) <= 6)
    return instant.second.replace(microsecond=int(instant.fraction.ljust(6, "0"))).isoformat(
        timespec="microseconds")


def opened(row, now):
    return row["start"] <= now and (row["until"] is None or now < row["until"])


def held_at(marker, at, known):
    """An erased side of a conflict retains only bitemporal bounds and releases."""
    when, first, limit, releases = marker
    return (when <= at and first <= known and (limit is None or known < limit)
            and not any(start <= at and seq <= known for start, seq in releases))


def timeline(state, project, item, at, known, *, resolving=False, group=None):
    """Only explicit resolution or full replacement can settle an earlier dispute."""
    rows = {key: r for key, r in state["decisions"].items()
            if r["project"] == project and r["item"] == item
            and r["seq"] <= known and r["start"] <= at}
    ends = {}
    settled = {}
    for key, row in rows.items():
        for when, seq, settles in row["ends"]:
            if seq <= known and when <= at:
                ends[key] = min(ends.get(key, when), when)
                if settles:
                    settled[key] = max(settled.get(key, when), when)
    # Sweep beginnings. Closed and expired decisions can still have overlapped
    # earlier. Arrival order and dictionary iteration must not break ties.
    active, conflict, uncontested = set(), set(), set()
    counts = Counter()
    expiries = []
    for key in sorted(rows, key=lambda k: rows[k]["start"]):
        row = rows[key]
        start = row["start"]
        if row["value"] is None or key in ends and ends[key] <= start:
            continue
        while expiries and expiries[0][0] <= start:
            _, expired = heappop(expiries)
            active.remove(expired)
            uncontested.discard(expired)
            value = rows[expired]["value"]
            counts[value] -= 1
            if not counts[value]:
                del counts[value]
        stop = ends.get(key)
        if row["until"] and (not stop or row["until"] < stop):
            stop = row["until"]
        if stop:
            heappush(expiries, (stop, key))
        active.add(key)
        counts[row["value"]] += 1
        uncontested.add(key)
        if len(counts) > 1:
            # Every row joins the conflict set at most once.
            conflict.update(uncontested)
            uncontested.clear()
    conflict.difference_update(settled)
    held = set()
    for key, when, first, *bounds in state["holds"]:
        # A three-field marker from an earlier snapshot has no upper bound.
        limit = bounds[0] if bounds else None
        if (key in rows and when <= at and first <= known and (limit is None or known < limit)
                and key not in settled and (key not in ends or ends[key] > when)):
            held.add(key)
    # Item holds survive even when every original decision is gone. An
    # owner resolving an empty item supplies its keyed group explicitly.
    if group is None and rows:
        group = next(iter(rows.values())).get("group")
    barriers = [m[0] for m in state.get("disputes", {}).get(group, []) if held_at(m, at, known)]
    live = {k for k in active if k not in ends and opened(rows[k], at)}
    if conflict or held or barriers:
        candidates = live | conflict | held
        # A separately cited notice may put all earlier rivals on hold.
        # It never selects a winner or turns a private conflict into a public one.
        last_start = max(barriers + [rows[c]["start"] for c in candidates])
        notices = {k for k, r in rows.items() if k not in ends and r["reason"] in
                   ("held", "stopped", "deleted") and last_start < r["start"]}
        if notices and not resolving:
            last = max(rows[k]["start"] for k in notices)
            notices = {k for k in notices if rows[k]["start"] == last}
            reasons = {rows[k]["reason"] for k in notices}
            return rows, rows[min(notices)]["reason"], notices, len(reasons) > 1
        hidden = bool(held or barriers) or len({rows[k]["value"] for k in candidates}) < 2
        return rows, "conflict", candidates, hidden
    if live:
        return rows, None, live, False
    # Explain the most recent terminal event. Never fall back to an earlier
    # public decision because the new one lacks permission.
    terminal = {}
    for key, r in rows.items():
        if key in ends:
            continue
        if r["value"] is None:
            terminal[key] = (r["start"], r["reason"])
        elif r["until"] and r["until"] <= at:
            terminal[key] = (r["until"], "expired")
    if not terminal:
        return rows, None, set(), False
    last = max(t for t, reason in terminal.values())
    keys = {key for key, (t, reason) in terminal.items() if t == last}
    reasons = {terminal[key][1] for key in keys}
    return rows, terminal[min(keys)][1], keys, len(reasons) > 1


def evidence(state, row):
    return [{k: state["sources"][ref][k] for k in
             ("product", "message_id", "version", "start", "end", "quote")}
            for ref in row["sources"]]


def project_item(state, project, item, at, known, allowed):
    rows, reason, keys, hidden = timeline(state, project, item, at, known)
    if hidden or not keys:
        return None
    visible = keys & allowed
    if not visible:
        return None
    if reason == "conflict" and ({rows[k]["value"] for k in visible}
                                 != {rows[k]["value"] for k in keys}):
        return None
    facts = []
    for key in visible:
        row = rows[key]
        for cite in evidence(state, row):
            facts.append(dict(cite, value=row["value"], effective=row["start"],
                              until=row["until"]))
    facts.sort(key=encode)
    return dict(value=None if reason else facts[0]["value"], reason=reason, sources=facts)


def outcome(fact):
    values = frozenset(source["value"] for source in fact["sources"])
    return fact["value"], fact["reason"], values


def selection(args):
    items = args["items"]
    require(isinstance(items, list) and 1 <= len(items) <= 32
            and len({label(item) for item in items}) == len(items))
    return items


def query(state, project, profile, purpose, tool, args, now):
    require(isinstance(args, dict) and args["project"] == project)
    latest = state["generation"]

    def effective(value):
        value = utc(value)
        require(value <= now)
        return value

    def cutoff(value):
        # Out-of-range positive cutoffs mean "all records through this number".
        # No disclosure of the latest global sequence in success or errors.
        require(type(value) is int and 0 <= value < 2**63)
        return value

    diff = tool == "memory_diff"
    if diff:
        require(args.keys() == {"project", "items", "axis", "from", "to", "fixed"})
        items = selection(args)
        axis = args["axis"]
        if axis == "effective":
            before, after = [(effective(args[k]), cutoff(args["fixed"])) for k in ("from", "to")]
        else:
            require(axis == "known")
            before, after = [(effective(args["fixed"]), cutoff(args[k])) for k in ("from", "to")]
        require(before <= after)
        feature = "diff"
    else:
        require(tool == "memory_state" and not args.keys() - {"project", "items", "at", "known_by"})
        items = selection(args) if "items" in args else sorted({
            row["item"] for row in state["decisions"].values() if row["project"] == project})
        after = (effective(args.get("at", now)), cutoff(args.get("known_by", latest)))
        feature = "history" if "at" in args or "known_by" in args else "current"
    allowed = {g["decision"] for g in state["grants"] if g["profile"] == profile
               and g["purpose"] == purpose and feature in g["features"] and opened(g, now)}
    groups = {}
    for key, row in state["decisions"].items():
        if row["project"] == project:
            groups.setdefault(row["item"], {})[key] = row
    result = {}
    count = 0
    for item in items:
        subset = dict(state, decisions=groups.get(item, {}))
        right = project_item(subset, project, item, *after, allowed)
        if not right:
            continue
        if diff:
            left = project_item(subset, project, item, *before, allowed)
            if not left:
                continue
            count += len(left["sources"])
            change = ("changed" if outcome(left) != outcome(right) else
                      "evidence" if left != right else "unchanged")
            result[item] = dict(before=left, after=right, change=change)
        else:
            result[item] = right
        count += len(right["sources"])
        if count > 5:
            raise Narrow
    require(result)
    response = dict(project=project, view=feature, items=result)
    if len(encode(response)) > 16384:
        raise Narrow
    return response
