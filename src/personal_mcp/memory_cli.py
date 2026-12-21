"""Trusted owner terminal. No unattended mutation or approval from file contents."""

import json
import os
import re
import secrets
import sys

from . import memory_store as store
from .cli import Parser
from .memory_edit import Overlap, compile_edit, external, grant_key
from .memory_view import timeline
from .search import require


def display(value, *, indent=2):
    # Show readable text plus an unambiguous escaped representation of non-ASCII strings.
    def render(obj):
        if isinstance(obj, dict):
            return {k: render(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [render(v) for v in obj]
        if isinstance(obj, str) and not obj.isascii():
            return {"text": "".join(c if c.isprintable() else ascii(c)[1:-1] for c in obj),
                    "escaped": ascii(obj)}
        return obj

    print(json.dumps(render(value), ensure_ascii=False, indent=indent).replace("\x7f", "\\u007f"),
          flush=True)


def confirm(words):
    require(input(f"Type {words} to consent, or press Enter to cancel.\n") == words)


def preview(old, info, path, op):
    now = store.clock()
    plan = compile_edit(old, info, path, now)
    plan.update(operation=op, name=info["name"], directory=info["path"])
    # Keep both sides of an item in the terminal review even if erasure
    # removes its last row. Names here are temporary, never added to holds.
    affected = {(r["project"], r["item"]) for side in ("before", "after")
                for r in plan[side]["decisions"].values()}
    for side in ("before", "after"):
        state = plan[side]
        groups = {}
        for key, row in state["decisions"].items():
            groups.setdefault((row["project"], row["item"]), {})[key] = row
        holds = {}
        for marker in state["holds"]:
            row = state["decisions"][marker[0]]
            holds.setdefault((row["project"], row["item"]), []).append(marker)
        states = []
        for project, item in sorted(affected):
            rows = groups.get((project, item), {})
            group = None if rows else store.tag(info, "item", [project, item])
            subset = dict(state, decisions=rows, holds=holds.get((project, item), []))
            _, reason, keys, hidden = timeline(subset, project, item, now, state["generation"],
                                               group=group)
            states.append(dict(project=project, item=item, reason=reason,
                               candidates=sorted(keys), suppressed=hidden))
        plan[side + "_now"] = states
    return plan, store.tag(info, "review", plan)


def apply(name, path, op, expected):
    with store.locked(name, write=True) as (w, d, info):
        old = store.current(w, d, info)
        if op in info["log"]:
            require(info["log"][op][0] == expected)
            return store.receipt(info, op)
        plan, check = preview(old, info, path, op)
        require(check == expected)
        return store.commit(w, d, info, plan["after"], op, check)


def review_lines(plan):
    """Show the affected items, with shared context only once. Sign the full plan."""
    before, after = plan["before"], plan["after"]
    left, right = before["decisions"], after["decisions"]
    changed = {k for k in left.keys() | right.keys() if left.get(k) != right.get(k)}
    keep = set()
    yield dict(memory=plan["name"], path=plan["directory"], base=before["generation"],
               next_generation=after["generation"], inputs=plan["inputs"],
               proposal_sha256=plan["input_sha256"])
    for action in plan["actions"]:
        if action["op"] == "grant":
            changed.add(action["decision"])
        if action["op"] in ("stop", "erase"):
            keep.update([action["source"], *action.get("independent", []),
                         *action.get("copies", [])])
        if action["op"] == "save":
            keep.add(action["id"])
        yield dict(proposed={k: v for k, v in action.items() if k != "record"})
        if action.get("action") == "resolve" and action["targets"] == []:
            yield dict(resolve_empty=action["id"], project=action["project"],
                       item=action["item"], effective=action["start"],
                       scope="Explicitly settle a prior dispute with no surviving candidates.")
        if action.get("action") == "replace" and action.get("targets") == "prior":
            yield dict(replace_all_prior=action["id"], project=action["project"],
                       item=action["item"], effective=action["start"],
                       scope="End ALL strictly earlier decisions and conflicts, including "
                             "late arrivals. Preserve simultaneous and later decisions.")
    for old, new in ((before, after), (after, before)):
        other_grants = {grant_key(rule) for rule in new["grants"]}
        for rule in old["grants"]:
            if grant_key(rule) not in other_grants:
                changed.add(rule["decision"])
        keep.update(k for k, s in old["sources"].items() if new["sources"].get(k) != s)
    combined = {**left, **right}
    changed.update(k for k, r in combined.items() if keep.intersection(r["sources"]))
    items = {(combined[k]["project"], combined[k]["item"]) for k in changed if k in combined}
    relevant = {k for k, r in combined.items() if (r["project"], r["item"]) in items}
    for k in relevant:
        keep.update(combined[k]["sources"])
    for section, keys in (("sources", keep), ("decisions", relevant)):
        for key in sorted(keys):
            old, new = before[section].get(key), after[section].get(key)
            if old == new:
                yield {section: key, "retained": new}
            else:
                yield {section: key, "before": old, "after": new}
    for side in ("before", "after"):
        for row in plan[side + "_now"]:
            if (row["project"], row["item"]) in items:
                yield {side + "_now": row}
        for rule, active in zip(plan[side]["grants"], plan["permissions_" + side], strict=True):
            if rule["decision"] in relevant:
                yield {side + "_grant": rule, "in_window": active}
        yield {side + "_private_markers": {
            k: len(plan[side][k]) for k in ("retired", "fragments", "cuts", "holds")}}
    old_holds, new_holds = before.get("disputes", {}), after.get("disputes", {})
    for group in sorted(old_holds.keys() | new_holds.keys()):
        if old_holds.get(group) != new_holds.get(group):
            yield dict(item_hold=group, before=old_holds.get(group, []),
                       after=new_holds.get(group, []),
                       fields=["effective", "first commit", "exclusive commit limit",
                               "explicit releases (effective time, commit)"])
    for field in ("cuts", "holds"):
        for old, new, change in ((before, after, "added"), (after, before, "removed")):
            previous = {tuple(marker) for marker in old[field]}
            for marker in new[field]:
                if tuple(marker) not in previous:
                    yield {change: field, "marker": marker}


def edit(name, path):
    op = secrets.token_hex(16)
    with store.locked(name) as (w, d, info):
        plan, check = preview(store.current(w, d, info), info, path, op)
    print("PRIVATE REVIEW. Changes and related entries only. Unlisted entries are unchanged.\n"
          "Check all changes, including lost access, remaining copies and grants.\n"
          "Grants expose the project, item, value or reason, dates and listed citations.\n"
          "Erasure is irreversible. Keyed fingerprints, cutoffs, holds and receipts remain.")
    for line in review_lines(plan):
        display(line, indent=None)
    print(f"Operation {op}\nReview {check}", flush=True)
    actions = {a["op"] for a in plan["actions"]}
    if any("independent" in a or "overlap" in a or "copies" in a for a in plan["actions"]):
        print("Verify each copy and independent source against its original provenance.")
        confirm("CLASSIFY")
    if "save" in actions:
        confirm("SAVE")
    if "decide" in actions:
        print("Verify each poster independently and confirm each cited span expresses your own "
              "decision or notice. Reject quotes, forwarded content, guesses and proposals.")
        if any(a.get("action") == "replace" and a.get("targets") == "prior"
               for a in plan["actions"]):
            print("MY DECISIONS explicitly confirms every listed full replacement, including "
                  "termination of all earlier conflicts and late earlier decisions.")
        confirm("MY DECISIONS")
    if "grant" in actions:
        confirm("SHARE")
    if "stop" in actions:
        confirm("STOP")
    if "erase" in actions:
        print("Check copied text, independent exceptions and derived material across all sources.")
        confirm("ERASE")
    confirm("COMMIT " + check[:12])
    return apply(name, path, op, check)


def run():
    parser = Parser(prog="personal-memory", description="Manage one private memory on this host.")
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("init", "edit", "inspect", "status", "recover", "catalog"):
        p = commands.add_parser(action, allow_abbrev=False)
        if action == "catalog":
            p.add_argument("kind", choices=("store", "chatgpt", "claude"))
            p.add_argument("file")
            continue
        p.add_argument("name")
        if action == "init":
            p.add_argument("directory")
        elif action == "edit":
            p.add_argument("plan")
        elif action == "status":
            p.add_argument("operation")
        elif action == "recover":
            p.add_argument("--snapshot")
    args = parser.parse_args()
    require(sys.platform in ("darwin", "linux"))
    if args.action == "status":
        require(re.fullmatch("[a-f0-9]{32}", args.operation))
        try:
            return store.status(args.name, args.operation)
        except Exception:
            return dict(op=args.operation, status="unknown")
    require(sys.stdin.isatty() and sys.stdout.isatty() and os.ttyname(0) == os.ttyname(1))
    if args.action == "catalog":
        sha, entries = external(args.file, args.kind)
        display(dict(sha256=sha, versions=entries))
    elif args.action == "inspect":
        with store.locked(args.name) as (w, d, info):
            display(dict(snapshot=store.current(w, d, info), log=info["log"]))
    elif args.action == "init":
        display(dict(name=args.name, data=args.directory, witness=store.home()))
        print("Keep the witness outside the data restore set. Use a trusted, fixed HOME.")
        confirm("REGISTER")
        store.initialize(args.name, args.directory)
    elif args.action == "recover":
        first = store.registration(args.name)
        if first is not None:
            require(args.snapshot is None)
            display(first)
            if first["phase"] == "unpublished":
                print("Discard the unfinished staging file. Registration will still require init.")
            else:
                print("Finish only this initial registration with its original empty snapshot.")
            confirm("RECOVER")
            return store.registration(args.name, first["check"])
        with store.locked(args.name) as (_, _, info):
            reviewed = store.tag(info, "recover", info)
            display(dict(directory=info["path"], snapshot=args.snapshot,
                         expected=info["pending"] or info["sha"]))
        print("Finish pending writes or replace data with matching bytes. Discard staging files.")
        confirm("RECOVER")
        return store.recover(args.name, args.snapshot, reviewed)
    else:
        return edit(args.name, args.plan)
    return dict(status="ready")


def main():
    try:
        result = run()
        print(json.dumps(result))
        if result["status"] == "unknown":
            return 2
    except Overlap as conflict:
        print("No change.", conflict.args[0])
        display(conflict.args[1])
        return 2
    except (Exception, KeyboardInterrupt):
        print("Unavailable or cancelled. If interrupted, check status by operation ID. "
              "Treat unknown results as unresolved. Do not resubmit.", file=sys.stderr)
        return 2
    return 0
