"""Synthetic export fixtures for the two text adapters."""

import hashlib
import json
import unittest
from copy import deepcopy

from personal_mcp import data
from personal_mcp.formats import messages


def chatgpt(**fields):
    msg = {"id": "entry", "author": {"role": "user"},
           "content": {"content_type": "text", "parts": ["line"]}, **fields}
    return {"id": "thread", "current_node": "a~/b", "mapping": {
        "root": {"message": None, "children": ["a~/b"]},
        "a~/b": {"parent": "root", "message": msg},
    }}


def claude(**fields):
    return {"uuid": "thread", "chat_messages": [
        {"uuid": "entry", "sender": "human", "text": "line", **fields}
    ]}


class Formats(unittest.TestCase):
    def test_mapping_keys_are_not_message_ids(self):
        parts = ["  \u00e9\r\n", "", "e\u0301\t "]
        doc = chatgpt(content={"content_type": "text", "parts": parts}, create_time=0.25)
        doc["mapping"]["root"]["children"].append("other")
        doc["mapping"]["other"] = {"parent": "root", "message": {
            "id": "reply", "author": {"role": "assistant"},
            "content": {"content_type": "text", "parts": ["alternative"]}}}
        source = deepcopy(doc)
        root, first, last = messages("chatgpt", [doc])
        self.assertEqual(root, ("/0/mapping/root/message", None, "structural"))
        self.assertEqual(first, ("/0/mapping/a~0~1b/message", {
            "product": "chatgpt", "thread_id": "thread", "message_id": "entry",
            "role": "user", "confidence": "label_only", "parts": parts,
            "created_at": 0.25, "updated_at": None, "attachments": [],
            "node_id": "a~/b", "parent_id": "root", "current_node": "a~/b",
        }, "accepted"))
        self.assertEqual(last[1]["node_id"], "other")
        self.assertEqual(last[1]["current_node"], "a~/b")
        self.assertEqual(doc, source)

    def test_legacy_and_block_text_without_guessing_a_separator(self):
        stamp = "2031-06-01T02:03:04.000125+05:30"
        blocks = [{"type": "text", "text": s} for s in ("li", "ne")]
        doc = claude(content=blocks, created_at=stamp, parent_message_uuid="prior")
        doc["chat_messages"].extend([
            {"uuid": "prior", "sender": "assistant", "content": blocks},
            {"uuid": "legacy", "sender": "human", "text": "line"}])
        first, second, third = messages("claude", [doc])
        self.assertEqual(first, ("/0/chat_messages/0", {
            "product": "claude", "thread_id": "thread", "message_id": "entry",
            "role": "human", "confidence": "label_only", "parts": ["li", "ne"],
            "created_at": stamp, "updated_at": None, "attachments": [],
            "parent_id": "prior",
        }, "accepted"))
        self.assertEqual(second[1]["parts"], ["li", "ne"])
        self.assertIsNone(second[1]["parent_id"])
        self.assertEqual(third[1]["parts"], ["line"])

    def test_claude_empty_fields_round_trip_to_source(self):
        blocks = [{"type": "text", "text": s} for s in ("  Fold\r\n", "", "e\u0301\t")]
        thread = claude(text="", content=blocks)
        thread["chat_messages"].append({
            "uuid": "reply", "sender": "assistant", "text": "\tDone.\n", "content": [],
        })
        source = [{"uuid": "empty", "chat_messages": []}, thread]
        raw = json.dumps(source, indent=2).encode()
        state = {"versions": {}, "retired": {}}
        items = data.ingest(state, "claude", raw, 0)["items"]
        self.assertEqual([i["status"] for i in items], ["accepted", "accepted"])
        replay = data.ingest(state, "claude", raw, 0)["items"]
        self.assertEqual([i["status"] for i in replay], ["duplicate", "duplicate"])
        records = data.selected(state, [i["version"] for i in items])
        for index, record in enumerate(records):
            self.assertEqual(len(record["sources"]), 1)
            self.assertEqual(record["source_sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(record["pointer"], f"/1/chat_messages/{index}")
            _, row, field, pos = record["pointer"].split("/")
            origin = source[int(row)]
            msg = origin[field][int(pos)]
            self.assertEqual(record["thread_id"], origin["uuid"])
            self.assertEqual(record["message_id"], msg["uuid"])
            self.assertEqual(record["role"], msg["sender"])
            expected = [b["text"] for b in msg["content"]] if index == 0 else [msg["text"]]
            self.assertEqual(record["parts"], expected)

    def test_claude_empty_fields_do_not_bypass_holds(self):
        block = {"type": "text", "text": "line"}
        for text, content in (("", [block]), ("line", [])):
            for fields, reason in [
                ({"metadata": {"hidden": True}}, "restricted"),
                ({"truncated": True}, "restricted"),
                ({"role": "assistant"}, "ambiguous_role"),
                ({"files": [{}]}, "unsupported_attachment"),
                ({"body": "extra"}, "unsupported_content"),
            ]:
                with self.subTest(text=text, fields=fields):
                    doc = claude(text=text, content=content, **fields)
                    item, = messages("claude", [doc])
                    self.assertEqual(item[1:], (None, reason))
        for text, content, reason in [
            (" ", [block], "conflicting_text"),
            ("line\n", [block], "conflicting_text"),
            ("line", [dict(block, text="")] * 2, "conflicting_text"),
            ("", [], "missing_text"),
            ("", [dict(block, text="")], "missing_text"),
            ("", [block, dict(block, flags=["hidden"])], "unsupported_content"),
            ("", [block, {"type": "tool_use"}], "unsupported_content"),
        ]:
            with self.subTest(text=text, content=content):
                item, = messages("claude", [claude(text=text, content=content)])
                self.assertEqual(item[1:], (None, reason))

    def test_reference_fields_only(self):
        ref = {"id": "ref", "name": "../note", "mimeType": "text/plain"}
        doc = chatgpt(metadata={"attachments": [dict(ref, url="https://invalid.example")]})
        _, item = messages("chatgpt", [doc])
        self.assertEqual(item[1]["attachments"], [ref])
        doc = claude(attachments=[{"file_name": "one", "extracted_content": "secret"}],
                     files=[{"file_name": "two", "file_uuid": "ref"}])
        item, = messages("claude", [doc])
        self.assertEqual(item[1]["attachments"], [
            {"file_name": "one"}, {"file_name": "two", "file_uuid": "ref"}])

    def test_no_partial_or_restricted_messages(self):
        for product, doc in [
            ("chatgpt", chatgpt(role="tool")), ("claude", claude(role="assistant")),
            ("chatgpt", chatgpt(id=None)), ("chatgpt", chatgpt(author={})),
            ("chatgpt", chatgpt(author=None)),
            ("chatgpt", chatgpt(author={"role": "user", "metadata": {"hidden": True}})),
            ("chatgpt", chatgpt(author={"role": "system"})),
            ("chatgpt", chatgpt(author={"role": "tool"})),
            ("chatgpt", chatgpt(recipient="function")),
            ("chatgpt", chatgpt(metadata={"is_visually_hidden_from_conversation": True})),
            ("chatgpt", chatgpt(content={"content_type": "text", "parts": ["line", {}]})),
            ("claude", claude(sender="user")), ("claude", claude(uuid=" ")),
            ("claude", claude(metadata={"files": [{"name": "secret"}]})),
            ("claude", claude(truncated=True)), ("claude", claude(attachments=[{}])),
            ("claude", claude(content=[{"type": "text", "text": "Line"}])),
            ("claude", claude(content=[{"type": "text", "text": "line"},
                                        {"type": "thinking", "thinking": "secret"}])),
            ("claude", claude(content=[{"type": "tool_result"}])),
            ("claude", claude(content=[{"type": "text", "text": "line", "flags": ["injected"]}])),
        ]:
            with self.subTest(product=product, doc=doc):
                _, record, reason = list(messages(product, [doc]))[-1]
                self.assertIsNone(record)
                self.assertNotIn(reason, ("accepted", "structural", ""))
                self.assertNotIn("secret", reason)

    def test_corrupt_structure_invalidates_the_whole_input(self):
        for product, doc in [
            ("chatgpt", chatgpt() | {"conversation_id": "other"}),
            ("chatgpt", chatgpt() | {"current_node": "gone"}),
            ("chatgpt", chatgpt() | {"mapping": {"root": {}}}),
            ("chatgpt", chatgpt() | {"mapping": {"a": {"parent": "b", "message": None},
                                                  "b": {"parent": "a", "message": None}},
                                      "current_node": "a"}),
            ("chatgpt", chatgpt(content={"content_type": "text", "parts": False})),
            ("chatgpt", chatgpt(create_time=True)),
            ("claude", claude(created_at="invalid")),
            ("claude", claude(parent_message_uuid="entry")),
            ("claude", claude(content={})), ("claude", claude(text=42)),
            ("claude", claude(text=None, content=[{"type": "text", "text": "line"}])),
            ("claude", claude(content=None)),
            ("claude", chatgpt()), ("chatgpt", claude()),
        ]:
            with self.subTest(product=product, doc=doc), self.assertRaises(ValueError):
                list(messages(product, [chatgpt() if product == "chatgpt" else claude(), doc]))

    def test_unknowns_stay_unknown(self):
        doc = chatgpt()
        doc["conversation_id"] = doc.pop("id")
        del doc["current_node"]
        doc["update_time"] = 1720000000
        _, item = messages("chatgpt", [doc])
        self.assertEqual(item[1]["thread_id"], "thread")
        for key in ("created_at", "updated_at", "current_node"):
            self.assertIsNone(item[1][key])
        del doc["conversation_id"]
        _, item = messages("chatgpt", [doc])
        self.assertEqual(item[1:], (None, "missing_id"))

        stamp = "2032-03-15T08:22:01"
        marker = "00000000-0000-4000-8000-000000000000"
        item, = messages("claude", [claude(created_at=stamp, parent_message_uuid=marker)])
        self.assertEqual(item[1]["created_at"], stamp)
        self.assertEqual(item[1]["parent_id"], marker)

    def test_visibility_and_incomplete_output(self):
        for product, doc in [("claude", claude()), ("chatgpt", chatgpt())]:
            doc["metadata"] = {"hidden": True}
            self.assertEqual(list(messages(product, [doc]))[-1][1:], (None, "restricted"))
        doc = chatgpt()
        doc["mapping"]["a~/b"]["metadata"] = {"is_visually_hidden_from_conversation": True}
        for product, sample in [
            ("chatgpt", doc),
            ("chatgpt", chatgpt(status="in_progress")),
            ("chatgpt", chatgpt(metadata={"finish_details": {"type": "length"}})),
            ("claude", claude(stop_reason="max_tokens")),
            ("claude", claude(files=[{"file_name": "note", "truncated": True}])),
        ]:
            with self.subTest(product=product, sample=sample):
                self.assertIsNone(list(messages(product, [sample]))[-1][1])
        item, = messages("claude", [claude(text="Wait...")])
        self.assertEqual(item[1]["parts"], ["Wait..."])

    def test_invalid_edges(self):
        for changes in ({"children": []}, {"children": ["a~/b", "a~/b"]},
                        {"id": "mistake"}, {"parent": "missing"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                doc = chatgpt()
                doc["mapping"]["root"].update(changes)
                list(messages("chatgpt", [doc]))
