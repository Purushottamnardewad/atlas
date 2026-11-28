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
                 |                                       +--> Postgres (pgvector + BM25)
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
- [x] Chunking, embeddings, hybrid retrieval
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

Vector search needs an embedding model. The default runs on your machine and needs a few
more packages (PyTorch among them), which are kept out of the base install:

```bash
uv sync --extra local
```

## Indexing a repository

```console
$ git clone --depth 1 --branch 5.1 https://github.com/django/django
$ uv run atlas index django
django: indexed in 24.3s
  files    2788 seen, 2788 parsed, 0 unchanged, 0 removed
           1 with syntax errors (indexed as far as possible)
  symbols  42367
  chunks   44162
  imports  14224 edges
  inherits 8753 edges
  calls    83091 edges (48194 high, 16165 medium, 18732 low)
  call sites  166763: 78454 linked to code in this repo, 53199 external, 28618 ambiguous, 6492 unresolved
```

Files come from `git ls-files`, so anything in `.gitignore` is skipped. Running it again
only re-parses files whose content hash changed (about a second on Django when nothing
did).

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

## Searching

```console
$ uv run atlas embed          # once per repo, and after changes. about 10 minutes for Django
$ uv run atlas search "what stops a password reset link from being used twice"
method   django.contrib.auth.forms.PasswordResetForm.save  django/contrib/auth/forms.py:419-462
class    django.contrib.auth.tokens.PasswordResetTokenGenerator  django/contrib/auth/tokens.py:8-129
method   django.contrib.auth.tokens.PasswordResetTokenGenerator._make_hash_value  django/contrib/auth/tokens.py:98-122
...
```

The answer there is the third result: `_make_hash_value` mixes the current password hash
into the token, so the token dies when the password changes. Nothing in the question
shares a word with that function's name.

Search runs over **chunks**. A chunk is one symbol's own lines, with nested definitions
cut out (a class is its header, docstring and attributes, each method is a chunk of its
own), so no line is stored twice. Symbols longer than about 1,500 characters are split
into pieces of similar size. Three ways to search them:

**`keyword`** is BM25, computed in Postgres over an ordinary inverted-index table.
Postgres' built-in full-text ranking has no idea how rare a word is, which is most of
what makes BM25 work on plain-English questions, so the scoring is written out as a
query instead. The terms are code-aware:

- identifiers are split, so `get_host` is also `get` and `host`
- words are stemmed, so "hashed" in a question meets `hash` in the code
- each chunk is indexed together with its file path and qualified name, because a
  function body often never says what it is called

**`vector`** embeds each chunk (with its path and qualified name in front) and finds the
nearest ones with pgvector. The model is pluggable: `local:<model>` for anything
sentence-transformers can load, `openai:<model>` for any server that speaks the OpenAI
embeddings API, and `hashing` for a model-free stand-in used by the tests. Set it with
`ATLAS_EMBEDDER`. The default is `BAAI/bge-small-en-v1.5`, small enough to embed Django
in ten minutes on a laptop GPU. The hosted adapter is covered by tests against a fake
server but has not been run against a real API.

**`hybrid`** runs both and merges the two rankings with reciprocal rank fusion. It is the
default.

All three give matches in test files half the weight of matches elsewhere. Tests repeat
the vocabulary of the code they test, usually more densely, and without this they take
about half of the top ten. The `-all` variants (`keyword-all`, `vector-all`,
`hybrid-all`) switch that off.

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

### Results

Questions are split in half by a hash of their id. Every choice about how search works
was made looking only at the **dev** half. The numbers below are from the **test** half,
which nothing was tuned against.

Right function in the top results, curated (64 questions):

| Retriever | hit@1 | hit@5 | hit@10 | mrr |
|---|---|---|---|---|
| grep | 0.09 [0.03, 0.17] | 0.30 [0.19, 0.42] | 0.34 [0.22, 0.47] | 0.16 [0.09, 0.24] |
| bm25 | 0.08 [0.02, 0.14] | 0.17 [0.08, 0.27] | 0.30 [0.19, 0.42] | 0.13 [0.07, 0.20] |
| keyword-all | 0.11 [0.05, 0.19] | 0.34 [0.23, 0.47] | 0.45 [0.34, 0.58] | 0.20 [0.13, 0.28] |
| keyword | 0.27 [0.16, 0.38] | 0.50 [0.38, 0.62] | 0.61 [0.48, 0.72] | 0.36 [0.27, 0.46] |
| vector-all | 0.20 [0.11, 0.31] | 0.61 [0.48, 0.72] | 0.70 [0.59, 0.81] | 0.37 [0.28, 0.46] |
| vector | 0.39 [0.27, 0.52] | 0.70 [0.59, 0.80] | 0.84 [0.75, 0.92] | 0.53 [0.43, 0.63] |
| hybrid-all | 0.20 [0.11, 0.31] | 0.56 [0.44, 0.67] | 0.70 [0.59, 0.81] | 0.35 [0.27, 0.44] |
| **hybrid** | 0.34 [0.23, 0.47] | 0.70 [0.59, 0.81] | 0.80 [0.69, 0.89] | 0.50 [0.40, 0.59] |

Right function in the top results, commits (90 questions):

| Retriever | hit@1 | hit@5 | hit@10 | mrr |
|---|---|---|---|---|
| grep | 0.10 [0.04, 0.17] | 0.27 [0.18, 0.36] | 0.37 [0.27, 0.47] | 0.17 [0.11, 0.24] |
| bm25 | 0.09 [0.03, 0.16] | 0.19 [0.11, 0.27] | 0.27 [0.18, 0.36] | 0.13 [0.07, 0.19] |
| keyword-all | 0.16 [0.08, 0.23] | 0.50 [0.40, 0.60] | 0.60 [0.50, 0.70] | 0.30 [0.23, 0.38] |
| keyword | 0.34 [0.24, 0.43] | 0.64 [0.54, 0.74] | 0.72 [0.62, 0.81] | 0.47 [0.37, 0.55] |
| vector-all | 0.13 [0.07, 0.20] | 0.41 [0.31, 0.51] | 0.47 [0.37, 0.57] | 0.25 [0.18, 0.32] |
| vector | 0.26 [0.17, 0.34] | 0.54 [0.44, 0.64] | 0.63 [0.53, 0.73] | 0.39 [0.30, 0.47] |
| hybrid-all | 0.18 [0.10, 0.26] | 0.49 [0.39, 0.59] | 0.60 [0.50, 0.70] | 0.31 [0.23, 0.38] |
| **hybrid** | 0.29 [0.20, 0.38] | 0.61 [0.51, 0.71] | 0.72 [0.63, 0.81] | 0.44 [0.36, 0.52] |

Right file in the top 10:

| Retriever | curated | commits |
|---|---|---|
| grep | 0.59 [0.47, 0.70] | 0.62 [0.52, 0.71] |
| bm25 | 0.72 [0.61, 0.83] | 0.58 [0.48, 0.68] |
| keyword | 0.95 [0.89, 1.00] | 0.91 [0.86, 0.97] |
| vector | 1.00 [1.00, 1.00] | 0.91 [0.84, 0.97] |
| **hybrid** | 0.98 [0.95, 1.00] | 0.96 [0.91, 0.99] |

`grep` ranks symbols by how many of the question's keywords they contain. `bm25` is
Okapi BM25 over the raw text of each symbol with plain word tokens, the textbook
baseline. The rest are described under [Searching](#searching).

What the numbers say, using paired differences on the same questions (`atlas eval
compare`) for anything called a difference:

- **Hybrid against the BM25 baseline**: right function in the top 10 goes from 0.30 to
  0.80 on curated and from 0.27 to 0.72 on commits. Paired gain +0.50 [+0.38, +0.62]
  and +0.46 [+0.36, +0.56].
- **The two tracks want different things.** Curated questions avoid the answer's name,
  and there vector search is far ahead of keyword search (0.84 against 0.61). Commit
  subjects tend to name what they fix, and there keyword search is ahead (0.72 against
  0.63).
- **Hybrid is the safe choice, not the best one everywhere.** It is level with the
  better of the two on each track: no different from vector on curated (-0.05
  [-0.16, +0.05]) and no different from keyword on commits (+0.00 [-0.08, +0.08]),
  while clearly better than the weaker one in both cases. Neither single method manages
  that.
- **Code-aware terms matter for keyword search**: `keyword-all` against `bm25` is +0.16
  [+0.03, +0.28] on curated and +0.33 [+0.23, +0.43] on commits.
- **The largest single step is weighting tests down**: +0.16 and +0.12 for keyword
  search, similar for the others. Read the caveat below before quoting it.

Each query takes about 35 ms for keyword, 30 ms for vector and 110 ms for hybrid on a
laptop, including embedding the question.

### Running it

```bash
git clone --depth 1 --branch 5.1 https://github.com/django/django
uv run atlas index django
uv run atlas embed
uv run atlas eval check benchmarks/django-5.1      # gold answers exist, nothing leaks
uv run atlas eval run benchmarks/django-5.1 --split test
uv run atlas eval compare benchmarks/django-5.1 bm25 hybrid --split test
```

`eval run` refuses to score against a repo that isn't at the pinned commit, since the
gold answers are only valid there. Per-question results are saved under
[benchmarks/django-5.1/results](benchmarks/django-5.1/results). `eval compare` gives the
paired difference between two runs, which is the number to look at before claiming one
retriever beats another.

### Limits

- **The test-weighting gain is flattered by this benchmark.** No gold answer is in a test
  file: the curated questions ask about implementation, and the commits track excludes
  test files when it picks gold functions. So pushing tests down can only help here, and
  the benchmark cannot show what it costs when the thing you want is a test. The `-all`
  rows are the numbers without it.
- One embedding model. A larger or code-specific one would probably do better; the small
  one was chosen because it embeds 44,000 chunks in ten minutes on a laptop.
- The dev and test halves have 62 to 93 questions each, so the intervals are wide.
  Settings like the fusion constant were left at their usual values because the dev half
  could not tell the alternatives apart.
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
    chunker.py        symbols -> chunks and their keyword terms
    indexer.py        parse changed files, store, rebuild edges
  embedding/
    local.py          sentence-transformers models
    remote.py         OpenAI-compatible servers
    hashing.py        model-free stand-in
    store.py          vectors into Postgres, one index per model
  retrieval/
    text.py           identifier splitting, stemming
    keyword.py        BM25 as a Postgres query
    vector.py         pgvector search
    hybrid.py         reciprocal rank fusion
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
