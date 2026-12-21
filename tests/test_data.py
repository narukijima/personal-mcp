"""Exercise the installed data CLI and read its output over MCP stdio."""

import hashlib
import json
import os
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from personal_mcp import data

if __package__:
    from . import test_cli
else:
    import test_cli

CLI = test_cli.CLI.with_name("personal-data")
WHEN = "2026-03-14T08:20:00-04:00"
PARTS = ["  Brass bell.\r\n", "Ring twice \u266b\n"]
PRIVATE = "Spare mallet"
HELD = "Bench notes"


def thread(text, key="mill"):
    return {"uuid": key, "chat_messages": [
        {"uuid": "bell", "sender": "human", "created_at": WHEN, "text": text},
    ]}


def branch():
    return {"conversation_id": "mill", "mapping": {
        "base": {"parent": None, "children": ["tip"], "message": None},
        "tip": {"parent": "base", "children": [], "message": {
            "id": "bell", "author": {"role": "assistant"},
            "content": {"content_type": "text", "parts": PARTS},
        }},
    }}


class DataTests(unittest.TestCase):
    # Reuse the isolated directory, environment and real server from the wire tests.
    server = test_cli.CliTests.server

    def setUp(self):
        test_cli.CliTests.setUp(self)
        self.store = self.root / "vault.json"
        self.source = self.root / "inbox.json"
        self.data("init", self.store, "--scope", "mill")

    def check_redaction(self, output, *markers):
        test_cli.CliTests.check_redaction(
            self, output, "vault.json", "inbox.json", "Brass bell", PRIVATE, HELD, *markers
        )

    def data(self, *args, fail=False):
        result = subprocess.run(
            [CLI, *args], cwd=self.root, env=self.env, input=b"",
            capture_output=True, timeout=test_cli.TIMEOUT,
        )
        self.check_redaction(result.stderr.decode(), "out.json", "out.txt")
        if fail:
            self.assertGreater(result.returncode, 0)
            self.assertEqual(result.stdout, b"")
            self.assertTrue(result.stderr.strip())
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.check_redaction(result.stdout.decode())
        return json.loads(result.stdout)

    def ingest(self, *threads, product="claude"):
        raw = json.dumps(threads, ensure_ascii=False).encode()
        self.source.write_bytes(raw)
        report = self.data("import", self.store, product, self.source)
        self.assertEqual(self.source.read_bytes(), raw)
        self.assertEqual(report["source_sha256"], hashlib.sha256(raw).hexdigest())
        for item in report["items"]:
            self.assertTrue(item["reason"])
        return report["items"]

    def accept(self, text):
        item, = self.ingest(thread(text))
        self.assertEqual(item["status"], "accepted")
        return item["version"]

    def versions(self):
        listing = self.data("list", self.store)
        self.assertEqual(listing["scope"], "mill")
        for item in listing["items"]:
            self.assertNotIn("parts", item)
        return [item["version"] for item in listing["items"]]

    def test_selected_versions_round_trip_over_both_protocols(self):
        note = thread("Hear the chime.")
        note["chat_messages"].append({"uuid": "quiet", "sender": "tool", "text": HELD})
        note_items = self.ingest(note, thread(PRIVATE, "attic"))
        self.assertCountEqual([i["status"] for i in note_items], ["accepted", "held", "accepted"])
        selected = next(i for i in note_items if i["pointer"] == "/0/chat_messages/0")
        items = self.ingest(branch(), product="chatgpt")
        self.assertCountEqual([i["status"] for i in items], ["structural", "accepted"])
        tip = next(i for i in items if i["status"] == "accepted")
        self.assertNotIn(HELD, self.store.read_text(encoding="utf-8"))
        self.assertEqual(len(self.versions()), 3)

        args = ["--select", tip["version"], "--select", selected["version"]]
        export = self.root / "out.json"
        shared = self.root / "out.txt"
        self.data("export", self.store, export, *args)
        self.data("share", self.store, shared, "--scope", "mill", *args)
        for path in (self.store, export, shared):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        text = shared.read_bytes().decode()
        self.assertEqual(text.encode(), export.read_bytes())
        self.assertNotIn(PRIVATE, text)
        self.assertNotIn(HELD, text)
        packet = json.loads(text)
        first, second = packet["records"]
        self.assertEqual(packet, {"format": "personal-mcp/1", "scope": "mill",
                                  "records": [first, second]})
        self.assertEqual(first["source_sha256"], hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assertEqual(first["pointer"], "/0/mapping/tip/message")
        self.assertEqual(first["parts"], PARTS)
        self.assertEqual(first["role"], "assistant")
        self.assertEqual(first["version"], tip["version"])
        self.assertEqual(second["version"], selected["version"])
        self.assertEqual(second["parts"], ["Hear the chime."])
        self.assertEqual(second["created_at"], WHEN)
        self.assertEqual(second["role"], "human")

        for protocol in (test_cli.LEGACY, test_cli.CURRENT):
            with self.subTest(protocol=protocol), self.server(
                ["--project", "mill", "--file", "sound=out.txt"], protocol=protocol,
            ) as wire:
                self.assertEqual(wire.call("list_context")["records"], ["sound"])
                wire.check_record(text, project="mill", record="sound")
                wire.denied("read_record", project="attic", id="sound")
                wire.denied("read_record", project="mill", id="vault")
        with self.server() as restarted:
            restarted.denied("read_record", project="mill", id="sound")

    def test_transcript_keeps_each_turn_and_links_back_to_full_records(self):
        original = self.accept('Reed wrote, "Ring once."')
        note = thread("Ring twice.")
        note["chat_messages"][0].update(updated_at=WHEN, files=[{"file_name": "score.pdf"}])
        revised, _ = self.ingest(note, thread(PRIVATE, "attic"))
        doc = branch()
        doc["mapping"]["tip"]["message"].update(
            create_time=0, update_time=2.5, metadata={"attachments": [{"id": "tune"}]})
        doc["current_node"] = "tip"
        _, reply = self.ingest(doc, product="chatgpt")
        versions = [original, reply["version"], revised["version"]]
        args = [arg for v in versions for arg in ("--select", v)]
        before = self.store.read_bytes()
        export = self.root / "out.json"
        shared = self.root / "out.txt"
        receipt = self.data("export", self.store, export, "--transcript", *args)
        raw = export.read_bytes()
        self.assertEqual(receipt, {"records": 3, "bytes": len(raw),
                                   "sha256": hashlib.sha256(raw).hexdigest()})
        self.assertEqual(self.data("share", self.store, shared, "--scope", "mill",
                                   "--transcript", "--reviewed", receipt["sha256"], *args), receipt)
        self.assertEqual(shared.read_bytes(), raw)
        self.assertNotIn(PRIVATE.encode(), raw)
        packet = json.loads(raw)
        self.assertEqual(set(packet), {"format", "scope", "role_note", "records"})
        self.assertEqual(packet["format"], "personal-mcp/transcript/1")
        self.assertEqual(packet["scope"], "mill")
        for phrase in ("product", "cannot verify", "names", "poster's identity", "authorship"):
            self.assertIn(phrase, packet["role_note"])
        turns = packet["records"]
        self.assertEqual([t["version"] for t in turns], versions)
        self.assertEqual([t["role"] for t in turns], ["human", "assistant", "human"])
        self.assertEqual([t["parts"] for t in turns],
                         [['Reed wrote, "Ring once."'], PARTS, ["Ring twice."]])
        self.assertEqual(turns[1]["attachments"], [{"id": "tune"}])
        self.assertEqual(turns[2]["attachments"], [{"file_name": "score.pdf"}])

        # Existing Python callers can still request the full export without a new attribute.
        full = self.root / "full.json"
        data.run(SimpleNamespace(action="export", store=str(self.store), output=str(full),
                                 select=[t["version"] for t in turns]))
        self.assertLess(len(raw), full.stat().st_size)
        for turn, record in zip(turns, json.loads(full.read_bytes())["records"], strict=True):
            self.assertEqual(record["confidence"], "label_only")
            for field in ("product", "thread_id", "message_id", "role", "parts",
                          "created_at", "updated_at", "version"):
                self.assertEqual(turn[field], record[field])
            self.assertEqual(turn.get("node_id"), record.get("node_id"))
            self.assertEqual(turn.get("attachments", []), record["attachments"])
            self.assertNotIn("confidence", turn)
            self.assertNotIn("imported_at", turn)
            self.assertNotIn("source_sha256", turn)
            for ref, source in zip(turn["sources"], record["sources"], strict=True):
                self.assertTrue(source.pop("imported_at"))
                self.assertEqual(ref, source)
        self.assertEqual(self.store.read_bytes(), before)
        for protocol in (test_cli.LEGACY, test_cli.CURRENT):
            with self.server(["--project", "mill", "--file", "sound=out.txt"],
                             protocol=protocol) as wire:
                wire.check_record(raw.decode(), project="mill", record="sound")

    def test_transcript_review_binds_format_selection_order_and_sources(self):
        first = self.accept("One")
        second = self.accept("Two")
        a, b = ["--select", first], ["--select", second]
        export = ["export", self.store]
        full = self.data(*export, "full.json", *a, *b)["sha256"]
        review = self.data(*export, "out.json", "--transcript", *a, *b)["sha256"]
        share = ["share", self.store, "out.txt", "--scope", "mill"]
        for args in (
            ["--reviewed", review, *a, *b],
            ["--transcript", "--reviewed", full, *a, *b],
            ["--transcript", "--reviewed", review, *b, *a],
            ["--transcript", "--reviewed", review, *a],
            ["--transcript", "--reviewed", review, "--reviewed", review, *a, *b],
            ["--transcript", "--transcript", *a],
            ["--transcript", *a, *a],
        ):
            self.data(*share, *args, fail=True)
        self.data(*export, "bad.json", "--transcript", "--transcript", *a, fail=True)
        self.assertFalse((self.root / "bad.json").exists())
        self.data("share", self.store, "out.txt", "--scope", "attic", "--transcript", *a, fail=True)
        self.ingest(thread("One"), thread(PRIVATE, "attic"))
        self.data(*share, "--transcript", "--reviewed", review, *a, *b, fail=True)
        self.assertFalse((self.root / "out.txt").exists())

    def test_transcript_branch_links_are_local_to_each_selected_snapshot(self):
        parents = []
        for body in ("Public", PRIVATE):
            doc = branch()
            doc["current_node"] = "base"
            doc["mapping"]["base"]["message"] = {
                "id": "first", "author": {"role": "user"},
                "content": {"content_type": "text", "parts": [body]}}
            parent, child = self.ingest(doc, product="chatgpt")
            parents.append(parent["version"])
        args = ["--transcript", "--select", child["version"]]
        self.data("export", self.store, "one.json", *args)
        raw = (self.root / "one.json").read_bytes()
        self.assertNotIn(b"base", raw)
        self.assertNotIn(PRIVATE.encode(), raw)
        self.data("share", self.store, "out.txt", "--scope", "mill", *args, "--select", parents[0])
        raw = (self.root / "out.txt").read_bytes()
        self.assertNotIn(PRIVATE.encode(), raw)
        child, parent = json.loads(raw)["records"]
        self.assertEqual(len(child["sources"]), 2)
        for ref in child["sources"]:
            for field in ("parent_id", "current_node"):
                if ref["source_sha256"] == parent["sources"][0]["source_sha256"]:
                    self.assertEqual(ref[field], "base")
                else:
                    self.assertIsNone(ref[field])
                    self.assertTrue(ref[field + "_withheld"])

    def test_unselected_branch_ids_stay_private_on_replay(self):
        doc = branch()
        items = self.ingest(doc, product="chatgpt")
        version = items[1]["version"]
        doc["mapping"]["tip"]["children"] = ["other-node"]
        doc["mapping"]["other-node"] = {"parent": "tip", "message": {
            "id": "hidden", "author": {"role": "tool"},
            "content": {"content_type": "text", "parts": [HELD]}}}
        doc["current_node"] = "other-node"
        self.ingest(doc, product="chatgpt")
        self.data("share", self.store, "chosen.txt", "--scope", "mill", "--select", version)
        text = (self.root / "chosen.txt").read_text()
        self.assertNotIn("other-node", text)
        self.assertNotIn(HELD, text)
        record, = json.loads(text)["records"]
        self.assertTrue(record["parent_id_withheld"])
        self.assertTrue(any(s.get("current_node_withheld") for s in record["sources"]))

    def test_same_thread_in_separate_snapshots_and_changed_review(self):
        doc = branch()
        tip = self.ingest(doc, product="chatgpt")[1]["version"]
        select = ["--select", tip]
        review = self.data("export", self.store, "review.json", *select)["sha256"]
        self.data("share", self.store, "before.txt", "--scope", "mill", *select,
                  "--reviewed", review)
        doc["mapping"]["tip"]["children"] = ["split"]
        doc["mapping"]["split"] = {"parent": "tip", "message": None}
        doc["current_node"] = "split"
        other = branch()
        other["mapping"]["split"] = other["mapping"].pop("tip")
        other["mapping"]["base"]["children"] = ["split"]
        other["mapping"]["split"]["message"]["id"] = "separate"
        items = self.ingest(doc, other, product="chatgpt")
        self.data("share", self.store, "after.txt", "--scope", "mill", *select,
                  "--reviewed", review, fail=True)
        self.assertFalse((self.root / "after.txt").exists())
        self.data("export", self.store, "both.json", *select, "--select", items[-1]["version"])
        first = json.loads((self.root / "both.json").read_bytes())["records"][0]
        self.assertTrue(any(s.get("current_node_withheld") for s in first["sources"]))

    def test_parent_visibility_is_specific_to_each_source(self):
        versions = []
        for text in ("Public", PRIVATE):
            doc = branch()
            doc["mapping"]["base"]["message"] = {
                "id": "first", "author": {"role": "user"},
                "content": {"content_type": "text", "parts": [text]}}
            parent, child = self.ingest(doc, product="chatgpt")
            versions.append(parent["version"])
        self.data("export", self.store, "out.json", "--select", versions[0],
                  "--select", child["version"])
        raw = (self.root / "out.json").read_text()
        self.assertNotIn(PRIVATE, raw)
        first, last = json.loads(raw)["records"]
        self.assertTrue(last["parent_id_withheld"])
        for source in last["sources"]:
            if source["source_sha256"] == first["source_sha256"]:
                self.assertEqual(source["parent_id"], "base")
            else:
                self.assertIsNone(source["parent_id"])
                self.assertTrue(source["parent_id_withheld"])

    def test_invalid_store_shape_with_matching_checksum(self):
        version = self.accept("Public")
        good = self.store.read_bytes()
        for field in ("versions", "retired", "sources", "observation"):
            envelope = json.loads(good)
            state = envelope["store"]
            entry = state["versions"][version]
            if field in state:
                state[field] = []
            elif field == "sources":
                entry[field] = [PRIVATE]
            else:
                entry["sources"][next(iter(entry["sources"]))] = []
            raw = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            envelope["sha256"] = hashlib.sha256((raw + "\n").encode()).hexdigest()
            bad = json.dumps(envelope).encode()
            self.store.write_bytes(bad)
            for args in (["list", self.store],
                         ["export", self.store, "out.json", "--select", version],
                         ["share", self.store, "out.txt", "--scope", "mill", "--select", version]):
                result = subprocess.run([CLI, *args], cwd=self.root, env=self.env,
                                        capture_output=True, timeout=test_cli.TIMEOUT)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")
                self.assertTrue(result.stderr.startswith(b"Cannot complete request."))
                self.assertNotIn(b"Traceback", result.stderr)
                self.assertEqual(self.store.read_bytes(), bad)
                self.assertFalse((self.root / "out.txt").exists())
                self.assertFalse((self.root / "out.json").exists())

    def test_duplicate_parent_uuid_never_implies_a_particular_revision(self):
        doc = thread("First version")
        doc["chat_messages"].extend([
            {"uuid": "answer", "parent_message_uuid": "bell",
             "sender": "assistant", "text": "Agreed."},
            {"uuid": "bell", "sender": "human", "text": "Second version"},
        ])
        first, reply, second = self.ingest(doc)
        for i, parent in enumerate((first, second)):
            for mode in ([], ["--transcript"]):
                path = self.root / f"pair-{i}-{len(mode)}.txt"
                self.data("share", self.store, path, "--scope", "mill", *mode,
                           "--select", parent["version"], "--select", reply["version"])
                chosen, child = json.loads(path.read_bytes())["records"]
                self.assertEqual(chosen["version"], parent["version"])
                ref, = child["sources"]
                self.assertIsNone(ref["parent_id"])
                self.assertTrue(ref["parent_id_withheld"])
                if not mode:
                    self.assertIsNone(child["parent_id"])
        # A later unambiguous snapshot can still support the same link.
        doc["chat_messages"].pop()
        _, same = self.ingest(doc)
        self.assertEqual(same["version"], reply["version"])
        self.data("export", self.store, "both.json", "--select", first["version"],
                  "--select", reply["version"])
        child = json.loads((self.root / "both.json").read_bytes())["records"][1]
        self.assertIsNone(child["parent_id"])
        self.assertCountEqual([s["parent_id"] for s in child["sources"]], [None, "bell"])

    def test_held_duplicate_parent_is_also_ambiguous(self):
        doc = thread("First version")
        doc["chat_messages"].extend([
            {"uuid": "answer", "parent_message_uuid": "bell",
             "sender": "assistant", "text": "Agreed."},
            {"uuid": "bell", "sender": "human", "text": HELD, "hidden": True},
        ])
        first, reply, hidden = self.ingest(doc)
        self.assertEqual(hidden["status"], "held")
        self.data("export", self.store, "both.json", "--select", first["version"],
                  "--select", reply["version"])
        raw = (self.root / "both.json").read_text()
        self.assertNotIn(HELD, raw)
        child = json.loads(raw)["records"][1]
        self.assertIsNone(child["parent_id"])
        self.assertTrue(child["sources"][0]["parent_id_withheld"])

    def test_retire_covers_all_revisions_of_one_identity_only(self):
        old = self.accept("Once")
        new = self.accept("Twice")
        self.assertNotEqual(old, new)
        for docs in ((thread("Once"), thread("Once", "attic")),
                     (thread("Once", "attic"), thread("Once"))):
            items = self.ingest(*docs)
            self.assertEqual(next(i for i in items if i["version"] == old)["status"], "duplicate")
        other = next(i["version"] for i in items if i["version"] != old)
        tip = next(i["version"] for i in self.ingest(branch(), product="chatgpt")
                   if i["status"] == "accepted")
        self.assertCountEqual(self.versions(), [old, new, other, tip])
        self.data("retire", self.store, "--select", old)
        self.assertNotIn("Twice", self.store.read_text(encoding="utf-8"))
        for text in ("Once", "Twice", "Thrice"):
            item, = self.ingest(thread(text))
            self.assertEqual(item["status"], "rejected")
        self.assertCountEqual(self.versions(), [other, tip])
        self.data("export", self.store, "out.json", "--select", other, "--select", old, fail=True)
        self.data("share", self.store, "out.txt", "--scope", "mill", "--select", new, fail=True)
        self.assertFalse((self.root / "out.json").exists())
        self.assertFalse((self.root / "out.txt").exists())

    def test_invalid_options_and_existing_targets_leave_files_untouched(self):
        version = self.accept(PRIVATE)
        select = ["--select", version]
        original = self.store.read_bytes()
        source = self.source.read_bytes()
        share = ["share", self.store, "out.txt"]
        for args in (
            ["init", self.store, "--scope", "other"],
            ["init", "out.json", "--scope", "A"],
            ["init", "out.json", "--scope", "mill", "--scope", "mill"],
            ["list", self.store, "--probe-marker"],
            ["import", self.store, "claude", self.store],
            ["export", self.store, self.source, *select],
            ["export", self.store, "out.json"],
            ["export", self.store, "out.json", *select, *select],
            ["retire", self.store, "--select", version[:-1]],
            [*share, *select], [*share, "--scope", "attic", *select],
            [*share, "--scope", "mill"], [*share, "--scope", "mill", "--scope", "mill", *select],
        ):
            with self.subTest(args=args):
                self.data(*args, fail=True)
                self.assertEqual(self.store.read_bytes(), original)
                self.assertEqual(self.source.read_bytes(), source)
                self.assertFalse((self.root / "out.json").exists())
                self.assertFalse((self.root / "out.txt").exists())

    def test_failed_import_cannot_commit_a_valid_prefix_or_repair_a_broken_store(self):
        original = self.store.read_bytes()
        valid = json.dumps([thread(PRIVATE)]).encode()
        for raw in (
            valid.replace(b'"mill"', b'"' + b'x' * 257 + b'"'),
            valid.replace(b'"mill"', b'"mill","number":1e-999'),
            valid + b"\xff", valid[:-1] + b",42]",
            valid.replace(b'"mill"', b'"a","uuid":"mill"'),
            valid.replace(b'"mill"', b'"mill","extra":NaN'),
        ):
            with self.subTest(raw=raw):
                self.source.write_bytes(raw)
                self.data("import", self.store, "claude", self.source, fail=True)
                self.assertEqual(self.store.read_bytes(), original)
        self.source.write_bytes(valid)
        self.store.write_bytes(b"{")
        self.data("import", self.store, "claude", self.source, fail=True)
        self.assertEqual(self.store.read_bytes(), b"{")
        self.store.unlink()
        self.data("import", self.store, "claude", self.source, fail=True)
        self.assertFalse(self.store.exists())

    def test_reject_indirect_and_special_paths(self):
        version = self.accept(PRIVATE)
        original = self.store.read_bytes()
        (self.root / "link.json").symlink_to(self.source)
        (self.root / "alias").symlink_to(self.root, target_is_directory=True)
        (self.root / "dir").mkdir()
        os.mkfifo(self.root / "pipe.json")
        for path in ("link.json", "alias/inbox.json", "dir/../inbox.json", "pipe.json"):
            with self.subTest(path=path):
                self.data("import", self.store, "claude", path, fail=True)
        os.link(self.source, self.root / "hard.json")
        self.data("import", self.store, "claude", self.source, fail=True)
        self.data("list", "alias/vault.json", fail=True)
        self.data("export", self.store, "alias/out.json", "--select", version, fail=True)
        self.assertFalse((self.root / "out.json").exists())
        self.assertEqual(self.store.read_bytes(), original)

    def test_concurrent_imports_survive_restart(self):
        def submit(index):
            path = self.root / f"note-{index}.json"
            path.write_text(json.dumps([thread(str(index))]), encoding="utf-8")
            result = self.data("import", self.store, "claude", path)
            return result["items"][0]["version"]

        with ThreadPoolExecutor(max_workers=4) as pool:
            versions = list(pool.map(submit, range(4)))
        self.assertEqual(len(set(versions)), 4)
        self.assertCountEqual(self.versions(), versions)

    def test_input_limit_applies_to_the_entire_file(self):
        raw = json.dumps([thread(PRIVATE)]).encode()
        with self.source.open("wb") as stream:
            stream.write(raw)
            chunk = b" " * (1 << 20)
            for _ in range(63):
                stream.write(chunk)
            stream.write(chunk[len(raw) - 1:])
        self.assertEqual(self.source.stat().st_size, (64 << 20) + 1)
        self.data("import", self.store, "claude", self.source, fail=True)
        self.assertEqual(self.versions(), [])

    def test_share_limit_counts_the_complete_utf8_packet(self):
        self.check_share_limit()

    def test_transcript_share_limit_counts_the_complete_utf8_packet(self):
        self.check_share_limit("--transcript")

    def check_share_limit(self, *options):
        # Measure the envelope with one multibyte character, then pad with ASCII.
        padding = 0
        for limit in (None, 65536, 65537):
            body = "\u266b" + "x" * padding
            version = self.accept(body)
            path = self.root / f"packet-{limit}.json"
            self.data("export", self.store, path, "--select", version, *options)
            raw = path.read_bytes()
            self.assertEqual(json.loads(raw)["records"][0]["parts"], [body])
            if limit is None:
                padding = 65536 - len(raw)
                continue
            self.assertEqual(len(raw), limit)
            target = path.with_suffix(".txt")
            self.data("share", self.store, target, "--scope", "mill", "--select", version, *options,
                      fail=limit > 65536)
            if limit == 65536:
                self.assertEqual(target.read_bytes(), raw)
            else:
                self.assertFalse(target.exists())
            padding += 1
