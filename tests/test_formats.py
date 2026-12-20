"""Synthetic export fixtures for the two text adapters."""

import unittest
from copy import deepcopy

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

    def test_invalid_edges(self):
        for changes in ({"children": []}, {"children": ["a~/b", "a~/b"]},
                        {"id": "mistake"}, {"parent": "missing"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                doc = chatgpt()
                doc["mapping"]["root"].update(changes)
                list(messages("chatgpt", [doc]))
