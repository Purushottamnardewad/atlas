# Atlas

Atlas indexes a git repository and helps you find your way around code you didn't write.
It reads Python and TypeScript, and is built to answer two kinds of questions:

1. **Where / how is X done?** e.g. "What stops a password reset link from being used twice?"
2. **What depends on this?** e.g. "What breaks if I change `parse_config`?"

Answers point at exact `file:line` ranges, and every citation is checked against the
indexed source by a program, not a model, before it is shown.

![An answer in the web UI: the checks it went through, statements with citations, and the cited lines open on the right](docs/images/ui-answer.png)

That question shares no word with `_make_hash_value`, the function that answers it. The
panel on the right is the text the citation was checked against.

## Results

Measured on Django 5.1 (2,788 files, 42,367 symbols), on questions nothing was tuned
against. Brackets are 95% intervals. The full tables are in
[docs/evaluation.md](docs/evaluation.md).

| | Atlas | Baseline |
|---|---|---|
| Right function in the top 10, questions that avoid its name (64) | 0.80 [0.69, 0.89] | 0.30 for BM25, 0.34 for grep |
| Right function in the top 10, subjects of real fix commits (90) | 0.72 [0.63, 0.81] | 0.27 for BM25, 0.37 for grep |
| Answers that cite the right code (64) | 0.80 [0.69, 0.89] | |
| ... when code the first draft says is missing is fetched (Sonnet 5.5) | 0.91 [0.83, 0.97] | 0.80 without |
| Citations in first drafts that pass the check (448) | 100% | |
| Questions about features Django lacks, declined (17) | 17 of 17 | |
| Search missed the right code and the answer hid that (13) | 0 of 13 | |
| Cost and time for one answer | $0.046, 7.4 s | |

And the dependency graph at its default setting, compared with an independent reference
finder (jedi for Python, the TypeScript compiler's own for TypeScript):

| Repository | Precision | Recall |
|---|---|---|
| httpx (Python, all 404 symbols) | 0.96 [0.91, 0.98] | 0.94 [0.92, 0.97] |
| Django (Python, 400 sampled symbols) | 0.99 [0.99, 1.00] | 0.92 [0.85, 0.96] |
| Hono (TypeScript, all 1,275 symbols) | 1.00 [0.99, 1.00] | 0.84 [0.80, 0.88] |

Three things in those numbers that I did not expect:

- **The answer step never does better than the search under it.** "Cites the right code"
  and "the right code was retrieved" are the same number on both halves of the benchmark.
  Better prompting would not move it. Better retrieval would, and the cheapest kind is to
  listen to the answer: when it says which method it was not shown, fetching that method
  and asking again recovered 8 of the 13 questions the search had missed.
- **Models almost never cite a line they were not shown.** None of 1,233 first-draft
  citations on the test half did, across three models down to the cheapest, and 1 of 919
  did for Opus over both halves. The check that earns its keep is the other one: about one answer in six names something its cited lines do not contain and is
  sent back.
- **TypeScript methods are found 43% of the time**, against 99% for everything else in
  the same repository. `(c) => c.json(...)` has no type written on it, and Atlas does not
  infer types.

What goes wrong, with the actual questions, is in [docs/failures.md](docs/failures.md).

## What is in it

```
git repo -> tree-sitter -> symbols + call/import graph --+
                 |                                       +--> Postgres (pgvector + BM25)
                 +--> chunks -> embeddings --------------+

question -> hybrid retrieval -> excerpts -> Claude -> citation check -> answer
             (or the graph, for "what depends on this")
```

- **Structure.** tree-sitter parses each file into symbols and into import, call,
  inheritance and reference edges. Every edge records how sure it is. Receiver types are
  worked out from annotations, constructions and return types, without running anything.
  One resolver serves both languages.
- **Retrieval.** BM25 written as a Postgres query over code-aware terms, vector search
  with pgvector over symbol-level chunks, and reciprocal rank fusion of the two.
  Incremental: an edit re-embeds the chunks that changed.
- **Answers.** Claude returns structured statements with line citations. A deterministic
  checker verifies every citation and every name against the repository, sends the draft
  back once if something fails, and drops what still fails. Questions with nothing close
  in the index are turned away before any model call.
- **Dependents.** Read from the graph, never from the model. Each one carries the
  confidence of the weakest edge on its path.
- **Evaluation.** 309 retrieval questions with a dev half and a held-out test half,
  paired bootstrap comparisons, 40 questions about things that are not there, a second
  model as judge with its verdicts read by hand, and graph precision and recall against
  jedi and the TypeScript compiler.
- **Serving.** A FastAPI server with a streamed answer endpoint, and a React UI over it.

Why each of these is the way it is: [docs/design.md](docs/design.md).

## Getting started

You need Python 3.12, [uv](https://docs.astral.sh/uv/), Docker and git. The web UI also needs Node 22.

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

`atlas ask` calls the Claude API and needs a key. Put it in `.env`, which git ignores:

```
ANTHROPIC_API_KEY=sk-ant-...
```

Indexing, search, `atlas impact` and the retrieval benchmark run without one.

## A five minute tour

This uses [httpx](https://github.com/encode/httpx), which is small enough to index and
embed in a minute or so. Only the last step costs anything. With more than one repository
indexed, add `-r httpx` to the commands after `index`.

```bash
git clone --depth 1 https://github.com/encode/httpx
uv run atlas index httpx                 # parse, build the graph
uv run atlas embed                       # vectors for search

uv run atlas symbols redirect --kind method
uv run atlas impact BaseClient._build_redirect_request
uv run atlas search "where are redirects followed"

uv run atlas ask "How does the client decide whether to follow a redirect?"   # a few cents
```

Or in the browser:

```bash
cd web && npm ci && npm run build && cd ..
uv run atlas serve                       # http://127.0.0.1:8000
```

The page can also add repositories itself: the **+** next to the repository menu takes a
folder on your machine or a git URL, and indexes and embeds it in the background.

## Indexing a repository

```console
$ git clone --depth 1 --branch 5.1 https://github.com/django/django
$ uv run atlas index django
django: indexed in 37.3s
  files       2788 seen, 2788 parsed, 0 unchanged, 0 removed
              1 with syntax errors (indexed as far as possible)
  symbols     42367
  chunks      44162
  imports     14229 edges
  inherits    8756 edges
  calls       82138 edges (48404 high, 19003 medium, 14731 low)
  references  32155 edges (25944 high, 6211 medium)
  call sites  166756: 78496 linked to code in this repo, 61908 external, 21203 ambiguous, 5149 unresolved
```

Files come from `git ls-files`, so anything in `.gitignore` is skipped. Running it again
only re-parses files whose content hash changed (about a second on Django when nothing
did). Chunks whose text comes out the same keep their embeddings, so editing one function
in a large file means re-embedding one chunk.

TypeScript needs nothing extra. `.ts`, `.tsx`, `.mts` and `.cts` files are picked up, in a
repository of their own or next to Python:

```console
$ git clone --depth 1 --branch v4.6.14 https://github.com/honojs/hono
$ uv run atlas index hono
hono: indexed in 5.7s
  files       356 seen, 356 parsed, 0 unchanged, 0 removed
  symbols     2544
  chunks      3259
  imports     1503 edges
  inherits    334 edges
  calls       15225 edges (12728 high, 1732 medium, 765 low)
  references  7129 edges (6868 high, 261 medium)
  call sites  25779: 5485 linked to code in this repo, 15384 external, 3593 ambiguous, 1317 unresolved
```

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
  medium httpx._transports.base.BaseTransport.handle_request  httpx/_client.py:1014
  medium httpx._models.Cookies.extract_cookies  httpx/_client.py:1022
```

## What depends on this

```console
$ uv run atlas impact django.utils.http.url_has_allowed_host_and_scheme --depth 2
function django.utils.http.url_has_allowed_host_and_scheme  django/utils/http.py:242-269
direct:
  high   imports django.contrib.auth.views  django/contrib/auth/views.py:24
  high   calls   django.contrib.auth.views.RedirectURLMixin.get_redirect_url  django/contrib/auth/views.py:48
  high   imports django.views.i18n  django/views/i18n.py:12
  high   calls   django.views.i18n.set_language  django/views/i18n.py:44
  ...
2 steps away:
  high   django.conf.urls.i18n  django/conf/urls/i18n.py:5  (imports django.views.i18n.set_language)
  high   django.contrib.auth.views.RedirectURLMixin.get_success_url  django/contrib/auth/views.py:41  (calls django.contrib.auth.views.RedirectURLMixin.get_redirect_url)
  medium django.contrib.auth.views.LoginView.get_context_data  django/contrib/auth/views.py:116  (calls django.contrib.auth.views.RedirectURLMixin.get_redirect_url)
  ...
16 symbols in 5 files, 9 in tests
```

`impact` walks the graph backwards from a symbol: what calls it, what mentions it, what
inherits from it, what imports it, then what depends on those. A few rules keep the
answer honest:

- Every dependent carries the confidence of the **weakest edge on its path**. One guess
  anywhere in a chain makes the whole chain a guess. `--confidence` sets the weakest
  link to accept (the default leaves out name-only matches).
- A class stands for its methods, and callers of a class count as dependents of its
  `__init__`, since nobody calls `__init__` by name.
- A property's getter and setter are one thing. So are other names defined twice in
  one place.
- The walk stops at a module that imports the symbol. Following on to everything that
  imports that module would be most of the repo.

![The Dependents tab: direct dependents of a function, with the importing line open](docs/images/ui-dependents.png)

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

Three retrievers: `keyword`, `vector` and `hybrid` (the default). How each works, and why
matches in test files get half weight, is in
[docs/design.md](docs/design.md#how-search-works).

## Asking questions

```console
$ uv run atlas ask "Where is the CSRF token from the form compared against the cookie?"
The comparison happens in `CsrfViewMiddleware._check_token`. It reads the cookie secret via
`self._get_secret(request)` and takes the form token from
`request.POST.get("csrfmiddlewaretoken", "")`. It then calls
`_does_token_match(request_csrf_token, csrf_secret)` and raises `RejectRequest` if they do
not match. [1][2][3]
`_does_token_match` unmasks the request token with `_unmask_cipher_token` when its length is
`CSRF_TOKEN_LENGTH`. It then compares it to the secret using `constant_time_compare`. [4][5]
...

[1] django/middleware/csrf.py:349-354  CsrfViewMiddleware._check_token
[2] django/middleware/csrf.py:365-368  CsrfViewMiddleware._check_token
[3] django/middleware/csrf.py:397-399  CsrfViewMiddleware._check_token
[4] django/middleware/csrf.py:143  csrf._does_token_match
[5] django/middleware/csrf.py:154-157  csrf._does_token_match
...
claude-opus-5-5, 1 call, 6,828 tokens in, 680 out, $0.041

$ uv run atlas ask "Where are GraphQL queries resolved?"
No answer: I looked for GraphQL schema, resolver or query-execution code and found none;
the excerpts only show Django ORM `resolve_expression` methods (e.g.
`Query.resolve_expression`, `WhereNode._resolve_node`), which resolve SQL expressions
rather than GraphQL queries.
```

Between the question and that output: route (search or graph), retrieve ten excerpts
with real line numbers, turn the question away if nothing is close, have Claude write
structured statements with citations, fetch the code it says it was not shown and ask
once more, check every citation and name without a model, send it back once if anything
failed, and drop what still fails. The steps in full are
in [docs/design.md](docs/design.md#how-an-answer-is-produced).

What the check proves is narrow: a citation points at real lines the model saw, and the
names in the statement are in those lines. It does not prove the statement describes the
lines correctly. That is measured separately, in
[docs/evaluation.md](docs/evaluation.md#answers).

## HTTP API

```bash
uv run atlas serve          # http://127.0.0.1:8000, interactive docs at /docs
```

| | |
|---|---|
| `GET /health` | is the server up, can it reach the database |
| `GET /repos` | indexed repositories, with file and symbol counts |
| `GET /repos/{repo}/search?q=...` | ranked symbols for a question. `k`, `retriever` |
| `GET /repos/{repo}/symbols?q=...` | symbols by part of a name |
| `GET /repos/{repo}/impact?symbol=...` | dependents from the graph. `depth`, `confidence` |
| `GET /repos/{repo}/source?path=...&start=&end=` | lines of a file, as indexed |
| `POST /repos/{repo}/ask` | a checked answer, as JSON |
| `POST /repos/{repo}/ask/stream` | the same answer, as server-sent events |
| `POST /repos` | add a repo: `{"path": ...}` or `{"url": ...}`, with `name` and `embed`. Returns a job |
| `POST /repos/{repo}/refresh` | index it again, pulling the latest commit first if Atlas cloned it |
| `DELETE /repos/{repo}` | drop it from the index, and delete the folder if Atlas cloned it |
| `GET /jobs`, `GET /jobs/{id}` | how far adding or refreshing has got |
| `DELETE /jobs/{id}` | stop a job |

```console
$ curl -sN localhost:8000/repos/django/ask/stream -H 'content-type: application/json' \
       -d '{"question": "Where is the session cookie set on the response?"}'
 0.0s  routed     {"mode": "search", "target": null}
 0.4s  retrieved  {"excerpts": [{"path": "django/contrib/sessions/middleware.py", ...}, ...]}
 0.4s  writing    {"attempt": 1, "model": "claude-opus-5-5"}
 5.8s  checked    {"attempt": 1, "statements": 4, "citations": 6, "failed_citations": 0,
                   "flagged_statements": 1, "passed": false}
 5.8s  writing    {"attempt": 2, "model": "claude-opus-5-5"}
10.4s  checked    {"attempt": 2, "statements": 4, "citations": 6, "failed_citations": 0,
                   "flagged_statements": 0, "passed": true}
10.4s  answer     {"status": "answered", "statements": [...], "usage": {...}}
```

(Times added, payloads shortened.) That run is one where the first draft named something
its cited lines did not contain and went back once.

The stream does not send the model's words as they are written, because that would show
text nobody has checked and then take some of it back. It sends what is known at each
moment, and the retrieved code is on screen in under half a second.
[More on that](docs/design.md#what-the-stream-sends), and on errors, disconnects and CORS.

There is no login and no rate limit, and every `ask` costs a few cents. The server binds
to 127.0.0.1 by default. Leave it there.

Adding, refreshing and removing repos reads folders and runs git, so those routes only
answer requests from this machine: the caller must be on a loopback address, the page
must have been loaded from `localhost` or `127.0.0.1`, and a POST must be JSON. That keeps
other sites open in the same browser out. `ATLAS_MANAGE_REPOS=false` turns them off.
A URL must be `https://` or ssh; git's other address types are refused.

## Web UI

A small React app over the API, in `web/`. Build it once and `atlas serve` serves it:

```bash
cd web && npm ci && npm run build && cd ..
uv run atlas serve          # the UI is at http://127.0.0.1:8000
```

The **+** next to the repository menu opens a sheet for managing repositories:

- **Add** a folder on this machine by its full path, or a git URL. A URL is cloned, latest
  commit only, into `.atlas/repos`; a private one works if your git login already reaches
  it. Indexing takes seconds; building vectors takes about a minute per 4,000 functions,
  and can be left out for keyword search only. Progress shows as it goes, and Stop works
  at any point. None of it calls the Claude API.
- **Refresh** indexes a repo again. For one Atlas cloned, it pulls the latest commit first.
- **Remove** drops a repo from the index after asking. A folder Atlas cloned is deleted;
  any other folder, including one you cloned into `.atlas/repos` by hand, is left alone.

One job runs at a time. A repo counts as embedded only once every function has a vector,
so it uses keyword search until then.

Three tabs:

- **Ask** sends a question to `/ask/stream` and shows each stage as it arrives: how the
  question was read, how much code was found, the model writing, and how the check went,
  including a failed first draft. Then the statements that passed, each with its
  citations. A statement the checker was unsure about is marked, with the names that are
  not in its cited lines underlined.
- **Search** is the retrieval step on its own: ranked symbols, no model, free.
- **Dependents** reads the graph for one symbol, with names completed as you type. A name
  that fits several symbols lists them to pick from.

Every `file:line` anywhere in the page opens those lines in a panel on the right, read
from the index through `/source`, so what you see is the text the citation was checked
against. Clicking through the citations is the point of the page: the answer is only as
good as the lines under it, and they are one click away. The panel colours Python and
TypeScript, and Escape closes it.

While a question is out, Ask becomes **Stop**. Stopping closes the stream, and the server
makes no model call after the one already under way, which is still billed. An answer
copies as plain text with its citations, and the panel copies its `path:lines`. The tabs
take the arrow keys. The page follows the system's light or dark setting.

To work on the UI, run the two servers side by side. The Vite dev server passes API
calls on to `atlas serve`, so there is no CORS to set up:

```bash
uv run atlas serve          # terminal 1
cd web && npm run dev       # terminal 2, http://localhost:5173
npm test                    # in web/: the stream reader, and the page against a fake server
```

Every answer is kept in the browser's local storage, newest first, up to 100 across
repositories. A reload comes back to the last one, and **Earlier questions** opens any of
them again without asking. Asking the same question again replaces the kept answer. If
the repository has been indexed again since, the answer says its cited lines may have
moved. Nothing is stored on the server, so another browser starts empty, and a question
still running when the page reloads is lost, though the call already made is billed.

A question about something the repository does not have is turned away before any model
is called:

![A question about Kafka, declined with no model call](docs/images/ui-declined.png)

## Limits

The ones that matter most. The rest are in
[docs/evaluation.md](docs/evaluation.md#limits).

- **Django is in the model's training data.** The checks tie every statement to lines the
  model was shown, but the model still knows where things are. A private codebase would
  be the real test and has not been run.
- **One follow-up fetch, by name.** When search brings back a caller and not the function
  itself, the answer says so and the function is fetched. That works when the answer
  names it, or names its class, whose two top-ranked methods then come along. When it
  names nothing, the answer still stops there. Measured with Sonnet 5.5 and Haiku 5.5,
  not with Opus 5.5, and the class part only on Haiku's dev half.
- **TypeScript method calls on inferred types are missed**, so `impact` on a method that
  mostly arrives as a callback argument lists too few dependents. Plain JavaScript is not
  indexed at all.
- **TypeScript has graph numbers only.** There is no question benchmark for a TypeScript
  repository.
- **Small question sets.** 62 to 93 questions per half. The intervals are wide and are
  printed next to every number for that reason.
- **One codebase for retrieval and answers, one embedding model, one judge.**

## Layout

```
src/atlas/
  cli.py              command line entry point
  config.py           settings, read from ATLAS_* env vars
  parsing/
    model.py          what a parser returns for one file
    python.py         tree-sitter extractor for Python
    typescript.py     and for TypeScript and TSX
    names.py          builtins and globals of both languages
  graph/
    resolver.py       references -> edges, across the whole repo
    impact.py         what depends on a symbol
    queries.py        symbol search, callers, callees
  indexing/
    discover.py       file listing, content hashes, module names
    chunker.py        symbols -> chunks and their keyword terms
    indexer.py        parse changed files, store, rebuild edges
    tsproject.py      tsconfig paths and workspace packages -> which file an import means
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
  answer/
    excerpts.py       the code put in front of the model, with real line numbers
    prompt.py         what the model is told
    claude.py         the one place that calls the Claude API
    verify.py         checking citations and names against the repository
    route.py          search question or dependency question
    pipeline.py       route, retrieve, gate, write, fetch, check, repair, settle
  api/
    app.py            FastAPI routes, the event stream
    manage.py         adding, refreshing and removing repos, as background jobs
    schemas.py        what the API returns
  eval/
    benchmark.py      loading questions, resolving gold answers
    metrics.py        hit@k, mrr, bootstrap intervals
    runner.py         run a retriever, score it, save the run
    mine.py           questions from fix commits
    impact.py         dependents according to jedi or the TypeScript compiler, and scoring
    answers.py        asking the benchmark's questions for real and scoring the answers
    judge.py          a second model reads each statement against its cited lines
  db/
    migrate.py        small SQL migration runner
    migrations/       numbered .sql files
web/
  src/api.ts          the API's shapes and calls, the event stream
  src/sse.ts          server-sent events over fetch
  src/askState.ts     where an answer has got to
  src/history.ts      answers kept in the browser across reloads
  src/highlight.ts    colours for Python and TypeScript in the source panel
  src/components/     the three tabs, the answer, the source panel, the repositories sheet
benchmarks/
  django-5.1/         questions, gold answers, saved runs, impact gold
  httpx/              impact gold
  hono/               impact gold for TypeScript
  tools/ts-references the script that asks the TypeScript language service
docs/
  design.md           how search, answers and the graph work, and why
  evaluation.md       every measurement, and its limits
  failures.md         the misses, with the questions behind them
tests/
```

## License

MIT
