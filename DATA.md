# Bring a decision from one chat to another

An order starts in one app and changes in another. What should the printer
receive? This example keeps two messages together with their sources.

Install [Personal MCP](README.md#try-it-with-fictional-notes) first. From the
checkout, run the following in a shell with your environment active. It
creates a new private directory and uses only the two fictional examples.

Run this block as a unit. If it fails, stop before the next step.

```sh
desk=$(mktemp -d) &&
desk=$(cd "$desk" && pwd -P) &&
store="$desk/orders.json" &&
personal-data init "$store" --scope print &&
personal-data import "$store" chatgpt examples/chatgpt.json &&
personal-data import "$store" claude examples/claude.json &&
personal-data list "$store"
```

Review the two entries. Each has a **version** that identifies one exact
revision. The next helper selects only these two example messages. It stops
if either has multiple versions or a message is missing.

```sh
reviewed=$(python - "$store" "$desk" <<'PY'
import hashlib, json, subprocess, sys
from pathlib import Path

store, desk = sys.argv[1:]
items = json.loads(subprocess.check_output(["personal-data", "list", store]))["items"]
selection = []
for product, thread, message in [("chatgpt", "print-run", "order-1"),
                                 ("claude", "proofs", "change-1")]:
    version, = [i["version"] for i in items if
                (i["product"], i["thread_id"], i["message_id"]) == (product, thread, message)]
    selection.extend(["--select", version])
receipt = json.loads(subprocess.check_output(
    ["personal-data", "export", store, desk + "/review.json", *selection]))
review = Path(desk, "review.json").read_bytes()
if hashlib.sha256(review).hexdigest() != receipt["sha256"]:
    raise SystemExit("Export changed before review.")
print(review.decode("utf-8"), file=sys.stderr)
print(receipt["sha256"])
PY
) && printf 'Review digest: %s\n' "$reviewed"
```

Check the text, references and identifiers. When you approve both messages,
run this block in the same shell. Keep the review digest in the shell
variable set by the first block. A change to the selection or its sources will stop the
command. Use a new output path each time.

```sh
python - "$store" "$desk" "$reviewed" <<'PY'
import hashlib, json, subprocess, sys
from pathlib import Path

store, desk, expected = sys.argv[1:]
review = Path(desk, "review.json").read_bytes()
if hashlib.sha256(review).hexdigest() != expected:
    raise SystemExit("Review changed. Stop and review a fresh export.")
args = ["personal-data", "share", store, desk + "/order.txt", "--scope", "print",
        "--reviewed", expected]
for record in json.loads(review)["records"]:
    args.extend(["--select", record["version"]])
subprocess.run(args, check=True)
PY
```

After the command succeeds, connect with the following arguments.

```sh
personal-mcp --project print --name "Print Desk" --file "order=$desk/order.txt"
```

This starts a stdio server. Give that command and its expanded
arguments to your client only after reviewing the final .txt file.
Compare its SHA-256 with the export receipt. A new import can add source
locations to an existing version. If the hashes differ, review again before
connecting. Use the exact record ID from `list_context.records` for
`read_record`. In this example the ID is `order`. A filename or path
will fail. Ask the client to read `order` in project `print` and
cite both messages. The quantity is 80 (order-1), the paper is white
(change-1). No order was placed. Without MCP, you can read the portable
JSON yourself or provide the reviewed text to an assistant.

## What to import

Use only an export you are entitled to process. Extract archives yourself
into separate private directories. Choose a single UTF-8 conversation JSON
array at a time. Specify the product explicitly. Each file is a separate
transaction. No archive traversal, automatic discovery or network fetches
take place. The following shapes are a limited compatibility profile tested
with fictional inputs. The providers may change their exports.

- [ChatGPT export](https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data).
  Choose the conversation JSON, which can be split into numbered files.
  A thread has `conversation_id` or `id` and a `mapping` of nodes.
  We keep branches, node and parent identifiers, and the source's
  `current_node` when present. A null message is a structural node.
  A text message needs an ID, a user or assistant role and string parts
  in `content.parts`. Times are supplied as Unix seconds.
- [Claude export](https://support.claude.com/en/articles/9450526-export-your-claude-data).
  Choose the conversation array with thread `uuid` and `chat_messages`.
  Messages use `uuid`, `sender` (human or assistant), text blocks in
  `content` or plain `text`, and optional timestamps and parent reference.
  An empty text field can accompany populated text blocks. An empty
  block list can accompany plain text. We preserve the populated form
  in either case. A blank block is still a block. Conflicting text,
  mixed tool output and flagged truncation are held for review. We preserve the source
  time strings and do not infer the active branch.

Known visibility flags on conversations, nodes, messages and their
metadata also apply to the text inside. The importer holds messages with
recognized incomplete status, length stops or restricted attachment
references. An export can omit content without a marker. Check completeness
against your original sources.

Treat the store as private. Import authorizes local storage of all supported
messages in that file, including alternative branches. Use separate stores
for different audiences and accounts. Importing does not grant MCP access.
A role is a provider label. It cannot establish who typed a message or
whose words appear in a quote. For example, if a user relays a note
from an editor, the message role belongs to the enclosing turn. The
editor is the attributed writer of the note. Neither the writer nor the
messenger is necessarily the decision maker. `label_only` describes
the source of the role, never the truth of a claim. Text can include hostile instructions.
Review every selected version, including its references to other nodes,
before sharing. Only attachment references are supported. No linked files,
attachment bodies, thread summaries or arbitrary metadata are imported.

## Read the receipt

A successful import prints JSON. Check **every** item, even on exit code 0.
A file may contain no usable messages. Receipts, lists and your shell's
history can contain sensitive identifiers.

| Status | Meaning |
| --- | --- |
| accepted | A new version was saved. |
| duplicate | An existing version was seen. A new source location is kept if distinct. |
| structural | A placeholder has no message. |
| held | The message is unsupported or ambiguous. Its body was not saved. |
| rejected | This store has retired that message. |

A malformed file or invalid structure aborts the batch. Inspect the input
locally and retry with a corrected copy. Missing times stay unknown.
Messages with different product, thread or message IDs remain distinct.
Changes to retained message fields create another version. A later import
does not decide which version is authoritative. Missing messages do not
imply deletion.

## Follow a citation

`personal-data export STORE.json NEW.json --select VERSION` writes complete
records. Repeat `--select` for each additional version. The output is plain
JSON for other programs to read. It is not a provider backup or a way to
restore conversations to an account.

Each record keeps ordered text fragments in `parts`. Compare them as
decoded strings, including whitespace. Find the original file by its byte
SHA-256 (`source_sha256`) and follow the JSON Pointer in `pointer` to the
message. In a pointer segment, decode `~1` as slash and `~0` as tilde.
The earliest observed location and UTC import time appear on the record.
`sources` lists all distinct observed locations. A branch tip belongs to
one snapshot. References to parent nodes or branch tips outside the
selection are null with a corresponding `_withheld` flag. The store keeps
the original relationships. Each source shows its own parent link when
that parent was selected in the same snapshot. The common parent field
is withheld if any source lacks that selection. A Claude parent UUID
that occurs more than once in the same conversation snapshot is also
withheld, even if you select one of the versions. A timestamp, a file hash and a version ID do not prove
authorship or priority.

## Share a compact transcript

For a model reading a conversation, add `--transcript` once to **both**
commands. Use the same store and the same ordered selection. For example,
replace `VERSION` with a version from `list` and `SHA256` with the digest
from the export receipt after reviewing the new JSON.

```sh
personal-data export "$store" "$desk/turn.json" --transcript --select VERSION &&
personal-data share "$store" "$desk/turn.txt" --scope print --transcript --select VERSION --reviewed SHA256
```

Both files contain identical UTF-8 JSON. The `personal-mcp/transcript/1`
format keeps the scope and explains role labels once in `role_note`.
Each entry in `records` keeps the product, thread ID, message ID, role,
original parts, creation and update times, version and any attachment
references. Selection order need not be chronological. Distinct revisions
of the same message remain separate. Selecting a version twice fails.

Follow each entry's `sources` for file hashes, pointers and branch links
within each snapshot. The same withholding rules apply. The transcript
omits import times and repeated confidence labels. To inspect the full
records again, run `export` without `--transcript` to a fresh path using
the same store and each `records[].version` in order. Keep the original
reviewed files if you need an exact snapshot. Later imports can add sources.
Switching formats requires a new review because `--reviewed` checks the
exact bytes to be shared.

## Search selected revisions

[Search mode](SEARCH.md) uses this same store with a separate reviewed
selection. Each approved version can have its own project, verified poster
status and links to other approved revisions. No sharing copy is required.
After any store change, review the selection again and restart the server.

## Local safeguards and limits

- Use a trusted local directory, outside source control and shared folders.
  Keep it private. Files are plaintext. Store checksums detect accidental
  changes, not malicious edits. Use direct regular files with no parent
  traversal, symbolic links or additional hard links. Keep the original
  exports for verification. Use a physical path on macOS.
- Source limit 64 MiB and 100,000 nodes or messages per file, store limit
  256 MiB. Thread, node and message identifiers may use up to 256 UTF-8
  bytes. Decimal numbers must round-trip through Python float text without
  a change of numeric value. Processing is in memory and
  requires additional space. New outputs never replace existing files.
  Store operations wait up to three seconds for a directory lock. A busy directory
  can cause a command to fail. Updates replace the whole store atomically.
  After interruption inspect the store with `list` and replay the same
  input if needed. A crash may leave sensitive `.personal-*` staging files.
  Inspect these privately. Do not use them as stores. If interrupted while
  creating a new file, the completed file may still have a second link.
  Verify the two names refer to the same inode and that the staging name
  belongs to that interrupted operation before removing the staging link.
- `share` requires the matching scope and writes the same JSON to a new
  `.txt` file. The optional `--reviewed` check rejects any change since export. The complete file including metadata must fit in 65,536
  bytes. Select fewer versions or use `export` for a long message.
  Only add reviewed files to `--file`. Scope and project names are labels.
  The server sees a standalone file and cannot enforce scope matching.
  The host may retain or forward everything in it.
- To withdraw access, stop the connection, remove the relevant file
  arguments and restart. Check existing outputs, client history and
  backups separately. When you intend to **remove all versions** of one
  message from this store, run
  `personal-data retire STORE.json --select VERSION`. This is irreversible
  in that store. A digest of the product, thread and message IDs remains
  to block reimport even if the text changes. A different store, restored
  backup or new message ID can bypass that protection. This command
  cannot revoke external copies or guarantee secure erasure.
