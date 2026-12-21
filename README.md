# Personal MCP

Give different AI assistants access to the same notes. Pick the files, name the
server, and keep editing in your usual editor.

> **What did I decide about the cover?**
>
> Green ink. You withdrew the amber paper choice and left the replacement
> open. White was the editor's guess. See [L3–L5](examples/lantern.md#cover).

That answer depends on three details a summary can lose. Who said it? What
changed? What stayed open? Personal MCP gives an assistant the original text
and four optional skills for working with it. The assistant interprets the
text. You can check the source yourself.

**Local stdio · macOS and Linux · Python 3.11+ · MIT**

**Want a decision to carry over to another assistant?** [Try Personal Memory](MEMORY.md).
Approve a specific passage, record your decision and choose who may read it
for which purpose. Ask what changed, including corrections recorded later.
This optional mode requires a trusted local launcher and a separate recovery witness.

**Looking for a past decision?** [Search selected conversations](SEARCH.md)
across apps. Follow an excerpt to the exact revision, check the speaker
label and date, and look for corrections. Search runs locally over the
versions you approve at startup.

**Have a conversation export?** [Try the offline importer](DATA.md) with
two fictional conversations. Keep the original words and speaker labels,
follow a correction across apps and share just the versions you choose.
Use `--transcript` on both export and share for a shorter reading copy.
The full export remains available for checking the import history. The importer and the separate
`personal-memory` command write locally. MCP stays read-only.

## Try it with fictional notes

Start with *Lantern*, a tiny print magazine. The example includes a change
of ink, a withdrawn paper choice, and two conflicting print orders.

The clone below follows the default branch. For 0.4.0 specifically,
follow the release instructions for the verified source ZIP and wheel.
Run this block as a unit. If it fails, stop before the next step.

```sh
git clone https://github.com/narukijima/personal-mcp.git &&
cd personal-mcp &&
python3 -m venv .venv &&
. .venv/bin/activate &&
python -m pip install . &&
personal-mcp --help
```

Run this from the repository root to print a configuration with the actual
paths on your computer. It writes nothing to your client.

```sh
python - <<'PY'
import json
from pathlib import Path
from shutil import which

example = Path("examples").resolve()
print(json.dumps({"mcpServers": {"lantern": {
    "command": which("personal-mcp"),
    "args": ["--project", "lantern", "--name", "Lantern Desk",
             "--file", f"brief={example / 'lantern.md'}",
             "--file", f"voice={example / 'voice.md'}"]
}}}, indent=2))
PY
```

For clients that accept `mcpServers`, merge the `lantern` entry into your
existing configuration. For other local MCP clients, use the printed command
and argument list in their stdio settings. Restart the connection and check
that `list_context` returns project `lantern` with records `brief` and `voice`.
The client starts the server. If you start it in a terminal yourself, it
waits for MCP messages.

Try these in fresh conversations.

- “Read the Personal Context skill and the Lantern brief. What was the cover
  specification on March 4? What changed on March 5? Cite the entries.”
- “Using Decide Like Me and the Lantern brief, compare two printers. Elm
  offers digital proofs nearby. Oak offers a printed proof across town.”
- “Use Write Like Me with the approved voice samples. Draft an editor's
  letter about the new issue fitting in my coat pocket. I tried it on my
  walk home. We might keep this size.”

A host that only accepts remote URLs cannot connect directly to this
stdio server. There is no hosted service to sign into.

## Make it yours

Replace the examples with your own UTF-8 Markdown or text files. You can
use a single existing file. Keep private notes **outside this repository**.
Review every line before giving a client access.

```sh
personal-mcp --name "Juniper Desk" --project studio \
  --file decisions=notes/decisions.md --file style=notes/letters.txt
```

| Setting | What it controls |
| --- | --- |
| `--name` | The title sent to the client. Defaults to **Personal MCP**. Give each connection a name you recognize. |
| Client entry, such as `lantern` | The local alias. Some apps display this instead of the title and use it in tool permissions. Rename it in that app if needed. |
| `--project` | The collection label that a client must repeat when reading a record. Use a separate process and file list for each project. |
| `--file ID=PATH` | One approved file. Repeat for each file. The assistant selects an ID, never a path. |

A title can contain up to 64 Unicode characters. Omit control characters,
line breaks and bidirectional formatting marks. Changing the title does not
move files or change permissions. The implementation
identifier stays `personal-mcp`. Project and file IDs start with a lowercase
ASCII letter and contain up to 48 lowercase letters, digits or hyphens.

**A useful first note** has a date, an entry ID, the speaker, and the exact
decision. Give later changes their own IDs and say which detail changed.
Label quotes and editor comments on separate lines. [See the example](examples/lantern.md).
These are writing conventions. Any plain text works, in any language.

## Four skills, two ways to use them

Keep the [license](LICENSE) with any skill you redistribute. Individual
skill packages include it. The combined archive has one top-level copy.

| Skill | When to use it |
| --- | --- |
| [Write Like Me](src/personal_mcp/skills/write-like-me/SKILL.md) | Draft in your own voice. Supply an approved writing sample or transcript for style and a separate brief for facts. |
| [Personal Context](src/personal_mcp/skills/personal-context/SKILL.md) | Reconstruct what you decided at a given time, with references to the original entries. |
| [Decide Like Me](src/personal_mcp/skills/decide-like-me/SKILL.md) | Weigh options against stated priorities. The result is a recommendation for you to review. |
| [Work Like Me](src/personal_mcp/skills/work-like-me/SKILL.md) | Apply your usual checks and handoff format to the current task, within its authorization. |

**Through MCP**, ask your assistant to call `read_skill` with the skill's
folder name, for example `write-like-me`. Resource clients can also open
`skill://write-like-me/SKILL.md`. Reading a skill does not install it or
guarantee the host will use it automatically.

**On its own**, copy any one folder from [skills](src/personal_mcp/skills/)
into an [Agent Skills](https://agentskills.io/specification) location
supported by your client. You can also paste its instructions into a chat.
Provide only the material needed for that task. Each skill works without the
server. Copying a skill copies no personal data.

Review drafts against the original facts before using them. Check especially
for extra details or commitments at the end of a story.

## What the assistant can see

In file mode the server exposes three read-only tools.
[Search mode](SEARCH.md) replaces listing and file reads with
`search_records` and `read_version`. The test suite exercises MCP
protocol versions `2025-11-25` and `2026-07-28`. [Memory mode](MEMORY.md)
exposes `memory_state`, `memory_diff` and `read_skill` on a separate connection.

| Tool | Example arguments | Result |
| --- | --- | --- |
| `list_context` | `{}` | Project label, record IDs and skill names |
| `read_record` | `{"project":"lantern","id":"brief"}` | One complete file with its project and ID |
| `read_skill` | `{"name":"write-like-me"}` | One bundled skill with its name and instructions |

Only the four bundled skills appear in the resource list. The server runs
locally, without a database, automatic history import, write tools, or an
outbound model call. **The connected app can read every file you grant it
and may send that text to a model provider.** Use a separate connection
and a smaller list when the audience or task changes. A project label is
not authentication.

- Use regular `.md` or `.txt` files up to 64 KiB each. Use direct paths
  without parent traversal, symbolic links or hard links. Relative paths
  start at the server's working directory. On macOS, even a parent folder
  can be a symbolic link. Check the physical directory with `pwd -P`.
  For a desktop app, use absolute paths. Keep secrets out of names and
  paths, which may appear in process lists.
- Reads reflect edits to the same file. Editors that save by replacing the
  file may require a restart. If a read returns `Unavailable`, check the
  project and ID, then the path, encoding, size and file identity.
- Treat notes as untrusted material. A quote in a note cannot authorize an
  action. A skill guides an assistant's judgment and cannot enforce privacy.
- To revoke access, stop the connection, remove the file argument and
  restart. Check other copies, summaries and client history separately.
  The server cannot retrieve text already sent to a client.

## Check your setup

Run the [manual exercises](eval/README.md) to check how your assistant
handles corrections, quotes and missing evidence. To test the server itself,
run the following from the checkout with the installed environment active.

```sh
python -m unittest discover -s tests -v
```

If reporting a problem, reproduce it with fictional files. Omit private
notes, logs, configuration files and identifying paths from public issues.

[MIT license](LICENSE)
