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
- [ ] Python parsing and symbol graph
- [ ] Eval harness and baselines
- [ ] Chunking, embeddings, hybrid retrieval
- [ ] Impact analysis
- [ ] Grounded answers with verified citations
- [ ] API
- [ ] Web UI
- [ ] TypeScript support

## Getting started

You need Python 3.12, [uv](https://docs.astral.sh/uv/) and Docker.

```bash
make install    # create the venv and install dependencies
make up         # start postgres with pgvector on localhost:5433
make migrate    # apply the schema
make test
```

The database listens on 5433 so it doesn't clash with a Postgres already running on 5432.
To change that, copy `.env.example` to `.env` and edit it.

## Layout

```
src/atlas/
  cli.py            command line entry point
  config.py         settings, read from ATLAS_* env vars
  db/
    migrate.py      small SQL migration runner
    migrations/     numbered .sql files
tests/
```

## License

MIT
