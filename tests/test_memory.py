"""Private fictional homes only. Run against the installed distribution."""

import json
import os
import pty
import re
import secrets
import select
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import test_cli
from personal_mcp import data, memory_cli, memory_store as store
from personal_mcp.memory_edit import external
from personal_mcp.memory_view import Narrow, query, utc

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
ARGS = ["--project", "garden", "--memory", "desk", "--profile", "reader",
        "--purpose", "planning"]
ONE = "2024-03-01T10:00:00Z"
TWO = "2024-03-04T10:00:00Z"
THREE = "2024-03-08T10:00:00Z"
NOW = "2025-01-01T00:00:00Z"


def sample(name="memory"):
    return json.loads((EXAMPLES / (name + ".json")).read_bytes())


def choice(key, value, when=ONE, **options):
    save, decision, grant = sample()
    save["id"] = key
    save["quote"] = f"Decision {key} confirms {value}."
    save["record"].update(message_id=key, parts=[save["quote"]])
    decision.update(id=key, sources=[key], value=value, start=when, **options)
    grant["decision"] = key
    return [save, decision, grant]


class MemoryTests(unittest.TestCase):
    server = test_cli.CliTests.server
    check_redaction = test_cli.CliTests.check_redaction
    rejected = test_cli.CliTests.rejected

    def setUp(self):
        test_cli.CliTests.setUp(self)
        env = patch.dict(os.environ, self.env)
        env.start()
        self.addCleanup(env.stop)
        self.data = self.root / "data"
        self.data.mkdir(mode=0o700)
        store.initialize("desk", str(self.data))
        self.live = self.data / store.LIVE
        self.witness = Path(store.home()) / store.ROOT
        self.path = str(self.root / "proposal.json")

    def state(self):
        with store.locked("desk") as handles:
            return store.current(*handles)

    def review(self, actions):
        op = secrets.token_hex(16)
        Path(self.path).write_bytes(data.encode(actions))
        with store.locked("desk") as handles:
            _, check = memory_cli.preview(store.current(*handles), handles[2], self.path, op)
        return "desk", self.path, op, check

    def edit(self, actions):
        return memory_cli.apply(*self.review(actions))

    def get(self, *, profile="reader", purpose="planning", now=NOW, tool="memory_state", **kw):
        return query(self.state(), "garden", profile, purpose, tool, dict(project="garden", **kw),
                     utc(now))["items"]["gate"]

    def diff(self, axis, first, last, fixed):
        return self.get(tool="memory_diff", items=["gate"],
                        **{"from": first, "to": last, "axis": axis, "fixed": fixed})

    def test_exact_span_and_default_deny(self):
        save, decision, grant = sample()
        self.edit([save, decision])
        self.assertNotIn(b"Other notes", self.live.read_bytes())
        with self.assertRaises(ValueError):
            self.get()
        self.edit([grant])
        result = self.get()
        self.assertEqual(result["sources"][0]["quote"], save["quote"])
        self.assertEqual(result["sources"][0]["end"], len(save["quote"]))
        for kw in (dict(profile="guest"), dict(purpose="sales"), dict(items=["hidden"]),
                   dict(known_by=True), dict(at="2024-01-01"), dict(now=ONE, at=TWO)):
            with self.subTest(kw), self.assertRaises(ValueError):
                self.get(**kw)
        self.edit([choice("secret", "new")[0]])
        self.assertEqual(self.get(), result)

    def test_reject_false_identity_bad_spans_and_extra_fields(self):
        save, decision, grant = sample()
        for action in (dict(save, start=False), dict(save, quote="misquoted"),
                       dict(save, owner_verified=True), dict(save, start=-1),
                       dict(save, record=dict(save["record"], role="assistant")),
                       dict(save, record=dict(save["record"], use=True))):
            with self.assertRaises(ValueError):
                self.edit([action, decision, grant])
        self.assertEqual(self.state()["generation"], 0)

    def test_record_cutoff_and_effective_diff(self):
        self.edit(sample())
        self.edit(sample("memory-change"))
        self.assertEqual(self.get()["value"], "oak")
        self.assertEqual(self.get(known_by=1)["value"], "cedar")
        self.assertEqual(self.get(at="2024-03-04T10:30:00+01:00")["value"], "cedar")
        for result in (self.diff("known", 1, 2, THREE), self.diff("effective", ONE, TWO, 2)):
            self.assertEqual(result["before"]["value"], "cedar")
            self.assertEqual(result["after"]["value"], "oak")
            self.assertEqual(result["change"], "changed")
        self.edit([dict(op="stop", source="note")])
        with self.assertRaises(ValueError):
            self.diff("known", 1, 2, THREE)
        self.assertEqual(self.get()["value"], "oak")

    def test_withdraw_and_expire_do_not_revive(self):
        self.edit(sample())
        self.edit(choice("other", "ash", TWO, action="replace", targets=["gate-one"], until=THREE))
        self.assertEqual(self.get(at=TWO)["value"], "ash")
        self.assertEqual(self.get(at=THREE)["reason"], "expired")
        self.edit([dict(op="erase", source="other")])
        with self.assertRaises(ValueError):
            self.get()
        self.edit(choice("cancel", None, TWO, action="withdraw", targets="prior"))
        self.assertEqual(self.get()["reason"], "withdrawn")

    def test_late_approval_and_parallel_replacements(self):
        self.edit(choice("revision", "ash", TWO, action="replace", targets="prior"))
        self.edit(sample())
        self.assertEqual(self.get()["value"], "ash")
        self.assertEqual(self.get(at=ONE)["value"], "cedar")
        self.edit(choice("second", "elm", TWO, action="replace", targets=["gate-one"]))
        self.assertEqual(self.get()["reason"], "conflict")

    def test_conflict_expiry_resolution_and_late_rival(self):
        self.edit(choice("early", "ash", until=TWO) + choice("late", "oak"))
        self.assertEqual(self.get()["reason"], "conflict")
        with self.assertRaises(ValueError):
            self.edit(choice("fix", "ash", THREE, action="resolve", targets=["late"]))
        self.edit(choice("fix", "ash", THREE, action="resolve", targets=["late", "early"]))
        self.assertEqual(self.get()["value"], "ash")
        self.assertEqual(self.get(known_by=1)["reason"], "conflict")
        self.edit(choice("extra", "elm"))
        self.assertIsNone(self.get()["value"])

    def test_hidden_conflict_erasure_and_reconfirmation(self):
        self.edit(sample() + choice("red", "red"))
        self.edit([dict(op="stop", source="red")])
        with self.assertRaises(ValueError):
            self.get()
        self.edit([dict(op="erase", source="red")])
        with self.assertRaises(ValueError):
            self.get()
        self.edit(choice("fix", "ash", THREE, action="resolve", targets=["gate-one"]))
        self.assertEqual(self.get()["value"], "ash")

    def test_independent_and_joint_support(self):
        self.edit(sample())
        self.edit(choice("second", "cedar", TWO))
        self.assertEqual(self.diff("known", 1, 2, THREE)["change"], "evidence")
        save, decision, grant = choice("paired", "cedar")
        decision["sources"].append("note")
        self.edit([save, decision, grant])
        self.edit([dict(op="erase", source="note")])
        self.assertEqual([c["message_id"] for c in self.get()["sources"]], ["second"])
        self.assertNotIn("paired", self.state()["decisions"])
        self.assertNotIn(b"note-17", self.live.read_bytes())

    def test_stopped_notice_separate_approval(self):
        self.edit(sample())
        stop = dict(op="stop", source="note")
        notice = choice("notice", None, TWO, action="stopped", targets="prior")
        self.edit([stop, *notice[:2]])
        with self.assertRaises(ValueError):
            self.get()
        self.edit([notice[-1], dict(op="erase", source="note")])
        self.assertEqual(self.get()["reason"], "stopped")
        self.edit(choice("later", "cedar", THREE))
        self.assertEqual(self.get()["value"], "cedar")

    def test_expiring_and_overlapping_grants(self):
        save, decision, grant = sample()
        self.edit([save, decision, dict(grant, until=TWO, features=["current"]),
                   dict(grant, until=TWO), dict(grant, profile="friend")])
        self.assertEqual(self.get(now=ONE)["value"], "cedar")
        with self.assertRaises(ValueError):
            self.get(now=TWO)
        self.edit([dict(op="stop", source="note", profile="reader")])
        with self.assertRaises(ValueError):
            self.get(now=ONE)
        self.assertEqual(self.get(profile="friend")["value"], "cedar")

    def test_copy_chain_and_new_id_reimport(self):
        original = sample()[0]
        clone = choice("clone", "version")[0]
        clone["copy_of"] = "note"
        self.edit([original, clone])
        self.edit([dict(op="erase", source="note")])
        self.assertEqual(self.state()["sources"], {})
        for key, text in (("note-17", "Changed content"), ("new", original["quote"]),
                          ("new", "Prefix " + original["quote"] + " suffix"),
                          ("new", original["quote"].replace("I", "\uff29"))):
            action = dict(original, id="attempt", quote=text,
                          record=dict(original["record"], message_id=key, parts=[text[:4], text[4:]]))
            with self.assertRaises(ValueError):
                self.edit([action])
        self.assertNotIn(original["quote"].encode(), self.witness.read_bytes())

    def test_review_binding_receipt_and_stale_writer(self):
        approval = self.review(sample())
        Path(self.path).write_bytes(data.encode(sample()) + b" ")
        with self.assertRaises(ValueError):
            memory_cli.apply(*approval)
        Path(self.path).write_bytes(data.encode(sample()))
        receipt = memory_cli.apply(*approval)
        self.assertEqual(store.status("desk", approval[2]), receipt)
        self.assertEqual(memory_cli.apply(*approval), receipt)
        with self.assertRaises(ValueError):
            memory_cli.apply(*approval[:3], "bad")
        stale = self.review(sample("memory-change"))
        self.edit([choice("private", "ash")[0]])
        Path(self.path).write_bytes(data.encode(sample("memory-change")))
        with self.assertRaises(ValueError):
            memory_cli.apply(*stale)

    def test_external_store_exact_location_and_review(self):
        raw = (EXAMPLES / "chatgpt.json").read_bytes()
        state = dict(format=data.FORMAT, scope="garden", versions={}, retired={})
        data.ingest(state, "chatgpt", raw, 0)
        path = self.root / "input.json"

        def write():
            path.write_bytes(data.encode(dict(store=state, sha256=data.digest(data.encode(state)))))

        write()
        _, entries = external(str(path), "store")
        version, = entries
        location, = entries[version]["sources"]
        save = dict(op="save", id="order", kind="store", file=str(path), version=version,
                    location=location, start=6, quote="80 copies")
        review = self.review([save])
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            memory_cli.apply(*review)
        self.edit([save])
        self.assertEqual(self.state()["sources"]["order"]["record_sha256"], version)
        state["retired"][data.identity(entries[version]["record"])] = ONE
        write()
        with self.assertRaises(ValueError):
            self.edit([save])
        for product in ("claude", "chatgpt"):
            self.assertTrue(external(str(EXAMPLES / (product + ".json")), product)[1])

    def test_snapshot_restore_and_old_readers(self):
        self.edit(sample())
        stale = self.live.read_bytes()
        self.edit([dict(op="erase", source="note")])
        new = self.live.read_bytes()
        self.live.write_bytes(stale)
        with self.assertRaises(ValueError):
            self.state()
        backup = self.root / "matching.pmem"
        backup.write_bytes(new)
        backup.chmod(0o600)
        store.recover("desk", str(backup))
        self.assertEqual(self.state()["sources"], {})
        with self.assertRaises(ValueError):
            data.load(stale)
        self.brief.write_bytes(stale)
        self.rejected("--project", "garden", "--file", "brief=fold.md")
        self.witness.unlink()
        self.rejected(*ARGS)
        alternate = self.root / "another"
        alternate.mkdir(mode=0o700)
        with self.assertRaises(OSError):
            store.initialize("another", str(alternate))

    def test_permissions_links_and_stray_files(self):
        self.live.chmod(0o644)
        with self.assertRaises(ValueError):
            self.state()
        self.live.chmod(0o600)
        link = self.root / "link"
        os.link(self.live, link)
        with self.assertRaises(ValueError):
            self.state()
        link.unlink()
        (self.data / "leftover").write_bytes(b"x")
        with self.assertRaises(ValueError):
            store.recover("desk")

    def test_sync_faults_and_forward_recovery(self):
        original = os.fsync
        for failure in range(1, 11):
            review = self.review([choice(f"item-{failure}", "ash")[0]])
            count = 0

            def fail(fd):
                nonlocal count
                count += 1
                if count == failure:
                    raise OSError
                original(fd)

            with patch.object(os, "fsync", fail), self.assertRaises(OSError):
                memory_cli.apply(*review)
            store.recover("desk")
            status = store.status("desk", review[2])
            self.assertEqual(f"item-{failure}" in self.state()["sources"],
                             status["status"] == "committed")

    def test_pending_missing_target_fails_closed(self):
        self.edit(sample())
        approval = self.review([dict(op="erase", source="note")])
        with patch.object(store, "finish", side_effect=OSError), self.assertRaises(OSError):
            memory_cli.apply(*approval)
        self.assertEqual(store.status("desk", approval[2])["status"], "pending")
        with self.assertRaises(ValueError):
            self.get()
        path = self.data / store.NEXT
        data_bytes = path.read_bytes()
        path.write_bytes(self.live.read_bytes())
        with self.assertRaises(ValueError):
            store.recover("desk")
        path.write_bytes(data_bytes)
        store.recover("desk")
        self.assertEqual(self.state()["sources"], {})

    def test_limits_and_history_grants(self):
        save, decision, grant = sample()
        self.edit([save, decision, dict(grant, features=["current"])])
        with self.assertRaises(ValueError):
            self.get(at=ONE)
        for i in range(5):
            self.edit(choice(f"note-{i}", "cedar"))
        with self.assertRaises(Narrow):
            self.get()
        with self.assertRaises(ValueError):
            self.edit([dict(save, quote="x"*241)])

    def test_live_stdio_and_legacy_protocol(self):
        self.edit(sample())
        stale = self.live.read_bytes()
        for protocol in (test_cli.CURRENT, test_cli.LEGACY):
            with self.server(ARGS, title="Garden", protocol=protocol) as wire:
                names = [v["name"] for v in wire.request("tools/list")["tools"]]
                self.assertCountEqual(names, ["read_skill", "memory_state", "memory_diff"])
                self.assertEqual(len(wire.request("resources/list")["resources"]), 4)
                self.assertTrue(wire.call("read_skill", name="work-like-me")["text"])
                for tool in ("read_record", "search_records", "edit", "grant", "memory_source"):
                    wire.denied(tool, project="garden")
                wire.denied("memory_state", project="garden", now=ONE)
                wire.denied("memory_state", project="elsewhere")
                wire.denied("memory_state", project="garden", items=["unknown"])
                result = wire.call("memory_state", project="garden")
                self.assertEqual(result["items"]["gate"]["value"], "cedar")
        with self.server(ARGS) as wire:
            self.edit(sample("memory-change"))
            result = wire.call("memory_diff", project="garden", items=["gate"],
                               **{"from": ONE, "to": TWO, "axis": "effective", "fixed": 2})
            self.assertEqual(result["items"]["gate"]["change"], "changed")
            self.edit([dict(op="stop", source="revision")])
            wire.denied("memory_state", project="garden")
            self.live.write_bytes(stale)
            wire.denied("memory_state", project="garden", at=ONE)
        self.rejected(*ARGS)

    def test_cli_terminal_and_refusal(self):
        cli = test_cli.CLI.with_name("personal-memory")
        cmd = [cli, "edit", "desk", EXAMPLES / "memory.json"]
        self.assertNotEqual(subprocess.run(cmd, capture_output=True, input=b"SAVE\n",
                                           env=self.env, timeout=5).returncode, 0)
        for accept in (False, True):
            master, slave = pty.openpty()
            try:
                with subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=slave,
                                      env=self.env) as proc:
                    try:
                        output = b""
                        deadline = time.monotonic() + 10
                        while proc.poll() is None and time.monotonic() < deadline:
                            if select.select([master], [], [], 0.1)[0]:
                                output += os.read(master, 16384)
                                match = re.search(rb"Type ([A-Za-z0-9 ]+) to consent", output)
                                if match:
                                    os.write(master, (match[1] if accept else b"") + b"\n")
                                    output = b""
                        self.assertEqual(proc.wait(timeout=1), 0 if accept else 2)
                    finally:
                        if proc.poll() is None:
                            proc.kill()
            finally:
                os.close(master)
                os.close(slave)
            self.assertEqual(self.state()["generation"], int(accept))

    def test_grant_window_changes_during_review(self):
        save, decision, grant = sample()
        with patch.object(store, "clock", return_value="2030-01-01T00:00:00.000000+00:00"):
            review = self.review([save, decision, dict(grant, until="2030-01-02T00:00:00Z")])
        with patch.object(store, "clock", return_value="2030-01-03T00:00:00.000000+00:00"):
            with self.assertRaises(ValueError):
                memory_cli.apply(*review)
        self.assertEqual(self.state()["generation"], 0)

    def test_actual_handoff_lock_and_expiry(self):
        import fcntl
        from personal_mcp import memory_wire

        now = "2030-01-01T00:00:00.000000+00:00"
        later = "2030-01-02T00:00:00.000000+00:00"
        save, decision, grant = sample()
        self.edit([save, decision, dict(grant, until=later)])
        with patch.object(os, "set_blocking"):
            output = memory_wire.MemoryOutput(("desk", self.state()["uid"], "garden",
                                               "reader", "planning"))
        request = memory_wire.PREFIX + json.dumps(["memory_state", {"project": "garden"}])
        line = json.dumps(dict(result=dict(content=[dict(type="text", text=request)])))
        written = []

        def write(fd, buf):
            with store.folder(store.home()) as lock:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            written.append(bytes(buf))
            return len(buf)

        with patch.object(os, "write", write), patch.object(select, "select",
                                                           return_value=([], [1], [])):
            with patch.object(store, "clock", return_value=now):
                output.send(line)
            self.assertIn(b"cedar", written[0])
            with patch.object(store, "clock", side_effect=[now, now, later]):
                with self.assertRaises(TimeoutError):
                    output.send(line)
            self.assertEqual(len(written), 1)
        with store.folder(store.home()) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_held_notice_and_delayed_resolution(self):
        self.edit(choice("a", "cedar") + choice("b", "oak"))
        self.edit(choice("hold", None, TWO, action="held", targets="prior"))
        self.assertEqual(self.get()["reason"], "held")
        self.edit(choice("new", "cherry", THREE, action="resolve", targets=["a", "b"]))
        self.assertEqual(self.get()["value"], "cherry")

    def test_version_isolation_and_all_revision_erasure(self):
        self.edit(sample())
        new = choice("another", "birch", TWO)
        new[0]["record"]["message_id"] = "note-17"
        self.edit(new[:1])
        self.assertEqual(self.get()["value"], "cedar")
        self.edit([dict(op="erase", source="note")])
        self.assertEqual(self.state()["sources"], {})
        self.assertNotIn(b"birch", self.live.read_bytes())

    def test_explicit_independent_copy_and_partial_repost(self):
        save, decision, grant = choice("separate", "cedar")
        save["quote"] = sample()[0]["quote"]
        save["record"]["parts"] = [save["quote"]]
        self.edit(sample() + [save, decision, grant])
        self.edit([dict(op="erase", source="note", independent=["separate"])])
        self.assertEqual(self.get()["sources"][0]["message_id"], "separate")
        action = choice("repost", "cedar")[0]
        action["quote"] = "Again, " + save["quote"][3:]
        action["record"]["parts"] = [action["quote"]]
        with self.assertRaises(ValueError):
            self.edit([action])

    def test_registration_missing_moved_and_symlinked(self):
        self.edit(sample())
        other = self.root / "other"
        self.data.rename(other)
        self.rejected(*ARGS)
        self.data.symlink_to(other)
        self.rejected(*ARGS)
        self.data.unlink()
        other.rename(self.data)
        self.witness.parent.rename(other)
        alternate = self.root / "alternate"
        alternate.mkdir(mode=0o700)
        with self.assertRaises(FileExistsError):
            store.initialize("new", str(alternate))
        self.rejected(*ARGS)

    def test_bad_configuration_and_current_only(self):
        for args in (ARGS[:-2], [*ARGS, "--store", "file.json"], [*ARGS, "--file", "a=fold.md"],
                     [*ARGS, "--profile", "other"], [*ARGS, "--allow", "source.json"]):
            self.rejected(*args)
        save, decision, grant = sample()
        self.edit([save, decision, dict(grant, features=["current"])])
        with self.server(ARGS) as wire:
            wire.denied("memory_state", project="garden", known_by=1)
            wire.denied("memory_state", project="garden", at=ONE)
            wire.denied("memory_diff", project="garden", items=["gate"],
                        **{"from": ONE, "to": TWO, "axis": "effective", "fixed": 1})
            self.assertEqual(wire.call("memory_state", project="garden")["view"], "current")

    def test_classify_shared_wording_before_stop_or_erase(self):
        def entry(key, value):
            save, decision, grant = choice(key, value)
            save["quote"] = f"My selection for this section is {value}."
            save["record"]["parts"] = [save["quote"]]
            decision["item"] = key
            return [save, decision, grant]

        self.edit(entry("frame", "fir") + entry("rail", "pine"))
        for op in ("stop", "erase"):
            before = self.live.read_bytes()
            with self.assertRaises(ValueError):
                self.edit([dict(op=op, source="frame")])
            self.assertEqual(self.live.read_bytes(), before)
            self.edit([dict(op=op, source="frame", independent=["rail"])])
            self.assertIn("rail", self.state()["sources"])
            self.assertEqual([g["decision"] for g in self.state()["grants"]], ["rail"])
        fresh = entry("step", "elm")
        with self.assertRaises(ValueError):
            self.edit(fresh)
        fresh[0]["overlap"] = "independent"
        self.edit(fresh)
        copied = entry("different", "fir")
        copied[0]["overlap"] = "independent"
        with self.assertRaises(ValueError):
            self.edit(copied)
        copied[0]["record"]["parts"].insert(0, "A repost. ")
        copied[0]["start"] = 10
        with self.assertRaises(ValueError):
            self.edit(copied)

    def test_declared_copies_cannot_be_exempted(self):
        self.edit(sample() + choice("rewrite", "cedar"))
        self.edit([dict(op="stop", source="note", copies=["rewrite"])])
        with self.assertRaises(ValueError):
            self.edit([dict(op="erase", source="note", independent=["rewrite"])])
        self.edit([dict(op="erase", source="note")])
        self.assertFalse(self.state()["sources"])

    def test_review_covers_affected_items_only(self):
        other = choice("unrelated", "clay")
        other[1]["item"] = "pot"
        self.edit(sample() + other)
        _, _, op, _ = self.review(sample("memory-change"))
        with store.locked("desk") as handles:
            plan, _ = memory_cli.preview(store.current(*handles), handles[2], self.path, op)
        review = json.dumps(list(memory_cli.review_lines(plan)))
        self.assertNotIn("unrelated", review)
        self.assertNotIn("Other notes", review)
        for text in ("gate-one", "gate-two", "cedar", "oak", "before_grant", "after_grant"):
            self.assertIn(text, review)

    def test_retroactive_resolution_then_rival_erased(self):
        self.edit(choice("first", "maple") + choice("rival", "fir"))
        self.edit(choice("settlement", "ash", ONE, action="resolve", targets=["first", "rival"]))
        self.assertEqual(self.get(known_by=1)["reason"], "conflict")
        self.edit([dict(op="erase", source="rival")])
        for at in (ONE, TWO, THREE):
            with self.assertRaises(ValueError):
                self.get(at=at, known_by=1)
            for cutoff in (2, 3):
                self.assertEqual(self.get(at=at, known_by=cutoff)["value"], "ash")
        with self.assertRaises(ValueError):
            self.diff("known", 1, 2, ONE)
        self.assertEqual(self.get()["value"], "ash")
        self.assertNotIn(b"rival", self.live.read_bytes())

    def test_erased_hold_has_both_effective_and_record_bounds(self):
        self.edit(choice("first", "maple"))
        self.edit(choice("rival", "fir", TWO))
        self.edit(choice("late", "ash", THREE, action="resolve", targets=["first", "rival"]))
        self.edit([dict(op="erase", source="rival")])
        self.assertEqual(self.get(known_by=1)["value"], "maple")
        self.assertEqual(self.get(at=ONE)["value"], "maple")
        for cutoff in (2, 3, 4):
            with self.assertRaises(ValueError):
                self.get(at=TWO, known_by=cutoff)
        with self.assertRaises(ValueError):
            self.get(at=THREE, known_by=2)
        self.assertEqual(self.get(at=THREE, known_by=3)["value"], "ash")

    def test_retroactive_end_removes_only_later_overlap(self):
        self.edit(choice("first", "maple") + choice("rival", "fir", TWO))
        self.edit(choice("support", "maple", TWO, action="replace", targets=["rival"]))
        self.edit([dict(op="erase", source="rival")])
        with self.assertRaises(ValueError):
            self.get(known_by=1)
        self.assertEqual(self.get(at=ONE, known_by=1)["value"], "maple")
        self.assertEqual(len(self.get(known_by=2)["sources"]), 2)
        self.assertEqual(self.get()["value"], "maple")

    def test_registered_damage_never_restarts_initialization(self):
        self.edit(sample())
        original = self.live.read_bytes()
        anchor = self.root / store.ANCHOR
        registration = anchor.read_bytes()
        witness = self.witness.read_bytes()
        other = self.root / "other"
        other.mkdir(mode=0o700)
        for path, invalid in ((anchor, b""), (anchor, store.REGISTERING + b"broken"),
                              (self.witness, b""), (anchor, None), (self.witness, None)):
            with self.subTest(file=path, invalid=invalid):
                if invalid is None:
                    path.unlink()
                else:
                    path.write_bytes(invalid)
                with self.assertRaises((ValueError, OSError)):
                    review = store.registration("desk")
                    if review:
                        store.registration("desk", review["check"])
                    else:
                        store.recover("desk")
                with self.assertRaises((ValueError, OSError)):
                    store.initialize("other", str(other))
                self.assertEqual(original, self.live.read_bytes())
                path.write_bytes(registration if path == anchor else witness)
                path.chmod(0o600)
        self.assertEqual(self.get()["value"], "cedar")

    def test_initial_registration_process_interruptions(self):
        # Kill only the disposable child at each successive create, rename,
        # mkdir and sync. Exercise the installed owner CLI for every recovery.
        child = """
import os, sys
from personal_mcp import memory_store as store
remaining = int(sys.argv[1])
def trigger():
    global remaining
    remaining -= 1
    if not remaining:
        os._exit(73)
def instrument(name):
    original = getattr(os, name)
    def call(*args, **kwargs):
        result = original(*args, **kwargs)
        if name != 'open' or args[1] & os.O_CREAT:
            trigger()
        return result
    setattr(os, name, call)
for name in ('open', 'fsync', 'mkdir', 'replace'):
    instrument(name)
store.initialize('desk', sys.argv[2])
"""
        phases = set()
        for step in range(1, 50):
            root = self.root / f"test-{step}"
            d = root / "data"
            d.mkdir(parents=True, mode=0o700)
            env = dict(self.env, HOME=str(root))
            proc = subprocess.run([sys.executable, "-c", child, str(step), str(d)],
                                  env=env, capture_output=True, timeout=5)
            if proc.returncode == 0:
                break
            self.assertEqual(proc.returncode, 73, proc.stderr)
            with patch.dict(os.environ, env):
                review = store.registration("desk")
                phase = review["phase"] if review else "ready"
                phases.add(phase)
                if review:
                    with self.assertRaises((ValueError, OSError)):
                        self.state()
                master, slave = pty.openpty()
                try:
                    with subprocess.Popen([test_cli.CLI.with_name("personal-memory"),
                                           "recover", "desk"], stdin=slave, stdout=slave,
                                          stderr=slave, env=env) as owner:
                        try:
                            os.write(master, b"RECOVER\n")
                            self.assertEqual(owner.wait(timeout=5), 0, step)
                        finally:
                            if owner.poll() is None:
                                owner.kill()
                finally:
                    os.close(master)
                    os.close(slave)
                if phase == "unpublished":
                    self.assertEqual(list(root.iterdir()), [d])
                    self.assertFalse(list(d.iterdir()))
                    store.initialize("desk", str(d))
                self.assertEqual(self.state()["generation"], 0)
                self.assertEqual(os.listdir(d), [store.LIVE])
                self.assertEqual(os.listdir(store.home()), [store.ROOT])
                self.assertFalse((root / store.STAGE).exists())
                self.edit(sample())
                self.assertEqual(self.get()["value"], "cedar")
        else:
            self.fail("Initial registration never completed")
        self.assertEqual(step - 1, 24)
        self.assertEqual(phases, {"unpublished", "registering", "ready"})

    def test_live_history_after_retroactive_resolution(self):
        self.edit(choice("left", "elm") + choice("right", "ash"))
        with self.server(ARGS) as wire:
            result = wire.call("memory_state", project="garden", known_by=1)
            self.assertEqual(result["items"]["gate"]["reason"], "conflict")
            self.edit(choice("final", "cedar", ONE, action="resolve", targets=["left", "right"]))
            self.edit([dict(op="erase", source="right")])
            wire.denied("memory_state", project="garden", known_by=1)
            wire.denied("memory_diff", project="garden", items=["gate"],
                        **{"from": 1, "to": 2, "axis": "known", "fixed": ONE})
            for options in ({}, {"known_by": 2}):
                result = wire.call("memory_state", project="garden", **options)
                self.assertEqual(result["items"]["gate"]["value"], "cedar")

    def test_first_recovery_checks_intent_directory_and_partial_bytes(self):
        folder = self.root / "fresh"
        d = folder / "data"
        d.mkdir(parents=True, mode=0o700)
        with patch.dict(os.environ, HOME=str(folder)):
            with patch.object(store, "finish_registration", side_effect=OSError):
                with self.assertRaises(OSError):
                    store.initialize("desk", str(d))
            with self.assertRaises(ValueError):
                store.registration("different")
            check = store.registration("desk")["check"]
            d.rename(folder / "old")
            d.mkdir(mode=0o700)
            with self.assertRaises(ValueError):
                store.registration("desk", check)
            d.rmdir()
            (folder / "old").rename(d)
            with patch.object(store, "create", side_effect=OSError):
                with self.assertRaises(OSError):
                    store.registration("desk", check)
            stage = d / store.NEXT
            stage.write_bytes(b"unrelated")
            stage.chmod(0o600)
            with self.assertRaises(ValueError):
                store.registration("desk", check)
            self.assertEqual(stage.read_bytes(), b"unrelated")
            stage.write_bytes(store.HEADER[:3])
            self.assertEqual(store.registration("desk", check)["status"], "ready")
            self.assertEqual(self.state()["generation"], 0)
            with self.assertRaises(ValueError):
                store.registration("desk", check)

    def test_prior_replacement_late_dispute_both_axes(self):
        self.edit(choice("early", "oak"))
        self.edit(choice("reset", "larch", THREE, action="replace", targets="prior"))
        self.edit(choice("delayed", "ash", TWO))
        self.assertEqual(self.get(at=TWO, known_by=2)["value"], "oak")
        self.assertEqual(self.get(at=TWO, known_by=3)["reason"], "conflict")
        self.assertEqual(self.get(at=THREE, known_by=1)["value"], "oak")
        for cutoff in (2, 3):
            self.assertEqual(self.get(at=THREE, known_by=cutoff)["value"], "larch")
        self.assertEqual(self.diff("known", 2, 3, THREE)["change"], "unchanged")
        self.assertEqual(self.diff("known", 2, 3, TWO)["after"]["reason"], "conflict")
        change = self.diff("effective", TWO, THREE, 3)
        self.assertEqual(change["before"]["reason"], "conflict")
        self.assertEqual(change["after"]["value"], "larch")
        self.assertEqual([s["message_id"] for s in self.get()["sources"]], ["reset"])

    def test_full_replacement_retains_simultaneous_and_later_disputes(self):
        self.edit(choice("early", "oak") + choice("rival", "ash"))
        self.edit(choice("east", "pine", TWO, action="replace", targets="prior")
                  + choice("west", "fir", TWO, action="replace", targets="prior"))
        self.assertEqual(self.get(at=ONE)["reason"], "conflict")
        self.assertEqual(self.get(at=TWO)["reason"], "conflict")
        self.assertEqual({s["message_id"] for s in self.get()["sources"]}, {"east", "west"})
        self.edit(choice("newer", "ash", THREE))
        self.assertEqual(self.get()["reason"], "conflict")
        self.assertEqual({s["message_id"] for s in self.get()["sources"]},
                         {"east", "west", "newer"})
        self.edit([dict(op="erase", source="west")])
        with self.assertRaises(ValueError):
            self.get(at=TWO)

    def test_prior_replacement_stop_erase_and_late_import(self):
        self.edit(choice("before", "oak") + choice("rival", "ash"))
        replacement = choice("new", "pine", THREE, action="replace", targets="prior")
        self.edit(replacement)
        self.assertEqual(self.get()["value"], "pine")
        self.edit([dict(op="stop", source="new")])
        with self.assertRaises(ValueError):
            self.get()
        self.assertEqual(self.get(at=TWO)["reason"], "conflict")
        self.edit([replacement[-1]])
        self.assertEqual(self.get()["value"], "pine")
        self.edit([dict(op="erase", source="new")])
        self.edit(choice("delayed", "birch", TWO))
        with self.assertRaises(ValueError):
            self.get()
        self.assertEqual(self.get(at=TWO)["reason"], "conflict")

    def test_erased_rival_hold_ends_only_on_full_replacement(self):
        self.edit(choice("first", "oak") + choice("second", "ash"))
        self.edit([dict(op="erase", source="second")])
        self.edit(choice("partial", "fir", TWO, action="replace", targets=["first"]))
        with self.assertRaises(ValueError):
            self.get()
        self.edit(choice("complete", "pine", THREE, action="replace", targets="prior"))
        self.assertEqual(self.get()["value"], "pine")
        with self.assertRaises(ValueError):
            self.get(at=TWO)
        with self.assertRaises(ValueError):
            self.get(known_by=3)

    def test_prior_replacement_expiry_does_not_reopen_earlier_values(self):
        self.edit(choice("x", "elm") + choice("y", "ash"))
        self.edit(choice("z", "oak", TWO, action="replace", targets="prior", until=THREE))
        self.assertEqual(self.get(at=TWO)["value"], "oak")
        self.assertEqual(self.get(at=THREE)["reason"], "expired")
        self.assertIsNone(self.get()["value"])

    def test_explicit_scope_review_and_targeted_replacement(self):
        self.edit(choice("x", "elm") + choice("y", "ash"))
        self.edit(choice("z", "oak", TWO, action="replace", targets=["x", "y"]))
        self.assertEqual(self.get()["reason"], "conflict")
        actions = choice("all", "birch", THREE, action="replace", targets="prior")
        _, _, op, _ = self.review(actions)
        with store.locked("desk") as handles:
            plan, _ = memory_cli.preview(store.current(*handles), handles[2], self.path, op)
        notices = [r for r in memory_cli.review_lines(plan) if "replace_all_prior" in r]
        self.assertEqual([r["replace_all_prior"] for r in notices], ["all"])
        self.assertIn("late arrivals", notices[0]["scope"])

    def test_transient_indexes_preserve_duplicate_and_revocation_rules(self):
        save, decision, grant = sample()
        self.edit([save, save, decision, grant, dict(grant, features=grant["features"][::-1])])
        self.assertEqual(len(self.state()["grants"]), 1)
        self.assertEqual(len(self.state()["sources"]), 1)
        with self.assertRaises(ValueError):
            self.edit([dict(save, id="alias")])
        self.edit([grant, dict(op="stop", source="note"), grant])
        self.assertEqual(self.get()["value"], "cedar")
        with self.assertRaises(ValueError):
            self.edit([dict(op="erase", source="note"), dict(save, id="alias")])
        self.assertEqual(self.get()["value"], "cedar")

    def test_review_keeps_original_snapshot_immutable(self):
        self.edit(sample() + choice("separate", "birch", item="roof"))
        self.edit(choice("to-remove", "glass", item="window"))
        actions = sample("memory-change") + [
            dict(op="stop", source="note", copies=["separate"]),
            dict(op="erase", source="to-remove"),
        ]
        Path(self.path).write_bytes(data.encode(actions))
        with store.locked("desk") as handles:
            old = store.current(*handles)
            original = data.encode(old)
            plan, _ = memory_cli.preview(old, handles[2], self.path, "review")
        self.assertEqual(data.encode(plan["before"]), original)
        self.assertNotEqual(data.encode(plan["after"]), original)
        self.assertEqual(plan["before"]["decisions"]["gate-one"]["ends"], [])
        self.assertTrue(plan["after"]["decisions"]["gate-one"]["ends"])

    def test_last_erasure_never_promotes_targeted_correction(self):
        # Distinct items let every order share the same clock and commit sequence.
        proposals, corrections, deletions = [], [], []
        for item, order in (("path", ("first", "other")), ("shed", ("other", "first")),
                            ("rail", ("both",))):
            left, right = item + "-first", item + "-other"
            proposals += choice(left, "elm", item=item) + choice(right, "fir", item=item)
            corrections += choice(item + "-proposal", "oak", TWO, item=item,
                                  action="replace", targets=[left, right])
            for suffix in order:
                if suffix == "both":
                    deletions.append(dict(op="erase", source=left, copies=[right]))
                else:
                    deletions.append(dict(op="erase", source=item + "-" + suffix))
        for save, decision in zip(proposals[::3], proposals[1::3], strict=True):
            save["quote"] = f"{save['id']} = {decision['value']}"
            save["record"]["parts"] = [save["quote"]]
        self.edit(proposals)
        self.edit(corrections)
        for action in deletions:
            self.edit([action])
        state = self.state()
        for item in ("path", "shed", "rail"):
            for options in ({}, {"known_by": 2, "at": TWO}):
                with self.assertRaises(ValueError):
                    query(state, "garden", "reader", "planning", "memory_state",
                          dict(project="garden", items=[item], **options), utc(NOW))
            for suffix in ("-first", "-other"):
                self.assertNotIn((item + suffix).encode(), self.live.read_bytes())
        self.assertEqual(len(state["disputes"]), 3)
        self.assertFalse(state["holds"])

    def test_item_hold_survives_absence_and_requires_explicit_resolution(self):
        self.edit(choice("north", "spruce") + choice("south", "cherry"))
        self.edit([dict(op="erase", source="north"), dict(op="erase", source="south")])
        for token in (b'"gate"', b'"garden"', b"north", b"south", b"spruce", b"cherry"):
            self.assertNotIn(token, self.live.read_bytes())
        self.assertFalse(self.state()["decisions"])
        with self.assertRaises(ValueError):
            self.edit(choice("wrong", "elm", TWO, action="resolve", targets=[], item="fence"))
        with self.assertRaises(ValueError):
            self.edit(choice("missing", "elm", TWO, action="resolve"))
        self.edit(choice("fresh", "elm", TWO, action="resolve", targets=[]))
        self.assertEqual(self.get()["value"], "elm")
        with self.assertRaises(ValueError):
            self.edit(choice("again", "pine", THREE, action="resolve", targets=[]))
        self.edit([dict(op="erase", source="fresh")])
        self.edit(choice("later", "beech", THREE))
        self.assertEqual(self.get()["value"], "beech")

    def test_new_approval_cannot_bypass_empty_hold(self):
        self.edit(choice("one", "ash", until=TWO) + choice("two", "elm", until=TWO))
        self.edit([dict(op="erase", source="two", copies=["one"])])
        self.edit(choice("three", "fir", TWO))
        with self.assertRaises(ValueError):
            self.get()
        with self.assertRaises(ValueError):
            self.edit(choice("skip", "oak", THREE, action="resolve", targets=[]))
        self.edit(choice("decide", "oak", THREE, action="resolve", targets=["three"]))
        self.assertEqual(self.get()["value"], "oak")
        for options in (dict(at=TWO), dict(known_by=3)):
            with self.assertRaises(ValueError):
                self.get(**options)

    def test_empty_hold_full_replacement_is_strict_and_item_local(self):
        self.edit(choice("north", "birch") + choice("south", "ash"))
        self.edit([dict(op="erase", source="north", copies=["south"])])
        self.edit(choice("parallel", "maple", ONE, action="replace", targets="prior"))
        with self.assertRaises(ValueError):
            self.get()
        self.edit(choice("next", "fir", TWO, action="replace", targets="prior"))
        self.assertEqual(self.get()["value"], "fir")
        self.edit(choice("delayed", "gum", ONE))
        self.assertEqual(self.get()["value"], "fir")
        with self.assertRaises(ValueError):
            self.get(at=ONE)
        self.edit(choice("peer", "oak", TWO))
        self.assertEqual(self.get()["reason"], "conflict")

    def test_earlier_resolution_before_or_between_deletions(self):
        self.edit(choice("alpha", "elm") + choice("beta", "ash"))
        self.edit(choice("bid", "oak", TWO, action="replace", targets=["alpha", "beta"]))
        self.edit([dict(op="erase", source="alpha")])
        self.edit(choice("chosen", "fir", THREE, action="resolve", targets=["beta", "bid"]))
        self.edit([dict(op="erase", source="beta")])
        self.assertEqual(self.get()["value"], "fir")
        self.assertEqual(self.get(known_by=4)["value"], "fir")
        for opts in (dict(known_by=2), dict(known_by=3), dict(at=TWO)):
            with self.assertRaises(ValueError):
                self.get(**opts)

    def test_settled_before_erasing_every_rival(self):
        self.edit(choice("first", "fir") + choice("second", "oak"))
        self.edit(choice("winner", "pine", TWO, action="resolve", targets=["first", "second"]))
        self.edit([dict(op="erase", source="first", copies=["second"])])
        self.assertEqual(self.get()["value"], "pine")
        self.assertEqual(self.get(known_by=2)["value"], "pine")
        self.edit(choice("report", "cedar", ONE))
        self.assertEqual(self.get()["reason"], "conflict")
        with self.assertRaises(ValueError):
            self.get(at=ONE)
        self.edit([dict(op="erase", source="report")])
        with self.assertRaises(ValueError):
            self.get()
        self.assertEqual(self.get(known_by=3)["value"], "pine")

    def test_dispute_hold_has_both_lower_bounds(self):
        self.edit(choice("prior", "beech", ONE, until=TWO))
        self.edit(choice("signed", "elm", TWO))
        self.edit(choice("future", "oak", THREE, action="replace", targets=["signed"]))
        self.edit(choice("late", "ash", TWO, until=THREE))
        self.edit([dict(op="erase", source="signed", copies=["late"])])
        self.assertEqual(self.get(at=ONE)["value"], "beech")
        self.assertEqual(self.get(known_by=3)["value"], "oak")
        with self.assertRaises(ValueError):
            self.get(known_by=4)
        with self.assertRaises(ValueError):
            self.get()

    def test_conflict_diff_compares_visible_value_sets_on_both_axes(self):
        self.edit(choice("alpha", "pine") + choice("beta", "maple"))
        self.edit(choice("extra", "ash", TWO))
        for delta in (self.diff("effective", ONE, TWO, 2), self.diff("known", 1, 2, TWO)):
            self.assertEqual(delta["change"], "changed")
            self.assertEqual(delta["before"]["reason"], "conflict")
            self.assertEqual(delta["after"]["reason"], "conflict")

    def test_dispute_additional_same_value_evidence(self):
        self.edit(choice("alpha", "pine") + choice("beta", "maple"))
        self.edit(choice("more", "pine", TWO))
        for delta in (self.diff("effective", ONE, TWO, 2), self.diff("known", 1, 2, TWO)):
            self.assertEqual(delta["change"], "evidence")
        self.assertEqual(self.diff("effective", TWO, THREE, 1)["change"], "unchanged")

    def test_declared_deadline_discloses_no_private_end(self):
        self.edit(choice("first", "ash", until=THREE))
        original = self.get(at=ONE)
        self.edit(choice("private", "elm", TWO, action="replace", targets=["first"])[:2])
        self.assertEqual(self.get(at=ONE), original)
        self.assertEqual(original["sources"][0]["until"], utc(THREE))
        self.assertNotIn(utc(TWO), json.dumps(original))
        with self.assertRaises(ValueError):
            self.get(at=TWO)

    def test_owner_review_and_late_arrival_after_empty_resolution(self):
        self.edit(choice("lead", "cedar") + choice("alternate", "elm"))
        erase = [dict(op="erase", source="lead", copies=["alternate"])]
        _, _, op, _ = self.review(erase)
        with store.locked("desk") as handles:
            plan, _ = memory_cli.preview(store.current(*handles), handles[2], self.path, op)
        after, = plan["after_now"]
        self.assertEqual((after["reason"], after["suppressed"], after["candidates"]),
                         ("conflict", True, []))
        self.edit(erase)
        self.edit(choice("chosen", "fir", THREE, action="resolve", targets=[]))
        self.assertEqual(self.get()["value"], "fir")
        self.edit(choice("unknown", "oak", TWO))
        self.assertEqual(self.get()["reason"], "conflict")
        self.assertEqual(self.get(known_by=3)["value"], "fir")
        with self.assertRaises(ValueError):
            self.get(at=TWO)
        self.edit([dict(op="erase", source="unknown")])
        with self.assertRaises(ValueError):
            self.get()
        self.assertEqual(self.get(known_by=3)["value"], "fir")

    def test_same_reason_different_expired_values_is_changed(self):
        self.edit(choice("earlier", "ash", until=TWO))
        self.edit(choice("later", "elm", "2024-03-05T10:00:00Z", until=THREE))
        for result in (self.diff("effective", TWO, THREE, 2),
                       self.diff("known", 1, 2, THREE)):
            for side, value in (("before", "ash"), ("after", "elm")):
                self.assertIsNone(result[side]["value"])
                self.assertEqual(result[side]["reason"], "expired")
                self.assertEqual(result[side]["sources"][0]["value"], value)
            self.assertEqual(result["change"], "changed")

    def test_correction_before_erasure_can_remove_overlap(self):
        self.edit(choice("first", "elm") + choice("second", "ash", TWO))
        fix = choice("corrected", "elm", TWO, action="replace", targets=["second"])
        self.edit(fix + [dict(op="erase", source="first")])
        self.assertEqual(self.get()["value"], "elm")
        with self.assertRaises(ValueError):
            self.get(known_by=1)

    def test_erasure_before_correction_preserves_anonymous_hold(self):
        self.edit(choice("first", "elm") + choice("second", "ash", TWO))
        fix = choice("corrected", "elm", TWO, action="replace", targets=["second"])
        self.edit([dict(op="erase", source="first")] + fix)
        for cutoff in (1, 2):
            with self.assertRaises(ValueError):
                self.get(known_by=cutoff)
        self.edit(choice("explicit", "fir", THREE, action="resolve", targets=["corrected"]))
        self.assertEqual(self.get()["value"], "fir")
