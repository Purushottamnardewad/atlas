# Atlas

Ask questions about a codebase you didn't write. Every `file:line` in the answer is checked
against the source by a program before you see it.

**[Try the live demo](https://purushottamnardewad.com/atlas/)** · [Design](docs/design.md) ·
[Evaluation](docs/evaluation.md) · [What went wrong](docs/failures.md)

https://github.com/user-attachments/assets/3bd9f046-b410-4859-bfe6-e269bfd1e53b

## The problem

A developer in their first week on a large codebase has two questions all day. Where is
this done? What breaks if I change it?

grep answers the first one only if you already know the name to search for. An AI
assistant answers both in confident prose. You can't tell which parts it made up without
reading the code yourself. That is the work you were trying to skip.

Atlas is for that developer. It answers from the repository's own code. Each statement
links to the lines behind it. A program checks those links, not another model. "What
depends on this" comes from a call graph and is never written by the model.

## Constraints

- **It has to run on a laptop.** One local Postgres and a small local embedding model.
  Django's 2,788 files embed in about 10 minutes.
- **The code is never run.** Everything comes from parsing so the graph has to say how
  sure each edge is.
- **Every answer costs money.** Search and the graph stay free. An answer makes at most
  three model calls. A question with nothing close in the index makes none.
- **The public demo spends my own API key.** It has a daily dollar budget, limits per
  visitor and a bot check. Answers already paid for are kept and shown again for free.
- **Python and TypeScript only.**

## How it works

![Architecture: a git repo is parsed by tree-sitter into Postgres. A question goes from the React UI to the FastAPI backend, which searches Postgres, asks Claude and runs the citation checker](docs/images/architecture.png)

1. **Index.** tree-sitter parses each file into symbols and into import, call, inheritance
   and reference edges. Each edge records how sure it is.
2. **Search.** BM25 written as a Postgres query plus pgvector search, merged with
   reciprocal rank fusion.
3. **Write.** Claude gets the ten best excerpts with real line numbers. It returns
   statements with line citations and a note on what it could not find.
4. **Fetch, once.** If that note names code the index has, Atlas fetches it and asks again.
5. **Check.** Each citation must point at lines the model was shown. Each name the
   statement puts in backticks must appear in those lines. A failing draft goes back
   once. Whatever still fails is dropped.

## Key decisions

- **A program checks the citations.** Claude's own citations feature was the obvious
  choice. It only proves that a quoted span exists and the API doesn't allow it together
  with structured output. So citations are plain line numbers and checking them is
  Atlas's job.
- **The model's text is not streamed.** Streaming it would show text nobody has checked,
  then take some of it back. The UI shows each stage as it finishes and then the
  statements that passed.
- **Dependents come from the graph, not the model.** Each one carries the confidence of
  the weakest edge on its path. The default hides name-only guesses.
- **One database.** BM25 and vectors both live in Postgres. Postgres' built-in text
  ranking ignores how rare a word is so the BM25 scoring is written out as a query.
- **Tune on one half, report the other.** The benchmark questions are split in half by a
  hash. Every choice was made on the dev half. The numbers below are from the test half.
- **Say "no answer" early.** If nothing in the index is close to the question, Atlas
  stops before any model call.

The reasoning in full is in [docs/design.md](docs/design.md).

## Results

Measured on Django 5.1, on test questions nothing was tuned against. The curated
questions avoid the name of the function that answers them so text search can't win by
matching it.

| What was measured | Result |
|---|---|
| Right function in the top 10, 64 curated questions | **80%**. grep 34%, BM25 30% |
| Right function in the top 10, 90 questions from real commit subjects | **72%**. grep 37%, BM25 27% |
| Right file in the top 10 | 98% curated, 96% commits |
| Answer cites the right code, Sonnet 5.5 | 58 of 64, up from 51 before the fetch step |
| Questions about features Django doesn't have, declined | 40 of 40 with Opus 5.5 |
| First-draft citations pointing at a line the model wasn't shown | 1 of 919 |
| Statements a second model found fully backed by their cited lines | 80.9%. Partly 19.1%, not backed 0% |
| Python dependents, against jedi | finds 92 to 94%. 96 to 99% of what it reports is confirmed |
| One answer with Sonnet 5.5 | $0.036 and 8.9 seconds |

With 64 and 90 questions the 95% intervals are wide. They are in
[docs/evaluation.md](docs/evaluation.md) with every table and the commands to rerun them.

## What broke

- **The "nothing matches" gate turned away two questions it could answer.** It asked an
  approximate index for the nearest chunk and got a worse one. The gate now does an exact
  scan. That takes 54 ms a question against 19.
- **Merging two rankings throws away what one of them found.** For 7 of the 13 curated
  misses, vector search alone had the answer in its top 10. I haven't changed the merge.
  I saw this on the test half and tuning on it would make the test numbers worthless.
- **TypeScript method calls are mostly missed.** 57% of method dependents in Hono are not
  found. In `(c) => c.json(...)` nothing says what `c` is. Only a type checker can work
  that out and Atlas doesn't have one.
- **The checker had a bug of its own.** In `"%s__iexact" % field` it read the name as
  `s__iexact`. A correct statement was shown with a warning. Fixed, with a test.
- **My first graph measurement was wrong twice.** jedi quietly stops after 30 files that
  contain a name. That made Django precision look like 0.55. Lifting the limit made it
  fail on popular names, which made the rest look like 0.96. Both are fixed and skipped
  symbols are now reported.
- **The parser lost most of a 2,000-line file.** The tree-sitter grammar can't read one
  shape of TypeScript interface that Hono's `types.ts` is full of. Atlas retries such a
  file with a semicolon put into a space. No line number moves. Hono went from 8 files
  with errors to none.
- **"Every citation holds" is not "every statement is right".** The check proves the
  lines exist and contain the names. It can't prove the statement describes them
  correctly. The 19.1% above is that gap. I read 14 of those statements against the code.
  None was wrong. Each relied on something just outside its cited lines.

Each of these is written up with examples in [docs/failures.md](docs/failures.md).

## What I'd change next

- **Keep anything either search ranks in its top 3.** It needs a bigger question set to
  justify. This is the first thing I would test.
- **Work out a callback parameter's type from the function it is passed to.** This is
  what closes the TypeScript method gap.
- **Fetch by line range.** The fetch step only works when the model names what is
  missing. Sometimes it says "lines 755-853" and nothing is fetched.
- **Measure on a private codebase.** Django is in the model's training data. Nothing here
  says how Atlas does on code the model has never seen.
- **Plain JavaScript.**

## Run it yourself

You need Python 3.12 with [uv](https://docs.astral.sh/uv/), Docker and git. Node 22 is
only for the web UI. An Anthropic API key is only for answers.

```bash
git clone https://github.com/Purushottamnardewad/atlas.git && cd atlas
make install && make up && make migrate
uv sync --extra local                        # the embedding model

git clone --depth 1 https://github.com/encode/httpx
uv run atlas index httpx                     # parse files, build the graph
uv run atlas embed                           # vectors for search
uv run atlas search "where are redirects followed"         # free
uv run atlas ask "How does the client follow redirects?"   # a few cents

make web && make serve                       # the web UI at http://127.0.0.1:8000
```

`atlas ask` reads `ANTHROPIC_API_KEY` from `.env` in the project root.

Every command, setting and limit is in [docs/reference.md](docs/reference.md).
[deploy/README.md](deploy/README.md) covers putting Atlas on your own site.

## License

MIT
