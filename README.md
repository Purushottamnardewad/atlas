# Atlas

Atlas indexes a git repository and helps you find your way around code you didn't write.
It is built to answer two kinds of questions:

1. **Where / how is X done?** e.g. "Where is payment retry handled?"
2. **What depends on this?** e.g. "What breaks if I change `parse_config`?"

Answers point at exact `file:line` ranges, and every citation is checked against the
indexed source before it is shown.

## How it works

```
git repo -> tree-sitter -> symbols + call/import graph --+
                 |                                       +--> Postgres (pgvector + full text)
                 +--> chunks -> embeddings --------------+

question -> hybrid retrieval -> graph expansion -> LLM answer -> citation check
```

- **Structure**: tree-sitter parses each file into symbols, plus import, call and
  inheritance edges between them.
- **Retrieval**: keyword search and vector search over symbol-level chunks, fused, then
  widened along the graph.
- **Impact questions**: answered by walking the graph backwards from the symbol. The model
  explains the result, it doesn't make up the dependents.
- **Evaluation**: a benchmark on a real open-source repo, compared against grep,
  keyword-only and vector-only baselines.

## Status

Work in progress. Python repositories first, TypeScript after.

- [x] Project setup, Postgres + pgvector, migrations, CI
- [x] Python parsing and symbol graph
- [x] Eval harness and baselines
- [ ] Chunking, embeddings, hybrid retrieval
- [ ] Impact analysis
- [ ] Grounded answers with verified citations
- [ ] API
- [ ] Web UI
- [ ] TypeScript support

## Getting started

You need Python 3.12, [uv](https://docs.astral.sh/uv/), Docker and git.

```bash
make install    # create the venv and install dependencies
make up         # start postgres with pgvector on localhost:5433
make migrate    # apply the schema
make test
```

The database listens on 5433 so it doesn't clash with a Postgres already running on 5432.
To change that, copy `.env.example` to `.env` and edit it.

## Indexing a repository

```console
$ git clone --depth 1 --branch 5.1 https://github.com/django/django
$ uv run atlas index django
django: indexed in 8.4s
  files    2788 seen, 2788 parsed, 0 unchanged, 0 removed
           1 with syntax errors (indexed as far as possible)
  symbols  42367
  imports  14224 edges
  inherits 8753 edges
  calls    83091 edges (48194 high, 16165 medium, 18732 low)
  call sites  166763: 78454 linked to code in this repo, 53199 external, 28618 ambiguous, 6492 unresolved
```

Files come from `git ls-files`, so anything in `.gitignore` is skipped. Running it again
only re-parses files whose content hash changed (about half a second on Django when
nothing did).

Then poke at the graph. These are from [httpx](https://github.com/encode/httpx):

```console
$ uv run atlas symbols redirect --kind method
method   httpx._models.Response.is_redirect  httpx/_models.py:738-748
method   httpx._client.BaseClient._redirect_url  httpx/_client.py:517-544
...

$ uv run atlas callers BaseClient._build_redirect_request
method httpx._client.BaseClient._build_redirect_request  httpx/_client.py:475-492
called from:
  medium httpx._client.Client._send_handling_redirects  httpx/_client.py:988
  medium httpx._client.AsyncClient._send_handling_redirects  httpx/_client.py:1704

$ uv run atlas callees Client._send_single_request
method httpx._client.Client._send_single_request  httpx/_client.py:1001-1034
calls:
  high   httpx._client.Client._transport_for_url  httpx/_client.py:1005
  high   httpx._exceptions.request_context  httpx/_client.py:1013
  high   httpx._client.BoundSyncStream  httpx/_client.py:1019
  low    httpx._models.Cookies.extract_cookies  httpx/_client.py:1022
```

## How the call graph is built

Python can't be resolved exactly without running it, so every call edge records how it
was found instead of pretending to be certain:

| Confidence | Meaning |
|---|---|
| `high` | The name was followed through scopes and imports (including re-exports and `import *`) to a definition, or the method is defined on the class `self` belongs to. |
| `medium` | Needed inheritance, or a receiver type that was inferred from an annotation, `x = Thing()` or `with Thing() as x`. |
| `low` | Receiver unknown. Only the method name matched, and at most three methods in the repo have that name. |

Calls into the standard library and third-party packages produce no edge. Name-only
matching is skipped for names that builtin types also have (`join`, `items`, `get`, ...),
because `x.join()` is almost always a string and not the one class in the repo that
happens to define `join`.

Things it does not do yet: types of instance attributes (`self.session.send()`), return
types, and references that aren't calls (a function passed as a callback). Those go in
with the impact-analysis work, where they can be measured.

### How I checked it

- **Symbols** are compared against CPython's `ast` module, which is an unrelated parser.
  Kind, qualified name and line range agree for all 40,819 definitions in httpx and
  Django 5.1. The same check runs in the test suite against this repo's own source.
- **Call edges** on httpx were compared against what [jedi](https://github.com/davidhalter/jedi)
  resolves at the same call site. It agreed on 1416 of 1426 `high` edges (the other 10
  are a decorated classmethod where jedi stops at the decorator), all 475 `medium` ones,
  and 112 of the 116 `low` ones it could resolve.

That is precision on one well-typed library. It says nothing about recall yet, which is
what the eval harness is for.

## Benchmark

Everything retrieval-related gets measured on [benchmarks/django-5.1](benchmarks/django-5.1),
which is pinned to the Django 5.1 release commit. Two sets of questions:

- **curated** (126): "where is X done" questions worded without the name of the function
  that answers them, so plain text search doesn't win by construction. `atlas eval check`
  refuses a question that spells out its own answer.
- **commits** (183): subjects of ticket-fixing commits made between Django 5.1 and 5.2,
  for example *"Fixed RecursionError when stacking FilteredRelation joins."* The gold
  answer is whatever functions that commit changed, limited to ones that already existed
  in 5.1. Nobody working on Atlas wrote these, which is the point.

Every question and a link to its gold answer is in
[QUESTIONS.md](benchmarks/django-5.1/QUESTIONS.md).

### Scoring

Each retriever returns a ranked list of symbols out of the 41,763 in the repo.

- **Right symbol**: the result has to be the gold function itself, or a function defined
  inside it (a closure is part of the function that contains it). A method of a gold
  class does not count, and neither does the class around a gold method.
- **Right file** is the same ranking with repeated files removed.
- `hit@k` is the share of questions with a gold answer in the top k, `mrr` is the mean
  of 1/rank of the first one (0 below rank 10).
- Brackets are 95% bootstrap intervals over questions. With 126 and 183 questions they
  are wide, and differences inside them should not be read as wins.

### Baselines

`grep` ranks symbols by how many of the question's keywords they contain. `bm25` is
Okapi BM25 over the raw text of each symbol, with plain word tokens.

Curated, right symbol:

| Retriever | hit@1 | hit@5 | hit@10 | mrr |
|---|---|---|---|---|
| grep | 0.07 [0.03, 0.12] | 0.23 [0.16, 0.31] | 0.31 [0.23, 0.40] | 0.13 [0.09, 0.18] |
| bm25 | 0.08 [0.04, 0.13] | 0.16 [0.10, 0.23] | 0.26 [0.19, 0.34] | 0.12 [0.08, 0.18] |

Curated, right file:

| Retriever | hit@1 | hit@5 | hit@10 | mrr |
|---|---|---|---|---|
| grep | 0.15 [0.10, 0.21] | 0.47 [0.38, 0.56] | 0.63 [0.54, 0.71] | 0.29 [0.23, 0.36] |
| bm25 | 0.25 [0.17, 0.33] | 0.57 [0.48, 0.65] | 0.71 [0.63, 0.79] | 0.39 [0.32, 0.45] |

Commits, right symbol:

| Retriever | hit@1 | hit@5 | hit@10 | mrr |
|---|---|---|---|---|
| grep | 0.09 [0.05, 0.14] | 0.26 [0.20, 0.32] | 0.33 [0.27, 0.40] | 0.17 [0.12, 0.21] |
| bm25 | 0.09 [0.05, 0.13] | 0.19 [0.14, 0.25] | 0.27 [0.20, 0.33] | 0.13 [0.09, 0.17] |

Commits, right file:

| Retriever | hit@1 | hit@5 | hit@10 | mrr |
|---|---|---|---|---|
| grep | 0.16 [0.11, 0.21] | 0.46 [0.39, 0.53] | 0.61 [0.53, 0.67] | 0.29 [0.24, 0.34] |
| bm25 | 0.18 [0.13, 0.23] | 0.51 [0.44, 0.58] | 0.64 [0.57, 0.70] | 0.31 [0.26, 0.37] |

What these say:

- Both get you to the right file about two times in three, and to the right function
  about one time in four. Finding the function is the hard part.
- BM25 is not better than grep at finding the function. It treats `get_host` as one
  word, so a question about the "host" never matches it, while grep's substring match
  does. That is the case for splitting identifiers.
- On the curated questions, test code takes 41% (grep) to 61% (bm25) of the top-10
  slots. Tests mention the same words as the code they test, usually more often.
- For 175 of the 309 questions neither baseline has the right function in its top 10.

### Running it

```bash
git clone --depth 1 --branch 5.1 https://github.com/django/django
uv run atlas index django
uv run atlas eval check benchmarks/django-5.1      # gold answers exist, nothing leaks
uv run atlas eval run benchmarks/django-5.1        # scores every retriever
uv run atlas eval compare benchmarks/django-5.1 grep bm25
```

`eval run` refuses to score against a repo that isn't at the pinned commit, since the
gold answers are only valid there. Per-question results are saved under
[benchmarks/django-5.1/results](benchmarks/django-5.1/results). `eval compare` gives the
paired difference between two runs, which is the number to look at before claiming one
retriever beats another.

### Limits

- One codebase. Django is large and well documented; numbers will differ elsewhere.
- Commit subjects name the thing they fix more often than a newcomer would (37% of the
  words in the gold names appear in the question, against 28% for curated, counting
  inflected forms like "settings" for `setting`).
- A commit's gold answer is every function it touched, including the odd incidental one.
  That lowers scores for everything equally, so comparisons still hold.

## Layout

```
src/atlas/
  cli.py              command line entry point
  config.py           settings, read from ATLAS_* env vars
  parsing/
    model.py          what a parser returns for one file
    python.py         tree-sitter extractor for Python
  graph/
    resolver.py       references -> edges, across the whole repo
    queries.py        symbol search, callers, callees
  indexing/
    discover.py       file listing, content hashes, module names
    indexer.py        parse changed files, store, rebuild edges
  retrieval/
    documents.py      the text each symbol is searched by
    grep.py, bm25.py  baselines
  eval/
    benchmark.py      loading questions, resolving gold answers
    metrics.py        hit@k, mrr, bootstrap intervals
    runner.py         run a retriever, score it, save the run
    mine.py           questions from fix commits
  db/
    migrate.py        small SQL migration runner
    migrations/       numbered .sql files
benchmarks/
  django-5.1/         questions, gold answers, saved baseline runs
tests/
```

## License

MIT
