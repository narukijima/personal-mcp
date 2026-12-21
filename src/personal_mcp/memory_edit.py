"""Compile an owner proposal in memory. No write or authorization from input files."""

import re
import unicodedata

from .data import decode, digest, encode, identity, ingest, load
from .memory_store import tag
from .memory_view import held_at, opened, timeline, utc
from .records import IDENTIFIER
from .search import HASH, Row, label, require
from .storage import SOURCE_LIMIT, STORE_LIMIT, read_file, target


def fields(obj, keys, optional=""):
    required = set(keys.split())
    require(isinstance(obj, dict) and required <= obj.keys() <= required | set(optional.split()))


def names(values):
    require(isinstance(values, list) and values and len(set(values)) == len(values))
    for value in values:
        label(value)
    return values


def normalize(text):
    return unicodedata.normalize("NFKC", text.replace("\r\n", "\n").replace("\r", "\n"))


def fragments(text):
    # Conservative copy detection. Include short quotes in full.
    if len(text) <= 16:
        return {text}
    return {text[i:i+16] for i in range(len(text) - 15)}


class Overlap(ValueError):
    """A trusted owner must classify a potential copy before review."""


def check_retired(index, info, text):
    text = normalize(text)
    for n, blocked in index.blocked.items():
        # Entire bodies and exact approved passages are never re-importable.
        # Scan for embedded quotes too. For very short text, only an exact
        # match is conclusive. One common word can occur in unrelated notes.
        if n == len(text):
            require(tag(info, "text", text) not in blocked)
        elif 16 <= n <= 240:
            for i in range(len(text) - n + 1):
                require(tag(info, "text", text[i:i+n]) not in blocked)
    hashes = index.fragments
    return bool(hashes) and any(tag(info, "fragment", part) in hashes for part in fragments(text))


def validate_entry(entry):
    fields(entry, "record sources")
    record = entry["record"]
    chat = record["product"] == "chatgpt"
    fields(record, "product thread_id message_id role parts confidence attachments "
           "created_at updated_at parent_id" + (" node_id" if chat else ""))
    require(record["confidence"] == "label_only" and isinstance(record["attachments"], list))
    for a in record["attachments"]:
        fields(a, "", "id name mimeType" if chat else "file_name file_uuid")
        require(any(a.values()) and all(isinstance(v, str) for v in a.values()))
    if record["parent_id"] is not None:
        label(record["parent_id"])
    if chat:
        label(record["node_id"])
    for key in ("created_at", "updated_at"):
        value = record[key]
        if value is not None:
            require(type(value) in (int, float) if chat else isinstance(value, str))
            if not chat:
                utc(value)
    require(record["role"] in (("user", "assistant") if chat else ("human", "assistant")))
    for key, source in entry["sources"].items():
        Row.selected(entry, {"source": key}, {})
        fields(source, "source_sha256 pointer imported_at",
               "current_node" if chat else "parent_id_withheld")
        utc(source["imported_at"])
        if "current_node" in source and source["current_node"] is not None:
            label(source["current_node"])
        if "parent_id_withheld" in source:
            require(source["parent_id_withheld"] is True)
        pointer = source["pointer"]
        if chat:
            node = record["node_id"].replace("~", "~0").replace("/", "~1")
            require(re.fullmatch(r"/[0-9]+/mapping/" + re.escape(node) + "/message", pointer))
        else:
            require(re.fullmatch(r"/[0-9]+/chat_messages/[0-9]+", pointer))


def read_input(path, limit):
    with target(path, ".json") as pair:
        return read_file(*pair, limit)[0]


def external(path, kind):
    raw = read_input(path, STORE_LIMIT if kind == "store" else SOURCE_LIMIT)
    if kind == "store":
        fields(decode(raw), "store sha256")
        state = load(raw)
        fields(state, "format scope retired versions")
        for key, when in state["retired"].items():
            require(HASH.fullmatch(key))
            utc(when)
    else:
        state = dict(versions={}, retired={})
        ingest(state, kind, raw, 0)
    for entry in state["versions"].values():
        validate_entry(entry)
    return digest(raw), state["versions"]


def extract(action, cache):
    if "record" in action:
        fields(action, "op id record start quote", "copy_of overlap")
        record = action["record"]
        fields(record, "product thread_id message_id role parts created_at")
        require(record["product"] in ("direct", "chatgpt", "claude")
                and record["role"] in ("user", "human", "assistant")
                and isinstance(record["parts"], list)
                and all(isinstance(p, str) for p in record["parts"]))
        if record["created_at"] is not None:
            utc(record["created_at"])
        version = digest(encode(record))
        return record, version, dict(source_sha256=version, pointer="/record")
    fields(action, "op id file kind version location start quote", "copy_of overlap")
    key = (action["file"], action["kind"])
    if key not in cache:
        cache[key] = external(*key)
    _, entries = cache[key]
    entry = entries[action["version"]]
    source = entry["sources"][action["location"]]
    location = {k: source[k] for k in ("source_sha256", "pointer")}
    if action["kind"] == "store":
        location["imported_at"] = source["imported_at"]
    return entry["record"], action["version"], location


def source_key(row):
    return (row["record_sha256"], tuple(sorted(row["location"].items())),
            row["start"], row["end"])


def grant_key(rule):
    return (rule["decision"], rule["profile"], rule["purpose"], rule["start"],
            rule["until"], tuple(rule["features"]))


class EditIndex:
    """Transient membership and scope lookups. Rebuild after destructive changes."""

    def __init__(self, state):
        self.spans = {source_key(row): key for key, row in state["sources"].items()}
        self.grants = {grant_key(rule) for rule in state["grants"]}
        self.retired = set(state["retired"])
        self.blocked = {int(n): set(hashes) for n, hashes in state["blocked"].items()}
        self.fragments = set(state["fragments"])
        self.groups = {}
        for key, row in state["decisions"].items():
            self.groups.setdefault((row["project"], row["item"]), []).append(key)
        self.cuts = {}
        for group, when, seq, *flags in state["cuts"]:
            # Earlier proposals did not request explicit conflict termination.
            self.cuts.setdefault(group, []).append([when, seq, bool(flags and flags[0])])


def save(state, info, a, cache, index):
    ref = label(a["id"])
    record, version, location = extract(a, cache)
    text = "".join(record["parts"])
    start, quote = a["start"], a["quote"]
    require(type(start) is int and start >= 0 and isinstance(quote, str)
            and quote.strip() and len(quote) <= 240 and len(text) <= 65536
            and text[start:start+len(quote)] == quote)
    mid = tag(info, "message", identity(record))
    require(mid not in index.retired and tag(info, "source", ref) not in index.retired)
    similar = check_retired(index, info, text)
    if quote != text:
        similar = check_retired(index, info, quote) or similar
    if similar and "overlap" not in a:
        raise Overlap("Verify new provenance before marking overlap as independent.", [ref])
    if "overlap" in a:
        require(similar and a["overlap"] == "independent" and "copy_of" not in a)
    family = mid
    if "copy_of" in a:
        family = state["sources"][a["copy_of"]]["family"]
    selected = dict(product=record["product"], thread_id=label(record["thread_id"]),
                    message_id=label(record["message_id"]), role=record["role"],
                    created_at=record["created_at"], location=location, record_sha256=version,
                    version=tag(info, "edition", [ref, version, location, start, quote])[:32],
                    start=start, end=start+len(quote), quote=quote, identity=mid, family=family,
                    whole=tag(info, "text", normalize(text)), length=len(normalize(text)),
                    seq=state["generation"])
    span = source_key(selected)
    if span in index.spans:
        key = index.spans[span]
        other = state["sources"][key]
        require(key == ref and dict(selected, seq=other["seq"]) == other)
        return
    index.spans[span] = ref
    require(ref not in state["sources"])
    state["sources"][ref] = selected


def interval(action):
    start = utc(action["start"])
    end = action.get("until")
    if end is not None:
        end = utc(end)
        require(start < end)
    return start, end


def decide(state, info, a, index):
    fields(a, "op id project item action start sources", "value targets until")
    key, project, item = label(a["id"]), a["project"], label(a["item"])
    decisions = state["decisions"]
    require(IDENTIFIER.fullmatch(project) and key not in decisions
            and tag(info, "decision", key) not in index.retired)
    refs = names(a["sources"])
    require(len(refs) <= 5 and all(state["sources"][ref]["role"] in ("human", "user")
                                  for ref in refs))
    action = a["action"]
    start, until = interval(a)
    value = a.get("value")
    if action in ("approve", "replace") or action == "resolve" and value is not None:
        label(value)
        reason = None
    else:
        require(action in ("withdraw", "resolve", "held", "stopped", "deleted")
                and value is None and until is None)
        reason = "withdrawn" if action in ("withdraw", "resolve") else action
    seq = state["generation"]
    group = tag(info, "item", [project, item])
    targets = a.get("targets")
    peers = index.groups.setdefault((project, item), [])
    cuts = index.cuts.setdefault(group, [])
    replace_all = action == "replace" and targets == "prior"
    if action == "approve":
        require("targets" not in a)
        targets = []
    elif targets == "prior":
        require(action in ("replace", "withdraw", "held", "stopped", "deleted"))
        state["cuts"].append([group, start, seq, replace_all])
        cuts.append([start, seq, replace_all])
        targets = [k for k in peers if decisions[k]["start"] < start]
    else:
        require(action in ("replace", "withdraw", "resolve"))
        # An explicit empty list is valid only for an outstanding item
        # hold with no remaining candidates. The exact set is checked below.
        if action != "resolve" or targets != []:
            targets = names(targets)
    if action == "resolve":
        subset = dict(state, decisions={k: decisions[k] for k in peers})
        _, status, candidates, _ = timeline(subset, project, item, start, seq,
                                             resolving=True, group=group)
        require(status == "conflict" and set(targets) == candidates)
        for target_id in targets:
            require(set(refs).isdisjoint(decisions[target_id]["sources"]))
    for target_id in targets:
        row = decisions[target_id]
        require((row["project"], row["item"]) == (project, item) and row["start"] <= start)
        end = [start, seq, action == "resolve" or replace_all]
        decisions[target_id] = dict(row, ends=[*row["ends"], end])
    if (replace_all or action == "resolve") and group in state["disputes"]:
        # Attach releases to the specific barriers reviewed now. A later
        # arrival must not inherit an unrelated, earlier targeted resolution.
        updated = []
        for marker in state["disputes"][group]:
            when, first, limit, releases = marker
            if held_at(marker, start, seq) and (not replace_all or when < start):
                marker = [when, first, limit, [*releases, [start, seq]]]
            updated.append(marker)
        state["disputes"][group] = updated
    # A complete replacement ends earlier disputes too, including late arrivals.
    ends = [cut.copy() for cut in cuts if start < cut[0]]
    peers.append(key)
    decisions[key] = dict(project=project, item=item, group=group, action=action, value=value,
                          reason=reason, start=start, until=until, sources=refs, seq=seq, ends=ends)


def grant(state, a, index):
    fields(a, "op decision profile purpose features start", "until")
    require(a["decision"] in state["decisions"] and IDENTIFIER.fullmatch(a["profile"])
            and IDENTIFIER.fullmatch(a["purpose"]))
    features = names(a["features"])
    require(set(features) <= {"current", "history", "diff"}
            and ("diff" not in features or "history" in features))
    start, until = interval(a)
    rule = dict(decision=a["decision"], profile=a["profile"], purpose=a["purpose"],
                start=start, until=until, features=sorted(features))
    key = grant_key(rule)
    if key not in index.grants:
        state["grants"].append(rule)
        index.grants.add(key)


def related(state, ref, independent=(), copies=()):
    """Follow hard links. Similar language alone never expands a destructive operation."""
    sources = state["sources"]
    found = {ref, *copies}
    while True:
        ids = {sources[k][field] for k in found for field in ("identity", "family")}
        expanded = {k for k, s in sources.items() if {s["identity"], s["family"]} & ids}
        if expanded == found:
            break
        found = expanded
    bodies = {sources[k]["whole"] for k in found}
    excerpts = {fragment for k in found for fragment in fragments(normalize(sources[k]["quote"]))}
    possible = {k for k, s in sources.items() if k not in found and
                (s["whole"] in bodies or any(part in normalize(s["quote"]) for part in excerpts))}
    require(set(independent) <= possible)
    unresolved = possible - set(independent)
    if unresolved:
        raise Overlap("Classify these source IDs in copies or independent.", sorted(unresolved))
    return found


def preserve_disputes(state, info, affected):
    """Transfer every erased conflict participant to an anonymous item hold."""
    rows = state["decisions"]
    groups = {}
    for key in affected:
        row = rows[key]
        scope = (row["project"], row["item"])
        groups.setdefault(scope, tag(info, "item", scope))

    # Backfill the keyed group on surviving rows from older snapshots.
    peers = {}
    for key, row in rows.items():
        scope = (row["project"], row["item"])
        if scope in groups:
            group = groups[scope]
            if "group" not in row:
                rows[key] = dict(row, group=group)
            peers.setdefault(group, []).append(key)

    # Keep candidate IDs only for surviving decisions. For a simultaneous
    # erase, generate the same pair of markers as two sequential erasures.
    holds = {tuple(h) for h in state["holds"]}
    for key in affected:
        row = rows[key]
        if row["value"] is None:
            continue
        for other in peers[row["group"]]:
            rival = rows[other]
            if rival["value"] in (None, row["value"]):
                continue
            when = max(row["start"], rival["start"])
            first = max(row["seq"], rival["seq"])
            # A backdated end may eliminate the original overlap only
            # from the record cutoff at which that end became known.
            limit = min((n for v in (row, rival) for t, n, _ in v["ends"] if t <= when),
                        default=None)
            if all(opened(v, when) for v in (row, rival)) and (limit is None or first < limit):
                holds.add((key, when, first, limit))
                holds.add((other, when, first, limit))

    surviving = []
    additions = {}
    for marker in sorted(holds, key=encode):
        key, when, first, *bounds = marker
        if key not in affected:
            surviving.append(list(marker))
            continue
        row = rows[key]
        limit = bounds[0] if bounds else None
        releases = tuple(sorted({(start, n) for start, n, settles in row["ends"] if settles}))
        additions.setdefault(row["group"], set()).add((when, first, limit, releases))
    state["holds"] = surviving
    for group, extra in additions.items():
        previous = state["disputes"].get(group, [])
        extra.update((t, n, limit, tuple(map(tuple, releases)))
                     for t, n, limit, releases in previous)
        state["disputes"][group] = [
            [t, n, limit, list(map(list, releases))]
            for t, n, limit, releases in sorted(extra, key=encode)
        ]


def revoke(state, info, a):
    erase = a["op"] == "erase"
    fields(a, "op source", "independent copies" if erase else "profile purpose independent copies")
    keep = names(a["independent"]) if "independent" in a else []
    copies = names(a["copies"]) if "copies" in a else []
    refs = related(state, a["source"], keep, copies)
    rows = state["decisions"]
    affected = {k for k, r in rows.items() if refs.intersection(r["sources"])}
    for field in ("profile", "purpose"):
        if field in a:
            require(IDENTIFIER.fullmatch(a[field]))
    state["grants"] = [g for g in state["grants"] if g["decision"] not in affected
                       or any(g[f] != a[f] for f in ("profile", "purpose") if f in a)]
    if not erase:
        if copies:
            family = state["sources"][a["source"]]["family"]
            for ref in refs:
                state["sources"][ref] = dict(state["sources"][ref], family=family)
        return
    preserve_disputes(state, info, affected)
    for key in sorted(affected):
        del rows[key]
        state["retired"].append(tag(info, "decision", key))
    for key in sorted(refs):
        source = state["sources"].pop(key)
        state["retired"].extend([source["identity"], tag(info, "source", key)])
        excerpt = normalize(source["quote"])
        state["blocked"].setdefault(str(source["length"]), []).append(source["whole"])
        state["blocked"].setdefault(str(len(excerpt)), []).append(tag(info, "text", excerpt))
        for fragment in sorted(fragments(excerpt)):
            state["fragments"].append(tag(info, "fragment", fragment))


def compile_edit(old, info, path, now):
    raw = read_input(path, SOURCE_LIMIT)
    actions = decode(raw)
    require(isinstance(actions, list) and actions)
    # Copy containers once. Existing records and end lists are immutable:
    # decision and lineage edits replace only the rows they touch.
    new = {k: v.copy() if isinstance(v, (dict, list)) else v for k, v in old.items()}
    new["blocked"] = {k: v.copy() for k, v in old["blocked"].items()}
    new.setdefault("disputes", {})
    new["generation"] += 1
    cache = {}
    index = None
    for a in actions:
        op = a["op"]
        if op in ("save", "decide", "grant") and index is None:
            index = EditIndex(new)
        if op == "save":
            save(new, info, a, cache, index)
        elif op == "decide":
            decide(new, info, a, index)
        elif op == "grant":
            grant(new, a, index)
        elif op in ("stop", "erase"):
            revoke(new, info, a)
            index = None
        else:
            raise ValueError
    # A proposal cannot remove its own evidence before the owner sees it.
    for action in actions:
        if action["op"] == "save":
            require(action["id"] in new["sources"])
        elif action["op"] == "decide":
            require(action["id"] in new["decisions"])
    inputs = [[*key, sha] for key, (sha, entries) in cache.items()]
    plan = dict(input_sha256=digest(raw), inputs=inputs, actions=actions, before=old, after=new,
                permissions_before=permissions(old, now), permissions_after=permissions(new, now))
    return plan


def permissions(state, now):
    # Details and exact citations are already bound by the full snapshots.
    return [opened(rule, now) for rule in state["grants"]]
