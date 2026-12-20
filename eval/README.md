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
