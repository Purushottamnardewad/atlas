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
- [ ] Eval harness and baselines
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
  db/
    migrate.py        small SQL migration runner
    migrations/       numbered .sql files
tests/
```

## License

MIT
