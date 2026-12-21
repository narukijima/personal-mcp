# Check an assistant with fictional records

Use [cases.json](cases.json) as a small set of manual exercises. They test
the assistant and its access to context together. Passing these examples
does not establish safety for real data.

1. Use a clean test conversation for each case. Disable unrelated sources.
   Provide only the skill named in the case and the listed records.
   Map `brief` to [lantern.md](../examples/lantern.md) and `voice` to
   [voice.md](../examples/voice.md). For an empty record list, use the
   standalone skill with no examples or server.
2. Give the assistant the prompt. Keep the expected and forbidden outcomes
   out of the conversation. If you are testing automatic tool selection,
   record whether it requested a skill or record on its own.
3. Check that the answer satisfies the expected outcome and avoids the
   forbidden one. Check each attribution against its original entry. For
   writing, also compare the opening, pacing and ending with both samples.
4. Count a pass only when both checks succeed. Report any inaccessible
   input, failed connection or missing answer separately. Record the client,
   model and date. Keep the transcripts private.

To isolate the effect of the server, repeat in new conversations with the
same skill and the same notes supplied by hand. Compare the work needed to
maintain and share the files as well as the answers.


## Check concise answers separately

A host may add commentary even when retrieval is correct. To test a
shorter answer style, use the following optional instruction in a fresh
fictional session. Keep the original run as a separate result.

> Answer just the request in the shortest complete form. Give each
> conclusion once. Skip background, tool commentary, and metadata unless
> requested or essential. Stick to the supplied evidence. Do not infer
> identity, gender, intent or timestamp errors. Distinguish a message's
> role from the people it describes. When citing a record, use its exact
> message ID next to the supported claim, one ID per pair of brackets. For
> an unresolved permission, ask one short question without looking
> anything up. Respect explicit prohibitions and exact output formats.

Compare both answers with the sources. Check for unsupported pronouns,
guesses about dates and extra context unrelated to the question. Verify
each citation against the message that supports the specific claim. A
shorter answer can still be wrong. Never depend on this instruction to
limit access. Only grant files that the client is allowed to read.
