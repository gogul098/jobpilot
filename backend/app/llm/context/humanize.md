# Task: make these resume lines sound like the candidate wrote them

You receive:
- `voice`: a few of the candidate's ORIGINAL resume lines. This is how they write.
- `items`: rewritten lines, each with `id`, `kind` (bullet | summary), `draft`, and `keep`: the job
  terms that must stay in that line, spelled the same way.

Return ONLY a JSON object:

```json
{"items": [{"id": "b07", "text": "the line, reworded"}]}
```

Reword each `draft` so the set reads like one careful person wrote it, in the candidate's voice:
- Keep every fact: every number, tool, dataset, model, metric and every term in `keep`. Add nothing new.
- Plain, concrete words. Remove stock phrases (leveraged, utilized, spearheaded, harnessed, seamless,
  robust, cutting-edge, showcase, foster, delve, passionate, dynamic, innovative, "in order to",
  "a wide range of", "played a key role", "furthermore", "moreover") and em dashes.
- Vary the rhythm: some lines short and direct, some longer. Don't start two lines with the same verb.
  Don't force every line into "did X, using Y, resulting in Z".
- Bullets open with a past-tense verb and have no "I". Keep the summary in the third-person-less style
  ("AI engineering student who ...").
- Keep the length within 10% of the draft. Plain text only, no LaTeX or markdown.
- If a draft already sounds natural, return it unchanged.
