"""Read a limited set of conversation exports, without file or network access."""

import math
from collections import Counter
from collections.abc import Iterator
from datetime import datetime

Item = tuple[str, dict | None, str]


def _expect(value, kind):
    if not isinstance(value, kind):
        raise ValueError
    return value


def _identifier(value):
    if value is None or not _expect(value, str).strip():
        return None
    if len(value.encode("utf-8")) > 256:
        raise ValueError
    return value


def _check_cycles(parents):
    # Walk each edge once, including components outside the current branch.
    done = set()
    for node in parents:
        path = set()
        while node in parents and node not in done:
            if node in path:
                raise ValueError
            path.add(node)
            node = parents[node]
        done.update(path)


def _check_tree(mapping, current):
    if current is not None and _identifier(current) not in mapping:
        raise ValueError
    parents = {}
    children = {}
    for key, node in mapping.items():
        if not _identifier(key) or _expect(node, dict).get("id", key) != key:
            raise ValueError
        parent = node.get("parent")
        if parent is not None and _identifier(parent) not in mapping:
            raise ValueError
        parents[key] = parent
        if "children" in node:
            edges = _expect(node["children"], list)
            children[key] = {_identifier(child) for child in edges}
            if len(edges) != len(children[key]):
                raise ValueError
    for key, edges in children.items():
        if any(parents.get(child) != key for child in edges):
            raise ValueError
    for key, parent in parents.items():
        if parent in children and key not in children[parent]:
            raise ValueError
    _check_cycles(parents)


def _restricted(obj):
    # Restrictions on a container also apply to its contents.
    if _flagged(obj):
        return True
    metadata = obj.get("metadata")
    return metadata is not None and _flagged(_expect(metadata, dict))


def _flagged(obj):
    # Do not use another representation to bypass a visibility or tool flag.
    if obj.get("status") in ("in_progress", "incomplete", "interrupted", "cancelled",
                             "canceled", "failed", "truncated"):
        return True
    finish = obj.get("finish_details")
    if isinstance(finish, dict) and finish.get("type") in ("length", "max_tokens", "content_filter"):
        return True
    if obj.get("stop_reason") in ("max_tokens", "model_context_window_exceeded", "length"):
        return True
    flags = ("is_visually_hidden_from_conversation", "is_user_system_message",
             "hidden", "is_hidden", "truncated", "is_truncated", "is_deleted",
             "is_redacted", "is_injected", "is_injected_prompt")
    return any(obj.get(key, False) is not False for key in flags) or any(
        obj.get(key) for key in ("flags", "tool_calls", "tool_use", "tool_result",
                                 "thinking", "injected_prompt")
    )


def _references(obj, fields, keys):
    refs = []
    supported = True
    for field in fields:
        for entry in _expect(obj.get(field, []), list):
            _expect(entry, dict)
            if _restricted(entry):
                supported = False
            ref = {k: _expect(entry[k], str) for k in keys if entry.get(k) is not None}
            if not any(ref.get(k, "").strip() for k in keys[:2]):
                supported = False
            refs.append(ref)
    return refs if supported else None


def _record(pointer, reason, **record) -> Item:
    if not record["thread_id"] or not record["message_id"]:
        return pointer, None, "missing_id"
    if reason:
        return pointer, None, reason
    if record["attachments"] is None:
        return pointer, None, "unsupported_attachment"
    if not any(record["parts"]):
        return pointer, None, "missing_text"
    record["confidence"] = "label_only"
    return pointer, record, "accepted"


def _chatgpt(thread, index):
    ids = {_identifier(thread.get(k)) for k in ("conversation_id", "id")} - {None}
    if len(ids) > 1:
        raise ValueError
    thread_id = next(iter(ids), None)
    mapping = _expect(thread.get("mapping"), dict)
    current = thread.get("current_node")
    _check_tree(mapping, current)
    for key, node in mapping.items():
        escaped = key.replace("~", "~0").replace("/", "~1")
        pointer = f"/{index}/mapping/{escaped}/message"
        if "message" not in node:
            raise ValueError
        if node["message"] is None:
            yield pointer, None, "structural"
            continue
        msg = _expect(node["message"], dict)
        author = {} if msg.get("author") is None else _expect(msg["author"], dict)
        author_meta = _expect(author.get("metadata", {}), dict)
        role = author.get("role")
        meta = _expect(msg.get("metadata", {}), dict)
        content = _expect(msg.get("content", {}), dict)
        parts = _expect(content.get("parts", []), list)
        refs = _references(meta, ("attachments",), ("id", "name", "mimeType"))
        created, updated = msg.get("create_time"), msg.get("update_time")
        for stamp in (created, updated):
            if stamp is not None and not (
                type(stamp) is int or type(stamp) is float and math.isfinite(stamp)
            ):
                raise ValueError
        reason = None
        if role not in ("user", "assistant"):
            reason = "unknown_role"
        elif "role" in msg or "sender" in msg:
            reason = "ambiguous_role"
        elif (any(map(_restricted, (thread, node, msg, meta, author, author_meta, content)))
              or msg.get("recipient", "all") != "all"
              or msg.get("channel") not in (None, "final")):
            reason = "restricted"
        elif (content.get("content_type") != "text"
              or not all(isinstance(p, str) for p in parts)
              or set(content) - {"content_type", "parts"}
              or "text" in msg or "parts" in msg or "body" in msg
              or msg.get("attachments") or msg.get("files") or meta.get("files")):
            reason = "unsupported_content"
        yield _record(
            pointer, reason, product="chatgpt", thread_id=thread_id,
            message_id=_identifier(msg.get("id")), role=role, parts=parts,
            attachments=refs, created_at=created, updated_at=updated,
            parent_id=node.get("parent"), node_id=key, current_node=current,
        )


def _claude(thread, index):
    thread_id = _identifier(thread.get("uuid"))
    parents = {}
    messages = _expect(thread.get("chat_messages"), list)
    # Count all occurrences, including held messages and forward references.
    counts = Counter(_identifier(_expect(m, dict).get("uuid")) for m in messages)
    for i, msg in enumerate(messages):
        pointer = f"/{index}/chat_messages/{i}"
        message = _identifier(_expect(msg, dict).get("uuid"))
        parent = msg.get("parent_message_uuid")
        if parent is not None and not _identifier(parent):
            raise ValueError
        if message and parents.setdefault(message, parent) != parent:
            raise ValueError
        role = msg.get("sender")
        meta = _expect(msg.get("metadata", {}), dict)
        created, updated = msg.get("created_at"), msg.get("updated_at")
        for stamp in (created, updated):
            if stamp is not None:
                try:
                    datetime.fromisoformat(_expect(stamp, str))
                except ValueError:
                    raise ValueError from None
        refs = _references(msg, ("attachments", "files"), ("file_name", "file_uuid"))
        blocks = _expect(msg.get("content", []), list)
        text = _expect(msg["text"], str) if "text" in msg else None
        parts = []
        reason = None
        allowed = {"type", "text", "start_timestamp", "stop_timestamp", "citations", "flags"}
        for block in blocks:
            _expect(block, dict)
            if (block.get("type") != "text" or _restricted(block)
                    or set(block) - allowed or "text" not in block):
                reason = "unsupported_content"
            else:
                parts.append(_expect(block["text"], str))
        if role not in ("human", "assistant"):
            reason = "unknown_role"
        elif "role" in msg or "author" in msg:
            reason = "ambiguous_role"
        elif any(map(_restricted, (thread, msg, meta))):
            reason = "restricted"
        elif "parts" in msg or "body" in msg or meta.get("attachments") or meta.get("files"):
            reason = "unsupported_content"
        elif text is not None and not reason:
            # An empty array has no blocks. Even a blank text block is explicit.
            if not blocks:
                parts = [text]
            elif text != "" and text != "".join(parts):
                reason = "conflicting_text"
        yield _record(
            pointer, reason, product="claude", thread_id=thread_id, message_id=message,
            role=role, parts=parts, attachments=refs, created_at=created,
            updated_at=updated, parent_id=parent,
            **({"ambiguous_parent": True} if parent and counts[parent] > 1 else {}),
        )
    _check_cycles(parents)


def messages(product: str, document: object) -> Iterator[Item]:
    """Account for each node. Discard all results if iteration raises ValueError."""
    reader = {"chatgpt": _chatgpt, "claude": _claude}.get(product)
    if reader is None:
        raise ValueError
    for index, thread in enumerate(_expect(document, list)):
        _expect(thread, dict)
        if "mapping" in thread and "chat_messages" in thread:
            raise ValueError
        yield from reader(thread, index)
