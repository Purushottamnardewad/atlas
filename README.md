# Atlas

Atlas indexes a Python or TypeScript git repository so you can ask questions about code you
didn't write. It answers "where is X done?" from a search and "what breaks if I change X?"
from a call graph. Every `file:line` it cites is checked against the indexed source by a
program, not a model, before you see it.

It's for developers finding their way around an unfamiliar codebase. It runs on your
machine with a local Postgres. Only `atlas ask` and the Ask tab call a paid API.

![An answer in the web UI: the checks it went through, statements with citations and the cited lines open on the right](docs/images/ui-answer.png)

## Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Docker, for Postgres with pgvector
- git
- Node 22, only for the web UI
- An Anthropic API key, only for `atlas ask` and the Ask tab

## Install

```bash
git clone https://github.com/Purushottamnardewad/atlas.git
cd atlas
make install            # uv sync: creates .venv with all dependencies
make up                 # starts Postgres with pgvector on localhost:5433
make migrate            # creates the tables
uv sync --extra local   # the default embedding model (pulls in PyTorch)
```

Vector search needs that last step. Skip it if you only want keyword search and the graph.
You can also set `ATLAS_EMBEDDER=hashing` to run vector search without a model.

To use `atlas ask`, put your key in `.env` in the project root. git ignores this file.

```
ANTHROPIC_API_KEY=sk-ant-...
```

Check that everything works:

```bash
make test
```

Tests that need the database are skipped when Postgres isn't running.

When you're done, `make down` stops the database. Your index stays in a Docker volume for
next time.

## Quickstart

This indexes [httpx](https://github.com/encode/httpx), which is small enough to index and
embed in about a minute. Everything except the last command is free.

```bash
git clone --depth 1 https://github.com/encode/httpx
uv run atlas index httpx      # parse files, build the graph
uv run atlas embed            # vectors for search

uv run atlas symbols redirect --kind method
uv run atlas callers BaseClient._build_redirect_request
uv run atlas impact BaseClient._build_redirect_request
uv run atlas search "where are redirects followed"

uv run atlas ask "How does the client decide whether to follow a redirect?"   # a few cents
```

Once you have more than one repository indexed, add `-r <name>` to every command after
`index`.

Here is what `ask` prints, from a run against Django:

```console
$ uv run atlas ask "Where is the CSRF token from the form compared against the cookie?"
The comparison happens in `CsrfViewMiddleware._check_token`. It reads the cookie secret via
`self._get_secret(request)` and takes the form token from
`request.POST.get("csrfmiddlewaretoken", "")`. ...

[1] django/middleware/csrf.py:349-354  CsrfViewMiddleware._check_token
[2] django/middleware/csrf.py:365-368  CsrfViewMiddleware._check_token
...
claude-opus-5-5, 1 call, 6,828 tokens in, 680 out, $0.041
```

If nothing in the index is close to the question, Atlas says so and makes no model call.

## Web UI

Build the UI once and `atlas serve` serves it:

```bash
make web      # npm ci and npm run build in web/
make serve    # http://127.0.0.1:8000
```

The page has three tabs:

- **Ask** shows each stage of an answer as it happens, then the statements that passed with
  their citations. The Ask button turns into **Stop** while a question runs.
- **Search** runs retrieval on its own. No model, no cost.
- **Dependents** reads the graph for one symbol, with names completed as you type.

Click any `file:line` to open those lines in a side panel. It shows the indexed text the
citation was checked against.

The **+** next to the repository menu adds a repository from a folder path or a git URL.
Atlas indexes and embeds it in the background and shows progress with a Stop button. You
can refresh or remove repositories from the same place. None of this calls the Claude API.

To work on the UI with hot reload, use two terminals:

```bash
uv run atlas serve       # terminal 1
cd web && npm run dev    # terminal 2, http://localhost:5173
```

Run `npm test` in `web/` for the UI tests.

![The Dependents tab: direct dependents of a function, with the importing line open](docs/images/ui-dependents.png)

## Commands

| Command | What it does |
|---|---|
| `atlas index <path>` | Parse a repository and build its graph. `--name` sets its name. Re-runs only re-parse changed files |
| `atlas embed` | Compute vectors for chunks that don't have one. Safe to stop and run again |
| `atlas repos` | List indexed repositories |
| `atlas symbols <text>` | Find symbols by part of their name. `--kind module\|class\|function\|method` |
| `atlas callers <symbol>` | What calls this function, method or class |
| `atlas callees <symbol>` | What this function, method or class calls |
| `atlas impact <symbol>` | What depends on it, directly and through other code. `--depth` (default 2), `--confidence high\|medium\|low` (default medium) |
| `atlas search <question>` | Ranked code for a question. `--retriever keyword\|vector\|hybrid` (default hybrid) |
| `atlas ask <question>` | A checked answer from Claude. `--mode search\|impact\|auto`, `--model` |
| `atlas serve` | HTTP API and web UI. `--host` (default 127.0.0.1), `--port` (default 8000) |
| `atlas db migrate`, `atlas db status` | Apply or list schema migrations |
| `atlas eval ...` | Benchmarks. See [docs/evaluation.md](docs/evaluation.md) |

A symbol can be a full qualified name or the end of one, like `Client.send`. Run any
command with `--help` to see all its options.

## Configuration

Atlas reads settings from environment variables or from `.env` in the directory you run it
from. Copy `.env.example` to start. Everything has a working default.

| Variable | Default | What it does |
|---|---|---|
| `ANTHROPIC_API_KEY` | none | Needed for `atlas ask` and the Ask tab |
| `ATLAS_ANSWER_MODEL` | `claude-opus-5-5` | Claude model that writes answers |
| `ATLAS_ANSWER_EFFORT` | model default | How hard the model thinks: `low`, `medium`, `high` |
| `ATLAS_DATABASE_URL` | `postgresql://atlas:atlas@localhost:5433/atlas` | Postgres connection |
| `ATLAS_DB_PORT` | `5433` | Host port Docker maps Postgres to. Change `ATLAS_DATABASE_URL` to match |
| `ATLAS_EMBEDDER` | `local:BAAI/bge-small-en-v1.5` | `local:<model>`, `openai:<model>` or `hashing` |
| `ATLAS_EMBEDDING_BASE_URL` | `https://api.openai.com/v1` | For `openai:<model>`. Any server with the same API works |
| `ATLAS_EMBEDDING_API_KEY` | none | For `openai:<model>` |
| `ATLAS_MIN_SIMILARITY` | tuned per embedder | Questions with nothing closer than this get no answer |
| `ATLAS_CORS_ORIGINS` | `[]` | JSON list of origins allowed to call the API. The bundled UI doesn't need it |
| `ATLAS_API_POOL_SIZE` | `8` | Database connections the server keeps open |
| `ATLAS_WEB_DIR` | `web/dist` | Where `atlas serve` looks for the built UI |
| `ATLAS_MANAGE_REPOS` | `true` | Set to `false` to stop the API adding, refreshing and removing repos |
| `ATLAS_CLONE_DIR` | `.atlas/repos` | Where repos added by git URL are cloned |

## HTTP API

`atlas serve` also exposes the API. Interactive docs are at `http://127.0.0.1:8000/docs`.

| Route | What it does |
|---|---|
| `GET /health` | Server is up and can reach the database |
| `GET /repos` | Indexed repositories with file and symbol counts |
| `GET /repos/{repo}/search?q=...` | Ranked symbols. `k`, `retriever` |
| `GET /repos/{repo}/symbols?q=...` | Symbols by part of a name |
| `GET /repos/{repo}/impact?symbol=...` | Dependents from the graph. `depth`, `confidence` |
| `GET /repos/{repo}/source?path=...&start=&end=` | Lines of a file as indexed |
| `POST /repos/{repo}/ask` | A checked answer as JSON |
| `POST /repos/{repo}/ask/stream` | The same answer as server-sent events |
| `POST /repos` | Add a repo: `{"path": ...}` or `{"url": ...}`, with optional `name` and `embed`. Returns a job |
| `POST /repos/{repo}/refresh` | Index again. Pulls first if Atlas cloned it |
| `DELETE /repos/{repo}` | Drop it from the index. Deletes the folder only if Atlas cloned it |
| `GET /jobs`, `GET /jobs/{id}` | Progress of add and refresh jobs |
| `DELETE /jobs/{id}` | Stop a job |

```bash
curl -sN localhost:8000/repos/httpx/ask/stream -H 'content-type: application/json' \
     -d '{"question": "Where are redirects followed?"}'
```

The stream sends an event as each stage finishes: routed, retrieved, writing, checked and
answer. It doesn't stream the model's text as it's written because that text hasn't been
checked yet.

## How it works

```
git repo -> tree-sitter -> symbols + call/import graph --+
                 |                                       +--> Postgres (pgvector + BM25)
                 +--> chunks -> embeddings --------------+

question -> hybrid retrieval -> excerpts -> Claude -> citation check -> answer
             (or the graph, for "what depends on this")
```

- **Indexing.** tree-sitter parses each file into symbols and into import, call,
  inheritance and reference edges. Each edge records how sure it is.
- **Search.** BM25 as a Postgres query plus pgvector search, merged with reciprocal rank
  fusion.
- **Answers.** Claude returns statements with line citations. A checker confirms that each
  citation points at lines the model was shown and that the names in the statement appear
  there. A failing draft goes back once. Whatever still fails is dropped.
- **Dependents.** Read from the graph, never from the model. Each one carries the
  confidence of the weakest edge on its path.

On Django 5.1, for held-out questions that avoid the target function's name, the right
function is in the top 10 results 80% of the time. BM25 gets 30% and grep gets 34%. One
answer costs about $0.05 and takes about 7 seconds. The full numbers are in
[docs/evaluation.md](docs/evaluation.md), the misses in [docs/failures.md](docs/failures.md)
and the design reasoning in [docs/design.md](docs/design.md).

## Gotchas and limitations

- **Every `ask` costs money.** About $0.05 with the default model. Stop in the UI prevents
  further calls. The call already running is still billed.
- **No login and no rate limit.** The server binds to 127.0.0.1. Keep it there. The routes
  that add, refresh and remove repos only accept requests from this machine.
- **The repository must be a git repo.** Atlas lists files with `git ls-files`. Ignored
  files are skipped. A plain folder needs `git init` first.
- **Embedding big repos takes a while.** About 10 minutes for Django. Until every chunk has a
  vector the web UI treats the repo as keyword-only.
- **Git URLs must be `https://` or ssh.** Private repos work if your git login already has
  access. Clones are shallow, latest commit only.
- **Removing a repo is only in the web UI and the API.** There is no CLI command for it.
- **Answer history lives in your browser.** Up to 100 answers in local storage. Another
  browser starts empty.
- **TypeScript method calls on inferred types are missed.** A method that mostly arrives
  through a callback like `(c) => c.json(...)` gets too few dependents from `impact`.
- **Plain JavaScript isn't indexed.** Only `.py`, `.ts`, `.tsx`, `.mts` and `.cts` files.
- **The benchmarks use Django, which is in the model's training data.** Results on a
  private codebase haven't been measured.

## Project layout

```
src/atlas/
  cli.py          command line entry point
  config.py       settings from ATLAS_* env vars
  parsing/        tree-sitter extractors for Python and TypeScript
  graph/          references to edges, impact, callers and callees
  indexing/       file discovery, chunking, incremental indexing
  embedding/      local, OpenAI-compatible and hashing embedders
  retrieval/      BM25, vector and hybrid search, grep and BM25 baselines
  answer/         excerpts, prompt, the Claude call, citation checker, pipeline
  api/            FastAPI routes, event stream, repo management jobs
  eval/           benchmark runner, metrics, answer scoring, judge
  db/             migration runner and numbered .sql migrations
web/              React and Vite UI
benchmarks/       questions and gold answers for Django, httpx and Hono
docs/             design, evaluation and failure write-ups
tests/            pytest suite
```

## License

MIT
