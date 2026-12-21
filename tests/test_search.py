"""Fictional conversation searches through the installed server and its local index."""

import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

from mcp import types
from mcp.shared.message import SessionMessage

from personal_mcp import data, lexical, search, server

if __package__:
    from . import test_cli, test_data
else:
    import test_cli, test_data


class SearchTests(unittest.TestCase):
    server = test_cli.CliTests.server
    rejected = test_cli.CliTests.rejected
    check_redaction = test_data.DataTests.check_redaction
    data = test_data.DataTests.data
    ingest = test_data.DataTests.ingest
    accept = test_data.DataTests.accept

    def setUp(self):
        test_data.DataTests.setUp(self)
        self.allow = self.root / "selection.json"
        self.first = self.accept("Copper chime and Brass bell.")
        self.second = self.accept("Replace the bell. Keep the pendulum.")
        self.third = self.accept("Withdraw the replacement.")
        self.hidden = self.accept(test_data.PRIVATE)
        self.policy = dict(
            format=search.FORMAT, scope="mill", coverage="complete",
            store_sha256=data.digest(self.store.read_bytes()),
            aliases=[["gong", "chime"], ["toll", "gong"]],
            versions={
                self.first: dict(project="Tower", owner_verified=True,
                                 links=[self.hidden, self.second]),
                self.second: dict(project="Tower", links=[self.third]),
                self.third: dict(project="Clock"),
            },
        )
        self.save()

    def save(self):
        self.allow.write_bytes(data.encode(self.policy))
        self.reviewed = data.digest(self.allow.read_bytes())
        self.args = ["--project", "mill", "--store", str(self.store), "--allow",
                     str(self.allow), "--reviewed", self.reviewed]

    def open(self):
        return search.Search("mill", str(self.store), str(self.allow), self.reviewed)

    def test_wire_and_mode_separation(self):
        for protocol in (test_cli.LEGACY, test_cli.CURRENT):
            with self.server(self.args, title="Star desk", protocol=protocol) as wire:
                tools = wire.request("tools/list")["tools"]
                self.assertCountEqual([t["name"] for t in tools],
                                      ["search_records", "read_version", "read_skill"])
                self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools))
                for name in test_cli.SKILLS:
                    self.assertEqual(wire.call("read_skill", name=name)["name"], name)
                result = wire.call("search_records", query="GONG")
                self.assertEqual(result["coverage"], "complete")
                first, second = result["hits"]
                self.assertEqual(first["version"], self.first)
                self.assertEqual(first["text"], "Copper chime and Brass bell.")
                self.assertTrue(first["owner_verified"])
                self.assertEqual(second["version"], self.second)
                self.assertTrue(second["linked"])
                self.assertFalse(second["owner_verified"])
                self.assertNotIn(self.hidden, json.dumps(result))
                self.assertNotIn(test_data.PRIVATE, json.dumps(result))
                full = wire.call("read_version", version=first["version"])
                self.assertEqual(full["message"], "bell")
                self.assertEqual(full["text"], first["text"])
                self.assertEqual(full["pointer"], "/0/chat_messages/0")
                self.assertEqual(full["source_sha256"], data.digest(json.dumps(
                    [test_data.thread(full["text"])], ensure_ascii=False).encode()))
                wire.denied("read_record", id="brief", project="paper")
                wire.denied("list_context")
                for key in (self.hidden, "0"*64, "../fold.md", "file:///tmp", self.first+"\n"):
                    wire.denied("read_version", version=key)
                for extra in ({"path": "fold.md"}, {"owner_only": 1}, {"owner_only": None},
                              {"mode": "any"}, {"role": "author"}, {"product": "vendor"},
                              {"since": "2027-04-01"}, {"since": "2027-04-01T03:00:00+01:60"},
                              {"until": True}, {"query": "a " * 33},
                              {"query": "x" * 2049}, {"query": ""}, {"thread": []}):
                    wire.denied("search_records", **{"query": "bell", **extra})
                for extra in ({"start": -1}, {"start": True}, {"length": 0}, {"length": 65537},
                              {"start": 300}, {"path": "fold.md"}):
                    wire.denied("read_version", version=self.first, **extra)
        self.rejected(*self.args, "--file", "brief=fold.md")
        self.rejected(*test_cli.DEFAULT, "--reviewed", self.reviewed)
        self.rejected(*self.args[:-2])
        self.rejected(*self.args[:-1], "0"*64)
        self.rejected(*self.args, "--allow", self.allow)
        self.rejected("--project", "other", *self.args[2:])

    def test_filters_and_aliases_before_links(self):
        index = self.open()
        def hits(query="chime", **kwargs):
            return [r["version"] for r in index.call(
                "search_records", dict(query=query, **kwargs))["hits"]]

        self.assertEqual(hits("toll"), [])
        self.assertEqual(hits("gong", aliases=False), [])
        self.assertEqual(hits("gong", links=False), [self.first])
        self.assertEqual(hits("gong", owner_only=True), [self.first])
        self.assertEqual(hits("gong", mode="literal"), [])
        self.assertEqual(hits("GONGS"), [])
        self.assertEqual(hits("bell", project="Clock"), [])
        self.assertEqual(hits("bell", thread="other"), [])
        self.assertEqual(hits(role="user"), [])
        self.assertEqual(hits(product="chatgpt"), [])
        self.assertEqual(hits(unknown_time=True), [])
        self.assertEqual(hits(until="2026-03-14T12:20:00Z"), [])
        self.assertEqual(hits(since="2026-03-14T21:20:00+09:00", project="Tower",
                              product="claude", role="human", thread="mill"),
                         [self.first, self.second])
        self.assertCountEqual(hits("bell", mode="wide", links=False), [self.first, self.second])
        self.assertEqual(hits("replacement", owner_only=True), [])
        result = index.call("search_records", dict(query="replacement", owner_only=True,
                                                   project="Clock"))
        self.assertIn("owner_verification_missing", result["warnings"])
        self.assertEqual(len(index.scopes), 4)
        self.assertNotIn(self.hidden, index.rows)
        self.assertNotIn(self.hidden, index.index.bodies)

    def test_unknown_time_and_coverage(self):
        doc = test_data.thread("Clock dial", "untimed")
        doc["chat_messages"][0]["created_at"] = "2027-04-01T00:30:00"
        key = self.ingest(doc)[0]["version"]
        self.policy["versions"][key] = {}
        self.policy.update(store_sha256=data.digest(self.store.read_bytes()), coverage="partial")
        self.save()
        ix = self.open()
        result = ix.call("search_records", dict(query="dial", since="2027-04-01T00:00:00Z"))
        self.assertEqual(result, {"coverage": "partial", "hits": [],
                                  "warnings": ["unknown_time_excluded"]})
        row, = ix.call("search_records", dict(query="dial", unknown_time=True))["hits"]
        self.assertIsNone(row["created"])
        self.assertFalse(row["owner_verified"])
        self.policy["coverage"] = "unsynced"
        self.save()
        for tool, args in [("search_records", dict(query="dial")),
                           ("read_version", dict(version=self.first))]:
            self.assertEqual(self.open().call(tool, args),
                             {"coverage": "unsynced", "status": "restart_after_sync"})

    def test_literal_crosses_windows_and_read_is_bounded(self):
        doc = test_data.branch()
        parts = ["x"*440 + "A"*70, "B"*90 + "\r\n", "\u2605"*27000, " last stanza"]
        msg = doc["mapping"]["tip"]["message"]
        msg["content"]["parts"] = parts
        msg["create_time"] = 0
        key = self.ingest(doc, product="chatgpt")[1]["version"]
        self.policy["versions"][key] = {}
        self.policy.update(store_sha256=data.digest(self.store.read_bytes()))
        self.save()
        raw = "".join(parts)
        with self.server(self.args) as wire:
            hit, = wire.call("search_records", query="\uff41"*70+"b"*90, mode="literal")["hits"]
            self.assertEqual(hit["version"], key)
            self.assertEqual(hit["created"], "1970-01-01T00:00:00+00:00")
            self.assertEqual(hit["text"], raw[440:680])
            hit, = wire.call("search_records", query="stanza")["hits"]
            self.assertEqual(hit["text"], raw[-240:])
            self.assertEqual(hit["start"], len(raw)-240)
            start, recovered = 0, ""
            while start is not None:
                piece = wire.call("read_version", version=key, start=start, length=65536)
                self.assertLessEqual(len(data.encode(piece)), 65536)
                self.assertEqual(sum(map(len, parts[:piece["part"]])) + piece["offset"], start)
                recovered += piece["text"]
                start = piece["next"]
            self.assertEqual(raw, recovered)

    def test_duplicate_observation_requires_explicit_source(self):
        more = test_data.thread("Separate entry", "other")
        item = self.ingest(more, test_data.thread("Copper chime and Brass bell."))[1]
        self.assertEqual(item["version"], self.first)
        self.policy.update(store_sha256=data.digest(self.store.read_bytes()))
        self.save()
        with self.assertRaises(ValueError):
            self.open()
        sources = data.load(self.store.read_bytes())["versions"][self.first]["sources"]
        source = next(k for k, v in sources.items() if v["pointer"].startswith("/1/"))
        self.policy["versions"][self.first]["source"] = source
        self.save()
        ix = self.open()
        self.assertEqual(len(ix.call("search_records", dict(query="chime", links=False))["hits"]), 1)
        self.assertEqual(ix.call("read_version", dict(version=self.first))["pointer"],
                         "/1/chat_messages/0")

    def test_unapproved_changes_do_not_influence_rebuilt_index(self):
        ix = self.open()
        args = dict(query="bell chime", mode="wide")
        before = ix.call("search_records", args)
        self.assertNotIn(self.hidden, ix.rows[self.first].links)
        more = self.ingest(test_data.thread("bell chime " * 100, "hidden"))[0]["version"]
        with self.assertRaises(search.Outdated):
            ix.call("search_records", args)
        with self.assertRaises(ValueError):
            self.open()
        self.policy["store_sha256"] = data.digest(self.store.read_bytes())
        self.save()
        fresh = self.open()
        self.assertEqual(fresh.call("search_records", args), before)
        self.assertNotIn(more, fresh.index.texts)
        with self.assertRaises(ValueError):
            fresh.call("read_version", dict(version=more))
        self.policy["versions"][more] = {"project": "New"}
        self.save()
        hit, = self.open().call("search_records", dict(query="bell", project="New"))["hits"]
        self.assertEqual(hit["version"], more)

    def test_project_and_time_conflicts_stay_separate(self):
        docs = [test_data.thread("Choose silver.", f"other-{i}") for i in range(6)]
        docs[0]["chat_messages"][0]["text"] = "Choose gold."
        items = self.ingest(*docs)
        for entry in items:
            self.policy["versions"][entry["version"]] = {"project": "Metal"}
        self.policy["store_sha256"] = data.digest(self.store.read_bytes())
        self.save()
        ix = self.open()
        hits = ix.call("search_records", dict(query="choose", project="Metal", mode="wide"))["hits"]
        self.assertEqual(len(hits), 5)
        self.assertEqual(len({h["version"] for h in hits}), 5)
        self.assertEqual(len({h["created"] for h in hits}), 1)
        self.assertEqual({h["text"] for h in hits[:2]}, {"Choose silver.", "Choose gold."})
        for mode in ("literal", "ranked", "wide"):
            result = ix.call("search_records", dict(query="choose", project="Metal", mode=mode))
            self.assertIn("more_matches", result["warnings"])
            self.assertEqual({h["text"] for h in result["hits"]}, {"Choose silver.", "Choose gold."})
        scope, _ = next(iter(ix.scopes.values()))
        ranked = scope.search("choose")
        self.assertEqual(len(ranked), 6)
        self.assertEqual(ranked[-1][0], items[0]["version"])
        mixed = ix.call("search_records", dict(query="choose gold", project="Metal",
                                               mode="wide"))["hits"]
        self.assertEqual({h["text"] for h in mixed}, {"Choose silver.", "Choose gold."})
        for item in items:
            self.assertEqual(ix.call("read_version", dict(version=item["version"]))["project"],
                             "Metal")

    def test_assistant_cannot_be_verified_as_owner(self):
        doc = test_data.thread("A possible alternative.", "assistant")
        doc["chat_messages"][0]["sender"] = "assistant"
        key = self.ingest(doc)[0]["version"]
        self.policy["versions"][key] = {"owner_verified": True}
        self.policy["store_sha256"] = data.digest(self.store.read_bytes())
        self.save()
        with self.assertRaises(ValueError):
            self.open()

    def test_direct_match_edges_and_hidden_links(self):
        docs = [test_data.thread(t, f"rev-{i}") for i, t in enumerate([
            "coral 80 copies", "note " * 80 + "coral 90 copies", "Withdraw both.",
            "Ask before printing.", "Check stock.", "Delay.", "Wait."])]
        keys = [r["version"] for r in self.ingest(*docs)]
        grants = {k: {} for k in keys}
        grants[keys[0]]["links"] = [keys[1]]
        grants[keys[1]]["links"] = [keys[2]]
        grants[keys[2]]["links"] = [keys[3]]
        self.policy.update(versions=grants, store_sha256=data.digest(self.store.read_bytes()))
        self.save()
        result = self.open().call("search_records", dict(query="coral", mode="wide"))
        self.assertEqual({h["version"] for h in result["hits"]}, set(keys[:3]))
        self.assertIn("coral 90", next(h["text"] for h in result["hits"]
                                       if h["version"] == keys[1]))
        grants[keys[0]]["links"] = keys[1:]
        self.save()
        self.assertIn("more_matches", self.open().call(
            "search_records", dict(query="80"))["warnings"])
        grants[keys[0]]["links"] = [self.hidden]
        self.save()
        self.assertNotIn("warnings", self.open().call("search_records", dict(query="80")))

    def test_basic_and_extended_timestamp_round_trips(self):
        self.assertEqual(search.stamp("20270302T090000+0100"),
                         search.stamp("2027-03-02T08:00:00Z"))
        for value in ("2027-03-02T08:00:00." + "1" * 43 + "Z", -5e-324):
            time = search.stamp(value)
            self.assertEqual(search.stamp(time.isoformat()), time)
            self.open().call("search_records", {"query": "bell", "since": time.isoformat()})
        for value in ("20270302T0900.5Z", "20270302T090000-0000", "20270302T090000+0160"):
            self.assertIsNone(search.instant(value))

    def test_precise_bounds(self):
        docs = [test_data.thread("Quartz", f"day-{i}") for i in range(2)]
        for doc, digit in zip(docs, "19"):
            doc["chat_messages"][0]["created_at"] = f"2027-01-01T00:00:00.123456{digit}Z"
        ids = [item["version"] for item in self.ingest(*docs)]
        self.policy.update(versions={k: {} for k in ids},
                           store_sha256=data.digest(self.store.read_bytes()))
        self.save()
        ix = self.open()
        for bound, expected in zip(("until", "since"), ids):
            hit, = ix.call("search_records", {"query": "quartz",
                           bound: "2026-12-31T19:00:00.1234565-05:00"})["hits"]
            self.assertEqual(hit["version"], expected)
        self.assertLess(search.stamp(-0.0000001), search.stamp(0))
        self.assertEqual(search.stamp(0.1234567), search.stamp("1970-01-01T00:00:00.12345670Z"))

    def test_alias_does_not_hide_original_keywords(self):
        docs = [test_data.thread(t, f"desk-{i}") for i, t in enumerate([
            "white paper 1", "white paper 2", "white paper 3", "stock"])]
        ids = [item["version"] for item in self.ingest(*docs)]
        self.policy.update(versions={k: {} for k in ids}, aliases=[["stock", "paper"]],
                           store_sha256=data.digest(self.store.read_bytes()))
        self.save()
        hits = self.open().call("search_records", {"query": "white paper"})["hits"]
        self.assertEqual({h["version"] for h in hits[:3]}, set(ids[:3]))

    def test_invalid_selection(self):
        for changes in ({"versions": {}}, {"versions": {self.first: {"owner_verified": 1}}},
                        {"scope": "other"}, {"coverage": None}, {"versions": {"*": {}}},
                        {"versions": {self.first: {"links": ["fold.md"]}}},
                        {"versions": {self.first: {"owner": True}}},
                        {"store_sha256": "0"*64}, {"format": "v1"}, {"allow_all": True},
                        {"aliases": [["", "bell"]]}):
            raw = data.encode({**self.policy, **changes})
            with self.assertRaises(search.ERRORS):
                search.selection("mill", data.digest(raw), raw, self.store.read_bytes())
        duplicate = data.encode(self.policy).replace(b'{', b'{"scope":"mill",', 1)
        with self.assertRaises(ValueError):
            search.selection("mill", data.digest(duplicate), duplicate, self.store.read_bytes())

    def test_no_file_body_reads_after_start_and_invalidation_mid_search(self):
        ix = self.open()
        with patch.object(search, "read_file", side_effect=AssertionError):
            ix.call("search_records", dict(query="chime"))
            ix.call("read_version", dict(version=self.first))
        original = ix.passage
        def revoke(*args):
            self.allow.write_bytes(b"{}")
            return original(*args)
        with patch.object(ix, "passage", revoke), self.assertRaises(search.Outdated):
            ix.call("search_records", dict(query="chime"))
        self.assertFalse(ix.rows or ix.aliases or ix.index or ix.scopes)
        self.save()
        with self.assertRaises(search.Outdated):
            ix.call("read_version", dict(version=self.first))

    def test_send_guard(self):
        ix = self.open()
        sink = AsyncMock()
        output = server._SafeOutput(sink, ix)
        response = types.JSONRPCResponse(jsonrpc="2.0", id=12, result={
            "content": [{"type": "text", "text": "Copper chime"}]})
        self.allow.write_bytes(b"{}")
        asyncio.run(output.send(SessionMessage(response)))
        sent = sink.send.call_args.args[0].message.result
        self.assertTrue(sent["isError"])
        self.assertNotIn("Copper", str(sent))

    def test_file_identity_access_and_links(self):
        extra = self.root / "copy.json"
        for path in (self.allow, self.store):
            ix = self.open()
            os.link(path, extra)
            with self.assertRaises(search.Outdated):
                ix.check()
            extra.unlink()
            ix = self.open()
            path.rename(extra)
            path.symlink_to(extra)
            with self.assertRaises(search.Outdated):
                ix.check()
            with self.assertRaises(search.ERRORS):
                self.open()
            extra.replace(path)
            ix = self.open()
            extra.write_bytes(path.read_bytes())
            extra.replace(path)
            with self.assertRaises(search.Outdated):
                ix.check()
            ix = self.open()
            path.chmod(0)
            with self.assertRaises(search.Outdated):
                ix.check()
            path.chmod(0o600)

    def test_live_revocation_restart_and_retirement(self):
        with self.server(self.args) as wire:
            wire.call("search_records", query="bell")
            del self.policy["versions"][self.second]
            self.save()
            self.stale(wire)
        with self.server(self.args) as wire:
            hit, = wire.call("search_records", query="chime")["hits"]
            self.assertEqual(hit["version"], self.first)
            wire.denied("read_version", version=self.second)
            self.data("retire", self.store, "--select", self.first)
            self.stale(wire)
        self.rejected(*self.args)
        item, = self.ingest(test_data.thread("Copper chime and Brass bell."))
        self.assertEqual(item["reason"], "retired")
        self.policy["store_sha256"] = data.digest(self.store.read_bytes())
        self.save()
        self.rejected(*self.args)

    def stale(self, wire):
        for tool, args in [("search_records", dict(query="bell")),
                           ("read_version", dict(version=self.first))]:
            result = wire.request("tools/call", name=tool, arguments=args)
            self.assertTrue(result["isError"])
            self.assertEqual(result["content"], [{"type": "text", "text": search.OUTDATED}])


class RankingTests(unittest.TestCase):
    def test_filter_equivalence_and_duplicates(self):
        items = {"a": "bell", "b": "BELL", "c": "bell tower", "d": "other bell",
                 "e": "tower bell tower", "f": "tower", "g": "tower"}
        keys = list(items)[:4]
        subset = {k: items[k] for k in keys}
        a = lexical.Lexical(items).scope(keys)
        b = lexical.Lexical(subset).scope(keys)
        self.assertEqual(len(a.documents), 3)
        for query in ("bell tower", "tower", "other", "bell"):
            self.assertEqual(a.search(query), b.search(query))
        self.assertEqual(len(a.search("bell")), 4)

    def test_threshold_and_ties(self):
        rows = [(str(i), score, 0) for i, score in enumerate([10, 6, 6, 3, 1])]
        self.assertEqual(lexical.shortlist(rows), rows[:3])
        self.assertEqual(lexical.shortlist(rows[:1]+rows[-1:]), rows[:1])
        docs = {str(i): "First light" for i in range(80)}
        self.assertEqual([r[0] for r in lexical.Lexical(docs).scope(docs).search("light")],
                         list(docs)[:50])

    def test_evidence_across_turns_and_question_words(self):
        docs = {"a": "I was at the desk when you were there.",
                "b": "Coral room access requires a pass.",
                "c": "The Coral room opens at noon.",
                "d": "Close the Coral room at sunset."}
        scope = lexical.Lexical(docs).scope(docs)
        rows = lexical.shortlist(scope.search("When was the Coral room open?"))
        self.assertEqual({k for k, _, _ in rows}, {"b", "c", "d"})
        self.assertTrue(scope.search("when"))
        self.assertEqual(len(lexical.shortlist([("a", 10, 0), ("b", 3.5, 0)])), 2)

    def test_keywords_favor_a_complete_span_in_any_order(self):
        docs = {str(i): f"Notes about daylight {i}" for i in range(80)}
        docs["long"] = "daylight " + "wind " * 110 + "camp by daylight"
        docs["far"] = "camp " + "wind " * 110 + "daylight"
        scope = lexical.Lexical(docs).scope(docs)
        key, _, pos = scope.search("daylight camp")[0]
        self.assertEqual(key, "long")
        start = lexical.excerpt_start(docs[key], pos)
        self.assertIn("camp by daylight", docs[key][start:start+240])
        self.assertEqual(lexical.proximity("xyab", ("ab", "xy")), 2)
        self.assertIsNone(lexical.proximity("ab" + " " * 237 + "xy", ("ab", "xy")))
        self.assertIsNone(lexical.proximity("ab", ("ab", "xy")))

    def test_normalization_and_aliases(self):
        self.assertEqual(lexical.expand("gong", [["chime", "gong"]]), "gong chime")
        self.assertEqual(lexical.expand("gong", [["go", "run"]]), "gong")
        text = "quiet " * 250 + "Stra\u00dfe" + " red " * 80
        scope = lexical.Lexical({"a": text}).scope(["a"])
        self.assertEqual(scope.literal("STRASSE"), [("a", 1.0, text.index("Stra"))])
        self.assertIn("Stra", text[lexical.excerpt_start(text, scope.search("strasse")[0][2]):][:240])
