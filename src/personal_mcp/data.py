"""Local conversation exchange. This command is never exposed as an MCP tool."""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from .cli import Parser
from .formats import messages
from .records import IDENTIFIER, MAX_BYTES
from .storage import SOURCE_LIMIT, STORE_LIMIT, publish, read_file, target

FORMAT = "personal-mcp/1"


class TooLarge(ValueError):
    pass


def encode(obj, *, sort_keys=True):
    return (json.dumps(obj, ensure_ascii=False, sort_keys=sort_keys, allow_nan=False,
                       separators=(",", ":")) + "\n").encode("utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def exact_float(token):
    value = float(token)
    try:
        if Decimal(token) != Decimal(str(value)):
            raise ValueError
    except InvalidOperation:
        raise ValueError from None
    return value


def decode(data):
    obj = json.loads(data.decode("utf-8"), object_pairs_hook=unique, parse_float=exact_float)
    encode(obj)  # Reject non-finite numbers and isolated Unicode surrogates.
    return obj


def identity(record):
    return digest(encode([record[key] for key in ("product", "thread_id", "message_id")]))


def load(data):
    envelope = decode(data)
    state = envelope["store"]
    if (envelope["sha256"] != digest(encode(state)) or state["format"] != FORMAT
            or not IDENTIFIER.fullmatch(state["scope"])):
        raise ValueError
    if not isinstance(state["versions"], dict) or not isinstance(state["retired"], dict):
        raise ValueError
    for version, entry in state["versions"].items():
        record, sources = entry["record"], entry["sources"]
        if (not isinstance(record, dict) or not isinstance(sources, dict) or not sources
                or digest(encode(record)) != version or identity(record) in state["retired"]):
            raise ValueError
        for key, source in sources.items():
            if not isinstance(source, dict):
                raise ValueError
            sha, pointer = source["source_sha256"], source["pointer"]
            if (not all(isinstance(s, str) for s in (sha, pointer, source["imported_at"]))
                    or not pointer.startswith("/") or digest(encode([sha, pointer])) != key):
                raise ValueError
    return state


def ingest(state, product, data, size):
    source = digest(data)
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    items = []
    versions = state["versions"]
    # Track compact JSON growth before building the final envelope. The
    # exact byte limit is also enforced at publication.
    for pointer, record, reason in messages(product, decode(data)):
        if len(items) >= 100_000:
            raise ValueError
        item = {"pointer": pointer, "reason": reason}
        items.append(item)
        if record is None:
            item["status"] = "structural" if reason == "structural" else "held"
            continue
        if identity(record) in state["retired"]:
            item.update(status="rejected", reason="retired")
            continue

        # The active branch belongs to a source snapshot, not to the message.
        observation = dict(source_sha256=source, pointer=pointer, imported_at=now)
        if "current_node" in record:
            observation["current_node"] = record.pop("current_node")
        if record.pop("ambiguous_parent", False):
            observation["parent_id_withheld"] = True
        raw = encode(record)
        version = digest(raw)
        item["version"] = version
        if version in versions:
            item.update(status="duplicate", reason="known_version")
        else:
            size += len(raw) + 92
            versions[version] = {"record": record, "sources": {}}
            item.update(status="accepted", reason="new_version")
        key = digest(encode([source, pointer]))
        locations = versions[version]["sources"]
        if key not in locations:
            size += len(encode(observation)) + 67
            if size > STORE_LIMIT:
                raise ValueError
            locations[key] = observation
        elif observation.get("parent_id_withheld"):
            locations[key]["parent_id_withheld"] = True
    return {"source_sha256": source, "items": items}


def snapshot(record, source):
    # The same thread can occur more than once in one array.
    index = source["pointer"].split("/", 2)[1]
    return record["product"], record["thread_id"], source["source_sha256"], index


def selected(state, versions):
    if len(versions) != len(set(versions)):
        raise ValueError
    entries = [state["versions"][version] for version in versions]
    visible = set()
    for entry in entries:
        record = entry["record"]
        node = record.get("node_id", record["message_id"])
        for observation in entry["sources"].values():
            visible.add((*snapshot(record, observation), node))

    # Older stores lack the ambiguity marker. A different revision in the
    # same source array can make a selected parent UUID ambiguous as well.
    if any(e["record"]["product"] == "claude" for e in entries):
        seen = set()
        for entry in state["versions"].values():
            record = entry["record"]
            if record["product"] == "claude":
                for observation in entry["sources"].values():
                    ref = (*snapshot(record, observation), record["message_id"])
                    if ref in seen:
                        visible.discard(ref)
                    elif ref in visible:
                        seen.add(ref)

    records = []
    for version, entry in zip(versions, entries):
        record = entry["record"].copy()
        sources = sorted((s.copy() for s in entry["sources"].values()), key=lambda s: (
            s["imported_at"], s["source_sha256"], s["pointer"]))
        # Each source can have a different set of selected neighboring nodes.
        for source in sources:
            prefix = snapshot(record, source)
            source["parent_id"] = record["parent_id"]
            for key in ("parent_id", "current_node"):
                if source.get(key) is not None and (
                    source.get(key + "_withheld") or (*prefix, source[key]) not in visible
                ):
                    source[key] = None
                    source[key + "_withheld"] = True
        record.update(sources[0])
        if any(s.get("parent_id_withheld") for s in sources):
            record.update(parent_id=None, parent_id_withheld=True)
        records.append(dict(record, version=version, sources=sources))
    return records


def transcript(scope, records):
    """Project only the already filtered selection, with role next to the original text."""
    fields = ("product", "thread_id", "message_id", "role", "parts",
              "created_at", "updated_at", "version")
    source_fields = ("source_sha256", "pointer", "parent_id", "parent_id_withheld",
                     "current_node", "current_node_withheld")
    turns = []
    for record in records:
        turn = {key: record[key] for key in fields}
        if record["attachments"]:
            turn["attachments"] = record["attachments"]
        if "node_id" in record:
            turn["node_id"] = record["node_id"]
        turn["sources"] = [
            {key: source[key] for key in source_fields if key in source}
            for source in record["sources"]
        ]
        turns.append(turn)
    return encode({
        "format": "personal-mcp/transcript/1",
        "scope": scope,
        "role_note": "Role is the product's message label (user, human or assistant). "
                     "It cannot verify names in the text, the poster's identity or authorship.",
        "records": turns,
    }, sort_keys=False)


def run(args):
    action = args.action
    with target(args.store, ".json", lock=True) as (directory, leaf):
        previous = None
        original = None
        if action == "init":
            state = dict(format=FORMAT, scope=args.scope, versions={}, retired={})
            result = {"scope": args.scope}
        else:
            original, previous = read_file(directory, leaf, STORE_LIMIT)
            state = load(original)
            if action == "import":
                with target(args.input, ".json") as path:
                    data, info = read_file(*path, SOURCE_LIMIT)
                    if info[:2] == previous[:2]:
                        raise ValueError
                result = ingest(state, args.product, data, len(original))
            elif action == "list":
                fields = ("product", "thread_id", "message_id", "role", "created_at", "updated_at")
                items = [dict(version=v, **{k: e["record"][k] for k in fields})
                         for v, e in state["versions"].items()]
                return {"scope": state["scope"], "items": items}
            elif action == "retire":
                version, = args.select
                key = identity(state["versions"][version]["record"])
                state["retired"][key] = datetime.now(timezone.utc).isoformat(timespec="microseconds")
                old = state["versions"]
                state["versions"] = {v: e for v, e in old.items() if identity(e["record"]) != key}
                result = {"retired": len(old) - len(state["versions"])}
            else:
                share = action == "share"
                if share and args.scope != state["scope"]:
                    raise ValueError
                records = selected(state, args.select)
                if getattr(args, "transcript", False):
                    payload = transcript(state["scope"], records)
                else:
                    payload = encode(dict(format=FORMAT, scope=state["scope"], records=records))
                if share and len(payload) > MAX_BYTES:
                    raise TooLarge
                if share and args.reviewed is not None and args.reviewed != [digest(payload)]:
                    raise ValueError
                with target(args.output, ".txt" if share else ".json") as path:
                    publish(*path, payload)
                return {"records": len(records), "bytes": len(payload), "sha256": digest(payload)}
        data = encode({"store": state, "sha256": digest(encode(state))})
        if data != original:
            publish(directory, leaf, data, previous)
        return result


def arguments():
    parser = Parser(prog="personal-data", description="Manage a private local conversation file.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, help_text in (
        ("init", "Create a new empty store"),
        ("import", "Read a single conversation JSON file and report every disposition"),
        ("list", "Show local version IDs and metadata"),
        ("export", "Save selected versions in a new portable JSON file"),
        ("share", "Prepare selected versions in a new .txt file for --file"),
        ("retire", "Remove and block every version of one message in this store"),
    ):
        command = actions.add_parser(action, help=help_text, allow_abbrev=False)
        command.add_argument("store", metavar="STORE.json")
        if action == "import":
            command.add_argument("product", choices=("chatgpt", "claude"))
            command.add_argument("input", metavar="INPUT.json")
        if action in ("export", "share"):
            command.add_argument("output", metavar="NEW.txt" if action == "share" else "NEW.json")
            command.add_argument("--transcript", action="count", default=0,
                                 help="Write compact conversation JSON with source references")
        if action == "share":
            command.add_argument("--reviewed", action="append", metavar="SHA256",
                                 help="Require the exact bytes of a reviewed export")
        if action in ("share", "init"):
            command.add_argument("--scope", required=True, action="append")
        if action in ("export", "share", "retire"):
            command.add_argument("--select", required=True, action="append", metavar="VERSION")
    args = parser.parse_args()
    if getattr(args, "transcript", 0) > 1:
        raise ValueError
    if hasattr(args, "scope"):
        args.scope, = args.scope
        if not IDENTIFIER.fullmatch(args.scope):
            raise ValueError
    return args


def main() -> int:
    try:
        if sys.platform not in ("darwin", "linux"):
            raise ValueError
        result = run(arguments())
        # Escape untrusted identifiers in terminal output.
        print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    except TooLarge:
        print("Selection exceeds 64 KiB. Use export for the full text.", file=sys.stderr)
        return 2
    except (OSError, ValueError, LookupError, TypeError, OverflowError, RecursionError,
            argparse.ArgumentError, MemoryError):
        print("Cannot complete request. Check inputs, scope, versions and paths. "
              "Inspect local state before retrying.", file=sys.stderr)
        return 2
    return 0
