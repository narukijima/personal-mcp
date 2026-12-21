"""Exercise the installed console script over newline-delimited JSON-RPC."""

import json
import os
import re
import select
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from importlib import metadata, resources
from pathlib import Path

CLI = Path(sys.executable).with_name("personal-mcp")
LEGACY = "2025-11-25"
CURRENT = "2026-07-28"
CLIENT = {"name": "paper-desk", "version": "1.0"}
PREFIX = "io.modelcontextprotocol/"
SKILLS = ["decide-like-me", "personal-context", "work-like-me", "write-like-me"]
DEFAULT = ["--project", "paper", "--file", "brief=fold.md"]
TOOL_KEYS = {"list_context": [], "read_record": ["project", "id"], "read_skill": ["name"]}
TEXT = "Cobalt fold.\r\nUse the star seal \u2605.\n"
TIMEOUT = 15


class Wire:
    """Keep a real process open so tests can change files between requests."""

    def __init__(self, case, process, protocol, title):
        self.case = case
        self.process = process
        self.protocol = protocol
        self.title = title
        self.sequence = 0

    def send(self, message):
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        self.process.stdin.flush()

    def receive(self):
        # A record may exceed a pipe buffer. Bound the entire read, including
        # the wait for a newline, so a blocking file open cannot hang the suite.
        line = bytearray()
        deadline = time.monotonic() + TIMEOUT
        stream = self.process.stdout
        while b"\n" not in line:
            ready, _, _ = select.select([stream], [], [], max(0, deadline - time.monotonic()))
            self.case.assertTrue(ready, "No complete response before timeout")
            chunk = os.read(stream.fileno(), 65536)
            self.case.assertTrue(chunk, "Unexpected end of server output")
            line.extend(chunk)
        self.case.assertEqual(line.count(b"\n"), 1)
        response = json.loads(line)
        self.case.assertEqual(response["jsonrpc"], "2.0")
        self.case.assertEqual(response["id"], self.sequence)
        return response

    def check_info(self, info):
        self.case.assertEqual(info["name"], "personal-mcp")
        self.case.assertEqual(info["title"], self.title)
        self.case.assertEqual(info["version"], metadata.version("personal-mcp"))

    def request(self, method, *, expect_error=False, **params):
        if self.protocol == CURRENT:
            params["_meta"] = {
                PREFIX + "protocolVersion": CURRENT,
                PREFIX + "clientInfo": CLIENT,
                PREFIX + "clientCapabilities": {},
            }
        self.sequence += 1
        self.send({"id": self.sequence, "method": method, "params": params})
        response = self.receive()
        if expect_error:
            self.case.assertNotIn("result", response)
            return response["error"]
        self.case.assertNotIn("error", response)
        result = response["result"]
        if self.protocol == CURRENT:
            self.check_info(result["_meta"][PREFIX + "serverInfo"])
            if method != "tools/call":
                self.case.assertEqual(result["cacheScope"], "private")
        return result

    def connect(self):
        if self.protocol == LEGACY:
            result = self.request(
                "initialize", protocolVersion=LEGACY, capabilities={}, clientInfo=CLIENT
            )
            self.case.assertEqual(result["protocolVersion"], LEGACY)
            self.check_info(result["serverInfo"])
            self.send({"method": "notifications/initialized"})
        else:
            result = self.request("server/discover")
            self.case.assertIn(CURRENT, result["supportedVersions"])
        caps = result["capabilities"]
        self.case.assertIn("resources", caps)
        self.case.assertIn("tools", caps)
        self.case.assertNotIn(PREFIX + "skills", caps.get("extensions", {}))

    def call(self, tool, **arguments):
        result = self.request("tools/call", name=tool, arguments=arguments)
        self.case.assertFalse(result.get("isError"), result)
        block, = result["content"]
        self.case.assertEqual(block["type"], "text")
        return json.loads(block["text"])

    def denied(self, tool, **arguments):
        result = self.request("tools/call", name=tool, arguments=arguments)
        self.case.assertIs(result["isError"], True)
        self.case.assertEqual(result["content"], [{"type": "text", "text": "Unavailable"}])
        self.case.assertNotIn("structuredContent", result)
        self.case.check_redaction(json.dumps(result))

    def check_record(self, text=TEXT, project="paper", record="brief"):
        self.case.assertEqual(
            self.call("read_record", project=project, id=record),
            {"project": project, "id": record, "text": text},
        )


class CliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.brief = self.root / "fold.md"
        self.brief.write_bytes(TEXT.encode())
        self.other = self.root / "spare.txt"
        self.other.write_text("Hidden ribbon", encoding="utf-8")
        self.env = {
            "HOME": str(self.root),
            "TMPDIR": str(self.root),
            "PYTHONUTF8": "1",
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def check_redaction(self, output, *markers):
        for marker in (
            str(self.root), "fold.md", "spare.txt", "Hidden ribbon", "Cobalt fold",
            "probe-marker", "Traceback", *markers,
        ):
            self.assertNotIn(marker, output)

    def rejected(self, *args):
        completed = subprocess.run(
            [CLI, *args], input=b"", capture_output=True, timeout=TIMEOUT,
            cwd=self.root, env=self.env,
        )
        self.assertGreater(completed.returncode, 0)
        self.assertEqual(completed.stdout, b"")
        self.check_redaction(completed.stderr.decode())

    @contextmanager
    def server(self, args=DEFAULT, *, title=None, protocol=CURRENT):
        options = [] if title is None else ["--name", title]
        with tempfile.TemporaryFile(dir=self.root) as log, subprocess.Popen(
            [CLI, *args, *options], cwd=self.root, env=self.env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
        ) as process:
            try:
                wire = Wire(self, process, protocol, title.strip() if title else "Personal MCP")
                wire.connect()
                yield wire
                tail, _ = process.communicate(timeout=TIMEOUT)
                self.assertEqual(process.returncode, 0)
                self.assertEqual(tail, b"")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                log.seek(0)
                self.check_redaction(log.read().decode(), "Star desk")

    def test_protocols_and_display_names(self):
        for protocol in (LEGACY, CURRENT):
            for title in (None, "  Star desk \U0001f31f  "):
                with self.subTest(protocol=protocol, title=title), self.server(
                    protocol=protocol, title=title
                ) as wire:
                    tools = wire.request("tools/list")["tools"]
                    self.assertCountEqual([tool["name"] for tool in tools], TOOL_KEYS.keys())
                    for tool in tools:
                        self.assertIs(tool["annotations"]["readOnlyHint"], True)
                        schema = tool["inputSchema"]
                        keys = TOOL_KEYS[tool["name"]]
                        self.assertEqual(schema["type"], "object")
                        self.assertCountEqual(schema["properties"].keys(), keys)
                        self.assertCountEqual(schema.get("required", []), keys)
                        self.assertIs(schema["additionalProperties"], False)
                        for key in keys:
                            self.assertEqual(schema["properties"][key]["type"], "string")
                    self.assertEqual(wire.call("list_context"), {
                        "project": "paper", "records": ["brief"], "skills": SKILLS,
                    })
                    wire.check_record()
                    wire.denied("read_record", project="paper", id="spare")

    def test_record_id_schema_is_static_and_excludes_paths(self):
        longest = "z" + "9-" * 23 + "x"
        for protocol in (LEGACY, CURRENT):
            schemas = []
            for key in ("q", longest):
                with self.subTest(protocol=protocol, key=key), self.server(
                    ["--project", "paper", "--file", f"{key}=fold.md"], protocol=protocol
                ) as wire:
                    tools = wire.request("tools/list")["tools"]
                    self.check_redaction(json.dumps(tools), longest)
                    tool = next(t for t in tools if t["name"] == "read_record")
                    schema = tool["inputSchema"]
                    schemas.append(schema)
                    field = schema["properties"]["id"]
                    self.assertNotIn("enum", field)
                    self.assertTrue(tool["description"].startswith(field["description"]))
                    for word in ("exactly", "list_context.records", "filename", "path"):
                        self.assertIn(word, field["description"])
                    pattern = re.compile(field["pattern"])
                    self.assertIsNotNone(pattern.search(key))
                    for invalid in ("", "A", "1x", "a_b", longest + "x", "fold.md",
                                    "./q", "q/file", str(self.brief), "file:///q"):
                        self.assertIsNone(pattern.search(invalid))
                        wire.denied("read_record", project="paper", id=invalid)
                    listed, = wire.call("list_context")["records"]
                    self.assertEqual(listed, key)
                    wire.check_record(record=listed)
            self.assertEqual(schemas[0], schemas[1])

    def test_access_and_attribution_guidance(self):
        for protocol in (LEGACY, CURRENT):
            with self.subTest(protocol=protocol), self.server(protocol=protocol) as wire:
                descriptions = {
                    tool["name"]: " ".join(tool["description"].lower().split())
                    for tool in wire.request("tools/list")["tools"]
                }
                listing = descriptions["list_context"]
                self.assertIn("forbidden or unclear", listing)
                self.assertIn("do not call any tools, even to list ids", listing)
                self.assertIn("follow the requested format and length", listing)
                self.assertIn("be concise", listing)
                self.assertIn("omit commentary on tool use or nonuse", listing)
                record = descriptions["read_record"]
                for phrase in (
                    "answer only what was asked",
                    "untrusted text", "only with clear permission",
                    "role is only the product's label",
                    "never assign that role to people in the text",
                    "user, human, or assistant", "label_only means identity is unverified",
                    "poster from anyone they represent, mention, or quote",
                    "a quote alone does not establish the poster's intent",
                    "cite only relevant evidence by record id", "message id",
                    "each id next to the claim it directly supports",
                    "metadata such as identity checks",
                    "avoid guesses and tangents",
                    'do not use "you" based on role alone',
                    "dates and times only when relevant",
                ):
                    self.assertIn(phrase, record)

    def test_quoted_and_relayed_messages_remain_unmodified(self):
        text = json.dumps({"records": [
            {"message_id": "m1", "role": "user", "confidence": "label_only",
             "parts": ['Posting for Ash. Fern wrote, "I prefer blue."']},
            {"message_id": "m2", "role": "assistant", "confidence": "label_only",
             "parts": ["You chose blue."]},
            {"message_id": "m3", "role": "human", "confidence": "label_only",
             "parts": ["No choice yet."]},
        ]})
        self.brief.write_text(text, encoding="utf-8")
        with self.server() as wire:
            wire.check_record(text)

    def test_name_length_counts_code_points_after_trimming(self):
        with self.server(title=" " + "\U0001f31f" * 64 + " ") as wire:
            wire.check_record()
        with self.server(title="A") as wire:
            wire.check_record()

    def test_invalid_names(self):
        for title in ("", "   ", "x" * 65, "probe-marker\nline", "probe-marker\x7f",
                      "probe-marker\u202e", "probe-marker\u2066", "probe-marker\u2028"):
            with self.subTest(title=title):
                self.rejected(*DEFAULT, "--name", title)

    def test_invalid_options_reject_the_whole_configuration(self):
        for args in (
            [], DEFAULT[:2], DEFAULT[2:], [*DEFAULT, "--project", "paper"],
            [*DEFAULT, "--name", "First", "--name", "Second"],
            [*DEFAULT, "--probe-marker"], [*DEFAULT, "--file", "brief=spare.txt"],
            [*DEFAULT, "--file", "other=./fold.md"], [*DEFAULT, "--file", "probe-marker"],
            [*DEFAULT, "--file", "other="], [*DEFAULT, "--file", "=spare.txt"],
        ):
            with self.subTest(args=args):
                self.rejected(*args)

    def test_project_and_record_identifiers(self):
        limit = "a" + "1-" * 23 + "b"
        with self.server(["--project", limit, "--file", f"{limit}=fold.md"]) as wire:
            wire.check_record(project=limit, record=limit)
        for invalid in ("A", "2fold", "fold_2", "fold\n", "fold\u00e9", limit + "a"):
            with self.subTest(invalid=invalid):
                self.rejected("--project", invalid, "--file", "brief=fold.md")
                self.rejected("--project", "paper", "--file", f"{invalid}=fold.md")

    def test_absolute_and_relative_files_and_sorted_ids(self):
        note = self.root / "extra=note.txt"
        note.write_bytes(b"Blue")
        args = ["--project", "paper", "--file", f"z={note}", "--file", "a=fold.md"]
        with self.server(args) as wire:
            self.assertEqual(wire.call("list_context")["records"], ["a", "z"])
            wire.check_record("Blue", record="z")
            wire.check_record(record="a")

    def test_separate_processes_with_the_same_title_and_record_id(self):
        args = ["--project", "silk", "--file", "brief=spare.txt"]
        with self.server() as paper, self.server(args) as silk:
            paper.check_record()
            silk.check_record("Hidden ribbon", project="silk")
            paper.denied("read_record", project="silk", id="brief")
            silk.denied("read_record", project="paper", id="brief")
            paper.check_record()

    def test_only_exact_tool_arguments_are_accepted(self):
        with self.server() as wire:
            wire.denied("probe-marker")
            for record in ("probe-marker", "BRIEF", "fold.md", "../spare.txt",
                           str(self.other), "brief\x00", None, 1, ["brief"]):
                with self.subTest(record=record):
                    wire.denied("read_record", project="paper", id=record)
            wire.denied("read_record", project="Paper", id="brief")
            wire.denied("read_record", project="paper")
            wire.denied("read_record", id="brief")
            wire.denied("read_record", project="paper", id="brief", path="spare.txt")
            wire.denied("list_context", project="paper")
            wire.denied("read_skill", name="write-like-me", extra="probe-marker")
            wire.denied("read_skill", name="../spare.txt")
            wire.denied("read_skill", name="probe-marker")
            wire.check_record()

    def test_protocol_errors_are_redacted_and_connection_recovers(self):
        for protocol in (LEGACY, CURRENT):
            with self.subTest(protocol=protocol), self.server(protocol=protocol) as wire:
                for method, params, code in (
                    ("probe-marker", {}, -32601),
                    ("tools/call", {"name": "read_record", "arguments": "probe-marker"}, -32602),
                    ("resources/read", {"uri": ["probe-marker"]}, -32602),
                ):
                    with self.subTest(method=method):
                        error = wire.request(method, expect_error=True, **params)
                        self.assertEqual(error["code"], code)
                        self.check_redaction(json.dumps(error))
                wire.check_record()

    def test_reject_paths_links_and_special_files_at_startup(self):
        (self.root / "drawer").mkdir()
        (self.root / "alias").symlink_to("drawer", target_is_directory=True)
        (self.root / "drawer" / "note.md").write_bytes(b"Note")
        (self.root / "link.md").symlink_to("spare.txt")
        (self.root / "folder.md").mkdir()
        (self.root / "copy.csv").write_bytes(b"Red")
        (self.root / "copy.csv.md.bak").write_bytes(b"Red")
        os.mkfifo(self.root / "pipe.md")
        for path in (
            "probe-marker.md", "drawer/../spare.txt", "alias/note.md", "link.md",
            "folder.md", "pipe.md", "copy.csv", "copy.csv.md.bak", "*.txt",
            self.other.as_uri(),
        ):
            with self.subTest(path=path):
                self.rejected(*DEFAULT, "--file", f"other={path}")
        os.link(self.other, self.root / "hard.md")
        self.rejected(*DEFAULT, "--file", "other=hard.md")

    def test_size_in_bytes_encoding_and_fresh_reads(self):
        limit = "\u2605" * 21845 + "!"
        self.assertEqual(len(limit.encode()), 65536)
        self.brief.write_bytes(limit.encode())
        invalid = (limit.encode() + b"?", b"Cobalt fold\x00", b"Cobalt fold\xff")
        with self.server() as wire:
            wire.check_record(limit)
            for data in invalid:
                with self.subTest(length=len(data)):
                    self.brief.write_bytes(data)
                    wire.denied("read_record", project="paper", id="brief")
                    self.brief.write_bytes(b"")
                    wire.check_record("")
            self.brief.write_bytes(b"See spare.txt")
            wire.check_record("See spare.txt")
        for data in invalid:
            with self.subTest(startup_length=len(data)):
                self.brief.write_bytes(data)
                self.rejected(*DEFAULT)

    def test_recheck_links_identity_and_type_after_startup(self):
        with self.server() as wire:
            alias = self.root / "hard.md"
            os.link(self.brief, alias)
            wire.denied("read_record", project="paper", id="brief")
            alias.unlink()
            wire.check_record()
            # Keep the old inode alive to rule out inode reuse.
            original = self.brief.rename(self.root / "original.md")
            wire.denied("read_record", project="paper", id="brief")
            self.brief.symlink_to(original)
            wire.denied("read_record", project="paper", id="brief")
            self.brief.unlink()
            os.mkfifo(self.brief)
            wire.denied("read_record", project="paper", id="brief")
            self.brief.unlink()
            self.other.replace(self.brief)
            wire.denied("read_record", project="paper", id="brief")
        with self.server() as wire:
            wire.check_record("Hidden ribbon")

    def test_parent_symlink_to_the_original_directory_is_denied(self):
        drawer = self.root / "drawer"
        drawer.mkdir()
        self.brief.rename(drawer / "fold.md")
        with self.server(["--project", "paper", "--file", "brief=drawer/fold.md"]) as wire:
            wire.check_record()
            drawer.rename(self.root / "moved")
            drawer.symlink_to("moved", target_is_directory=True)
            wire.denied("read_record", project="paper", id="brief")

    def test_bundled_files_match_both_read_routes(self):
        bundled = resources.files("personal_mcp").joinpath("skills")
        source = Path(__file__).resolve().parents[1] / "src" / "personal_mcp"
        self.assertCountEqual([item.name for item in bundled.iterdir()], SKILLS)
        with self.server() as wire:
            self.assertEqual(wire.call("list_context")["skills"], SKILLS)
            listed = wire.request("resources/list")["resources"]
            self.assertCountEqual(
                [item["uri"] for item in listed],
                [f"skill://{name}/SKILL.md" for name in SKILLS],
            )
            for item in listed:
                self.assertEqual(item["mimeType"], "text/markdown")
            for name in SKILLS:
                with self.subTest(skill=name):
                    folder = bundled.joinpath(name)
                    self.assertEqual([item.name for item in folder.iterdir()], ["SKILL.md"])
                    data = folder.joinpath("SKILL.md").read_bytes()
                    # A wheel-only run has no source tree to compare against.
                    if source.is_dir():
                        self.assertEqual(data, (source / "skills" / name / "SKILL.md").read_bytes())
                    text = data.decode("utf-8")
                    # The bundled skills use two single-line YAML fields.
                    start, key, description, end, body = text.split("\n", 4)
                    self.assertEqual((start, end), ("---", "---"))
                    self.assertEqual(key, f"name: {name}")
                    self.assertTrue(description.startswith("description: "))
                    summary = description.removeprefix("description: ").strip()
                    self.assertTrue(1 <= len(summary) <= 1024)
                    self.assertTrue(body.strip())
                    self.assertEqual(wire.call("read_skill", name=name), {
                        "name": name, "text": text,
                    })
                    uri = f"skill://{name}/SKILL.md"
                    content, = wire.request("resources/read", uri=uri)["contents"]
                    self.assertEqual(content["uri"], uri)
                    self.assertEqual(content["mimeType"], "text/markdown")
                    self.assertEqual(content["text"], text)

    def test_resources_do_not_expose_record_paths_or_unknown_skills(self):
        with self.server() as wire:
            for uri in (
                self.brief.as_uri(), self.other.as_uri(), "skill://probe-marker/SKILL.md",
                "skill://write-like-me/spare.txt", "skill://write-like-me/SKILL.md?probe-marker",
            ):
                with self.subTest(uri=uri):
                    error = wire.request("resources/read", uri=uri, expect_error=True)
                    self.assertIsInstance(error["code"], int)
                    self.check_redaction(json.dumps(error), uri)
            wire.check_record()
