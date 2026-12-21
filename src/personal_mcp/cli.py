"""Command line for a single local project."""

import argparse
import asyncio
import logging
import re
import sys

from .records import IDENTIFIER, allowlist

# C0/C1 controls, surrogates, line separators and Unicode bidi controls.
INVALID_TITLE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]"
)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse diagnostics can contain raw command-line values.
        raise ValueError


def _title(raw: str) -> str:
    if INVALID_TITLE.search(raw):
        raise ValueError
    title = raw.strip()
    if not 1 <= len(title) <= 64 or not any(c.isprintable() and not c.isspace() for c in title):
        raise ValueError
    return title


def main() -> int:
    # This CLI owns the process. SDK diagnostics can include request data.
    logging.disable(logging.CRITICAL)
    parser = Parser(
        prog="personal-mcp",
        allow_abbrev=False,
        description="Serve selected local records over MCP stdio.",
    )
    parser.add_argument("--project", action="append", required=True, help="Project identifier")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--memory", action="append", help="Registered private memory")
    parser.add_argument("--profile", action="append", help="Fixed recipient for --memory")
    parser.add_argument("--purpose", action="append", help="Fixed purpose for --memory")
    mode.add_argument("--store", action="append", help="Private conversation store (.json)")
    parser.add_argument("--allow", action="append", help="Search selection (.json) for --store")
    parser.add_argument("--reviewed", action="append", help="SHA-256 of that reviewed selection")
    mode.add_argument(
        "--file", action="append", metavar="ID=PATH",
        help="One local .md or .txt record (repeatable)",
    )
    parser.add_argument("--name", action="append", help="Display title (default: Personal MCP)")
    try:
        if sys.platform not in ("darwin", "linux"):
            raise ValueError
        args = parser.parse_args()
        (project,) = args.project
        (name,) = args.name or ["Personal MCP"]
        if not IDENTIFIER.fullmatch(project):
            raise ValueError
        title = _title(name)
        search = None
        records = {}
        memory = None
        if not args.memory and (args.profile or args.purpose):
            raise ValueError
        if args.memory:
            from .memory_store import current, locked

            name, = args.memory
            profile, = args.profile or []
            purpose, = args.purpose or []
            if args.allow or args.reviewed or not all(
                    IDENTIFIER.fullmatch(k) for k in (name, profile, purpose)):
                raise ValueError
            with locked(name) as handles:
                current(*handles)
                memory = (name, handles[2]["uid"], project, profile, purpose)
        elif args.store:
            from .search import Search

            store, = args.store
            allow, = args.allow or []
            reviewed, = args.reviewed or []
            search = Search(project, store, allow, reviewed)
        else:
            if args.allow or args.reviewed:
                raise ValueError
            records = allowlist(args.file)
    except (ValueError, OSError, TypeError, LookupError, OverflowError, RecursionError,
            MemoryError, argparse.ArgumentError):
        print("Invalid configuration or unavailable record. See --help.", file=sys.stderr)
        return 2

    try:
        from .server import serve

        asyncio.run(serve(project, title, records, search, memory))
    except KeyboardInterrupt:
        return 130
    except Exception:
        print("Server unavailable.", file=sys.stderr)
        return 1
    return 0
