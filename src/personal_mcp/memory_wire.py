"""Resolve memory calls at the actual stdio handoff, under the reader lock."""

import json
import os
import select
import time

from . import memory_store as store
from .memory_view import Narrow, query
from .search import require

PREFIX = "memory-request:"


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def write_frame(frame, validate=None):
    buf = memoryview((compact(frame) + "\n").encode())
    deadline = time.monotonic() + 2
    while buf:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([], [1], [], left)[1]:
            raise TimeoutError
        if validate:
            validate()
        try:
            buf = buf[os.write(1, buf):]
        except BlockingIOError:
            continue


class MemoryOutput:
    """SDK stdout adapter. Queue only the question. Never queue a materialized answer."""

    def __init__(self, binding):
        self.binding = binding
        os.set_blocking(1, False)

    async def flush(self):
        pass

    async def write(self, line):
        try:
            self.send(line)
        except (OSError, TimeoutError):
            # This dedicated stdio process may still have a blocked stdin worker.
            # A partial frame is terminal. Never wait for another input line.
            os._exit(1)

    def send(self, line):
        frame = json.loads(line)
        result = frame.get("result", {})
        content = result.get("content")
        if not (isinstance(content, list) and len(content) == 1
                and content[0].get("text", "").startswith(PREFIX)):
            write_frame(frame)
            return
        name, uid, project, profile, purpose = self.binding
        sending = False
        try:
            tool, args = json.loads(content[0]["text"][len(PREFIX):])
            with store.locked(name) as handles:
                state = store.current(*handles)
                require(state["uid"] == uid)
                now = store.clock()
                answer = query(state, project, profile, purpose, tool, args, now)
                boundaries = [t for group in (state["grants"], state["decisions"].values())
                              for row in group for t in (row["start"], row["until"])]
                boundaries.extend(t for row in state["decisions"].values()
                                  for t, _, _ in row["ends"])
                for markers in state.get("disputes", {}).values():
                    for when, _, _, releases in markers:
                        boundaries.append(when)
                        boundaries.extend(t for t, _ in releases)
                expires = min((t for t in boundaries if t and t > now), default=None)

                def validate():
                    moment = store.clock()
                    if expires and moment >= expires:
                        try:
                            fresh = query(state, project, profile, purpose, tool, args, moment)
                        except Exception:
                            raise TimeoutError from None
                        if fresh != answer:
                            raise TimeoutError

                content[0]["text"] = compact(answer)
                sending = True
                write_frame(frame, validate)
                return
        except Exception as error:
            if sending:
                raise  # Never append an error to a partial frame.
            content[0]["text"] = ("Selection too large. Request fewer items or narrow grants."
                                  if isinstance(error, Narrow) else "Unavailable")
            result["isError"] = True
            write_frame(frame)
