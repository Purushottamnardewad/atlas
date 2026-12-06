# Atlas

Atlas indexes a git repository and helps you find your way around code you didn't write.
It reads Python and TypeScript, and is built to answer two kinds of questions:

1. **Where / how is X done?** e.g. "Where is payment retry handled?"
2. **What depends on this?** e.g. "What breaks if I change `parse_config`?"

Answers point at exact `file:line` ranges, and every citation is checked against the
indexed source before it is shown.

## How it works

```
git repo -> tree-sitter -> symbols + call/import graph --+
                 |                                       +--> Postgres (pgvector + BM25)
                 +--> chunks -> embeddings --------------+

question -> hybrid retrieval -> excerpts -> Claude -> citation check -> answer
             (or the graph, for "what depends on this")
```

- **Structure**: tree-sitter parses each file into symbols, plus import, call and
  inheritance edges between them.
- **Retrieval**: keyword search and vector search over symbol-level chunks, fused.
- **Answers**: Claude writes a few statements from the code the search found, each with
  the lines that show it. A program then checks every citation against the repository,
  sends the answer back once if something fails, and drops what still fails. When the
  code isn't there, the answer is that it isn't there.
- **Impact questions**: answered by walking the graph backwards from the symbol. The model
  explains the result, it doesn't make up the dependents.
- **Evaluation**: a benchmark on a real open-source repo, compared against grep,
  keyword-only and vector-only baselines.

## Status

Python and TypeScript (including TSX) are indexed. Plain JavaScript is not.

- [x] Project setup, Postgres + pgvector, migrations, CI
- [x] Python parsing and symbol graph
- [x] Eval harness and baselines
- [x] Chunking, embeddings, hybrid retrieval
- [x] Impact analysis
- [x] Grounded answers with verified citations
- [x] HTTP API
- [x] Web UI
- [x] TypeScript support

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

What happens between the question and that output:

1. **Route.** A question that asks about dependents and names a symbol the index knows
   ("What depends on `Paginator.page`?") goes to the graph. Everything else goes to
   search. A name that matches several symbols gets the list back instead of a guess.
2. **Retrieve.** The top ten symbols from hybrid search, as excerpts: the symbol's own
   lines, each with its real line number, and a note wherever lines were left out. For a
   dependency question the excerpts are the target and a few lines around each place
   that uses it, and the list of dependents comes from the graph, not the model.
3. **Gate.** If the closest chunk in the index is further from the question than any
   answerable question on the dev half was, stop here. No model call.
4. **Write.** Claude returns JSON: whether the excerpts answer the question, a few
   statements each with file and line citations, and what it could not find. The shape
   is enforced by the API, so there is nothing to parse out of prose.
5. **Check.** For every citation: the file exists, the lines exist, and every line was
   in an excerpt the model was shown. Then every identifier the statement puts in
   backticks has to occur in the lines cited for it (or be the name of the function
   those lines are in). No model is involved in this step.
6. **Repair, once.** If anything failed, the model gets the same question again with
   its failures listed. The better of the two drafts is kept.
7. **Settle.** Citations that still fail are removed, a statement left with none is
   dropped, and a statement that names something its lines don't contain is shown with
   a warning. If nothing is left, the answer is "no answer".

Claude's own citations feature was the obvious alternative. It guarantees that a quoted
span exists in a document, which is weaker than what step 5 checks, and the API does not
allow it together with structured output. So the citations here are plain line numbers,
and checking them is this project's job.

What the check proves is narrow, and worth being exact about: a citation points at real
lines the model saw, and the names in the statement are in those lines. It does not
prove the statement describes the lines correctly. That is measured separately, below.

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

**The stream does not send the model's words as they are written.** That is the usual
thing to stream, and here it would mean showing text nobody has checked, then taking
some of it back a few seconds later. So the stream carries what is known to be true at
each moment: where the question was routed, which code was retrieved (useful to look at
while waiting, since it is on screen in under half a second), how the check went, and
then the statements that passed. An answer takes 7 seconds on average, about 10 when it
goes back for a second try.

Some choices worth knowing about:

- Errors before the stream starts (no such repo, no API key, nothing embedded) are
  ordinary status codes. After that the status line is gone, so a failure is an `error`
  event in place of `answer`.
- If the reader disconnects, the model call already in flight still finishes. It is paid
  for either way.
- `/source` reads the index, not the disk, so it shows the lines the citations were
  checked against even if the working tree has moved on.
- `impact` on a name several symbols share returns 409 with the candidates.
- Search and impact need no API key. `ask` returns 503 and says so if there is none.
- There is no login and no rate limit, and every `ask` costs a few cents. The server
  binds to 127.0.0.1 by default. Leave it there.
- Browsers on another origin are refused unless `ATLAS_CORS_ORIGINS` lists them. The web
  UI below does not need this: it is served from the same origin.

## Web UI

A small React app over the API, in `web/`. Build it once and `atlas serve` serves it:

```bash
cd web && npm ci && npm run build && cd ..
uv run atlas serve          # the UI is at http://127.0.0.1:8000
```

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
good as the lines under it, and they are one click away.

To work on the UI, run the two servers side by side. The Vite dev server passes API
calls on to `atlas serve`, so there is no CORS to set up:

```bash
uv run atlas serve          # terminal 1
cd web && npm run dev       # terminal 2, http://localhost:5173
npm test                    # in web/: the stream reader, and the page against a fake server
```

The page keeps no history. Reloading loses the answer on screen, and asking again pays
for it again.

## How the call graph is built

Python can't be resolved exactly without running it, so every edge records how it was
found instead of pretending to be certain:

| Confidence | Meaning |
|---|---|
| `high` | The name was followed through scopes and imports (including re-exports and `import *`) to a definition, or the method is defined on the class `self` belongs to. |
| `medium` | Needed inheritance, or a type that was worked out for the receiver (see below). |
| `low` | Receiver unknown. Only the method name matched, and at most three methods in the repo have that name. |

There are four kinds of edge: `calls`, `imports`, `inherits`, and `references` for a name
that is read without being called: a class in a type annotation, a function passed as a
callback, a property being read or assigned.

Where the receiver of a call is not a plain name, its type is worked out from what the
code says, never by running anything:

- an annotation on a parameter or variable, `x = Thing()`, `with Thing() as x`
- an instance attribute, from `self.session = Session()` in a method, a class-level
  `session: Session`, or `self.client = client` where the parameter is annotated
- a function's return annotation, or what every `return` in it constructs when there is
  none. That carries through chains: in `make_client().get(url).json()` each step is
  resolved from what the previous one returns.

Calls into the standard library and third-party packages produce no edge, and when a
receiver is known to be an outside type no guess is made. Name-only matching is skipped
for names that builtin types also have (`join`, `items`, `get`, ...), because `x.join()`
is almost always a string and not the one class in the repo that happens to define
`join`.

### TypeScript

TypeScript goes through the same resolver. Its parser writes down what it sees in the
terms the resolver already knows: `this.save()` as a call on the enclosing class,
`new Client()` and `<Button />` as calls, `extends` and `implements` as inheritance, and
`x: Client`, `x = new Client()` or `constructor(private x: Client)` as "x holds a Client".
What is different:

- **More kinds of symbol.** Interfaces, type aliases and enums are symbols next to
  functions, classes and methods. A `const` is a function when it is given one, including
  through `memo()` and `forwardRef()`. A callback written inline has no name anybody could
  ask about, so it is read as part of the function it sits in.
- **Modules are paths.** `src/store/index.ts` is `src.store`. `export { x } from`,
  `export *` and default exports are followed, so a name imported from a barrel file ends
  up at its definition.
- **Imports that are not relative** (`@/lib/api`, `@acme/ui`) are looked up in the nearest
  tsconfig's `paths` and `baseUrl`, then among the `package.json` names in the repository.
  What none of those places is an npm package, and outside. This is redone on every index
  run, so editing a tsconfig takes effect without touching the files that import through it.
- **An interface method and what implements it are one thing.** A call to `router.add()`
  on something typed as the `Router` interface is an edge to every class that implements
  `add`, and a call on one implementation is an edge to the interface's declaration. That
  is how the TypeScript compiler counts references, and it is the right answer to "what
  depends on this". These edges are `medium`. Each implementing method also has an
  `inherits` edge to the method it implements or overrides.
- **No type checker is run.** Types come from annotations and from what is constructed, as
  for Python. Anything the compiler would have to infer is unknown here. The results below
  say what that costs.

The tree-sitter grammar (0.23) cannot read an interface where a generic call signature
follows a member with no semicolon, and loses the rest of the file when it meets one.
Hono's `types.ts` is 2,000 lines of exactly that. A file that fails to parse is retried
with a semicolon put into the space before such a line, which moves no byte and so no
line number, and the retry is kept only if it parses better. That took Hono from 8 files
with errors to none.

### How I checked it

- **Symbols** are compared against CPython's `ast` module, which is an unrelated parser.
  Kind, qualified name and line range agree for all 40,819 definitions in httpx and
  Django 5.1. The same check runs in the test suite against this repo's own source.
- **Call edges** on httpx were compared against what [jedi](https://github.com/davidhalter/jedi)
  resolves at the same call site. It agreed on 1416 of 1426 `high` edges (the other 10
  are a decorated classmethod where jedi stops at the decorator), all 475 `medium` ones,
  and 112 of the 116 `low` ones it could resolve.

- **TypeScript symbols** were checked one way round only: for all 1,275 non-test symbols
  in Hono, the TypeScript compiler finds a declaration of that name inside the line range
  Atlas gives. Whether the compiler has declarations Atlas lacks was not checked.

That was a check of the edges Atlas has. Whether it has all the edges it should is
measured separately, under [Dependency graph](#dependency-graph) below.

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

### Dependency graph

"What depends on this" is only as good as the graph, so the graph is measured too. For
each symbol, [jedi](https://github.com/davidhalter/jedi) is asked for every reference
to it anywhere in the repo, and the symbols those references sit in are its dependents.
Atlas' direct dependents are compared with that list. This is done for all 404
functions, methods and classes in httpx (2,520 dependents) and a random 400 from Django
(1,866 dependents). Test code and dunder methods are not used as targets.

The graph was built up in steps, each switched on in turn:

| | httpx precision | httpx recall | Django precision | Django recall |
|---|---|---|---|---|
| calls, imports, inheritance | 0.88 | 0.64 | 0.82 | 0.84 |
| + references that aren't calls | 0.91 | 0.93 | 0.84 | 0.94 |
| + instance attribute types | 0.91 | 0.94 | 0.84 | 0.95 |
| + return types | 0.91 | 0.95 | 0.84 | 0.95 |

And the final graph by how sure the edges are, with 95% intervals:

| Edges counted | httpx precision | httpx recall | Django precision | Django recall |
|---|---|---|---|---|
| `high` | 1.00 [1.00, 1.00] | 0.68 [0.56, 0.77] | 1.00 [0.99, 1.00] | 0.59 [0.45, 0.75] |
| `high` + `medium` | 0.96 [0.91, 0.98] | 0.94 [0.92, 0.97] | 0.99 [0.99, 1.00] | 0.92 [0.85, 0.96] |
| all | 0.91 [0.85, 0.96] | 0.95 [0.93, 0.97] | 0.84 [0.69, 0.96] | 0.95 [0.92, 0.98] |

What this says:

- **Calls alone miss a lot.** About 30% of httpx's dependents and 10% of Django's are
  not calls: type annotations, properties, callbacks, a class mentioned on the way to a
  method. Adding them is worth far more than either kind of type inference. httpx gains
  more because it is fully annotated and every annotation is a reference.
- **`high` + `medium` is the setting to trust**: nearly everything it reports is
  confirmed, and it finds 92 to 94% of what jedi finds. It is the default for `impact`.
- **Name-only matches buy one to three points of recall and cost precision**, on Django
  especially, where one popular method name can add dozens of wrong callers.
- **Methods are where it is weakest** (recall 0.88 and 0.90, against 0.93 to 1.00 for
  functions and classes), because a method call needs the receiver's type.

Precision here is a lower bound, because jedi misses things too. I read a random sample
of the dependents Atlas reports and jedi doesn't: 33 of 40 on httpx and 17 of 22 on
Django were correct, typically `Book.objects.aggregate(...)`, which jedi cannot follow
through Django's manager. All 12 wrong ones were `low` confidence.

Two things about jedi nearly spoiled the measurement and are worth knowing if you use it
this way. It stops after parsing 30 files that contain a name, so references to anything
popular were silently cut short, and Django precision looked like 0.55. With that
lifted, the parser underneath started dropping files from its cache after 600, which
makes jedi fail outright on widely used names. That lost a third of the Django sample,
the popular third, and what was left looked like 0.96 precision and 0.99 recall. Both
limits are lifted in `atlas eval impact-gold`, and skipped symbols are now reported
instead of dropped.

```bash
uv run atlas eval impact benchmarks/httpx
uv run atlas eval impact benchmarks/django-5.1
```

#### TypeScript

The same measurement on [Hono](https://github.com/honojs/hono) 4.6.14, with the TypeScript
language service in place of jedi. That is the compiler itself, the engine behind an
editor's "find all references", and it has full type information. All 1,275 functions,
methods, classes, interfaces, type aliases and enums outside test files are targets,
with 4,894 dependents between them.

| Edges counted | precision | recall |
|---|---|---|
| `high` | 1.00 [0.99, 1.00] | 0.78 [0.73, 0.83] |
| `high` + `medium` | 1.00 [0.99, 1.00] | 0.84 [0.80, 0.88] |
| all | 0.99 [0.98, 0.99] | 0.86 [0.82, 0.90] |

| Kind | symbols | precision | recall |
|---|---|---|---|
| functions | 449 | 1.00 | 0.99 |
| classes | 39 | 1.00 | 0.99 |
| interfaces | 180 | 0.98 | 0.99 |
| type aliases | 307 | 1.00 | 0.99 |
| enums | 3 | 1.00 | 1.00 |
| methods | 297 | 0.91 | 0.43 |

What this says:

- **What it reports is right.** Precision is 0.99 against the compiler's own reference
  finder, so a dependent it does not list is very likely wrong, which could not be said of
  jedi. The wrong ones are mostly `low` edges, a method name matched with no receiver
  type. One caveat: the language service ran without Hono's npm dependencies installed,
  so a value typed by an outside package is as unknown to it as it is to Atlas.
- **Everything with a name you import is found.** Functions, classes, interfaces, types
  and enums are at 0.99 recall. Imports, re-exports through barrel files, type
  annotations and JSX are all a matter of following names, and that works.
- **Methods are found less than half the time, and this is the real limit.** Of 1,124
  method dependents, 637 are missed. Half of those are on three classes: `Context`,
  `HonoRequest` and `ClientResponse`. The code looks like this:

  ```ts
  app.get('/users/:id', (c) => c.json({ id: c.req.param('id') }))
  ```

  Nothing says what `c` is. The compiler works it out from the type of `app.get`'s second
  parameter, through several type aliases. Atlas reads annotations and does not infer, so
  `c.json` has no receiver type, and `json` is too common a name to guess from. Where a
  method is called on `this`, on a typed parameter or on something just constructed, it
  is found. For comparison, method recall on the two Python repositories is 0.88 and 0.90.
- **Two decisions moved the numbers.** Linking an interface method with its
  implementations finds callers that only ever name the interface. And a call like
  `app.get(...)`, where `get` is a property typed as an interface with call signatures,
  was first counted as a call to that interface. The compiler says it is a use of the
  property, so those edges were dropped. Together the two took overall precision from
  0.96 to 0.99 and method recall from 0.34 to 0.43. I did not measure them apart.

Closing the method gap means inferring a callback parameter's type from the function it
is passed to. That is the first piece of a type checker, and it is not built.

```bash
(cd benchmarks/tools/ts-references && npm ci)   # once, for rebuilding the gold file
uv run atlas eval impact benchmarks/hono
```

### Answers

Three sets of questions go through `atlas ask` end to end with Claude Opus 5.5: the 126
curated questions, 20 dependency questions made from the impact gold ("What depends on
`X`?"), and 40 questions about things Django does not have (GraphQL, JWT, a task queue,
soft delete, ...), about half of them close to something it does have. The prompt was
written and changed once using the dev half only. These are the numbers for the test
half, which it had not been run on before:

| | test half |
|---|---|
| answerable questions answered (64) | 0.95 [0.89, 1.00] |
| answer cites the right code | 0.80 [0.69, 0.89] |
| right code was among the excerpts | 0.80 [0.69, 0.89] |
| questions about things that aren't there, declined (17) | 17 of 17 |
| dependency questions answered (7) | 7 of 7 |
| citations in first drafts that pass the check (448) | 100% |
| statements sent back because of a name not in the cited lines | 14 of 293 |
| statements in final answers / dropped / shown with a warning | 293 / 0 / 0 |
| statements a second model found fully backed by their lines | 80.9% |
| ... partly backed / not backed | 19.1% / 0% |
| cost and time for one answered question | $0.046, 7.4 s |

**The ceiling is the search.** "Cites the right code" equals "right code was among the
excerpts" on both halves: whenever the search brought the gold function back, the answer
cited it. The other 13 questions are the interesting ones, because the model is holding
ten excerpts of related code and a question it probably knows the answer to from
training. In 3 it gave no answer. In 10 it answered the part the excerpts did cover and
said what was missing ("the body of `get_available_name` is not shown, so the excerpts
don't confirm that it uses `get_alternative_name`"). In none did it answer as if nothing
was missing. The dev half split 5, 8 and 0.

**Refusing.** All 40 questions about absent features were declined over the two halves,
12 by the similarity gate before any model call and 28 by the model. Forty out of forty
still leaves room for a true rate anywhere above about 92%. The gate is cheap and weak
by design: its threshold is the highest that turned away no answerable dev question.

**What the checker caught.** Very little, with this model. Of 919 citations in first
drafts over both halves, one pointed at a line that had not been shown. The name check
did more: about one answer in six went back for a second try because a statement named
something its cited lines did not contain, and every one came back clean. Mostly the fix
was to cite the extra line, sometimes to drop the name. A few flags were for sentences
like "registered without `wrap`", where the name is absent on purpose; those cost a
second call and nothing else.

**Smaller models.** I expected the checker to earn its keep on cheaper models, so the
test half was run again with Sonnet 5.5 and Haiku 5.5. Same prompt, same excerpts.

| test half | Opus 5.5 | Sonnet 5.5 | Haiku 5.5 |
|---|---|---|---|
| answerable questions answered | 0.95 | 0.95 | 0.94 |
| answer cites the right code | 0.80 | 0.80 | 0.80 |
| search missed (13): no answer / said so / silent | 3 / 10 / 0 | 3 / 9 / 1 | 4 / 8 / 1 |
| absent features declined | 17 of 17 | 17 of 17 | 16 of 17 |
| first-draft citations that pass the check | 448 of 448 | 424 of 424 | 361 of 361 |
| first-draft statements naming something not in their lines | 4.8% | 9.4% | 8.4% |
| answers sent back for a second try | 10 | 21 | 14 |
| statements in final answers | 293 | 282 | 204 |
| statements fully backed by their lines (judge) | 80.9% | 80.1% | 68.1% |
| cost of the 88 questions | $3.58 | $2.06 | $0.11 |

The expectation was half right. No model, not even the smallest, cited a line it had
not been shown: numbered lines in the prompt seem to be enough for that, and that part
of the checker is a guarantee that never had to act. The name check is the part that
works harder as the model gets cheaper, about twice as often on Sonnet and Haiku as on
Opus. Sonnet is close to Opus on everything measured here for a bit over half the
price. Haiku costs a thirtieth, says less, is looser about it, and answered one
question it should have declined: asked about CORS it described the generic `OPTIONS`
handler, while saying in the same breath that this is not CORS handling. One caveat on
the judge row: the judge is Sonnet 5.5, so the middle column is a model grading itself.

One statement in each of the two smaller runs was shown with a warning for naming
`__iexact`. That was the checker's mistake: the code says `"%s__iexact" % field` and the
checker read `s__iexact` as the name. It is fixed and has a test.

**Do the lines say what the statement says?** The checker cannot tell, so a second model
(Sonnet 5.5) reads each statement next to only the lines it cites and answers yes, partly
or no. This is where reading the failures paid off. On the first dev run 65% of
statements came back "yes" and 34% "partly". The "partly" reasons fell into three groups:
a range too tight to include the `if` or `return` the statement mentions, a statement
saying what a function does when only a call to it was shown, and dependency answers
restating counts ("six direct dependents") that come from the graph and cannot be read
off any line. The prompt was changed for all three: cite every line the statement rests
on, say that a function is called and not what it does inside, and leave the counting to
the graph. On the same dev questions:

| dev half | before | after |
|---|---|---|
| statements fully backed, all | 64.9% | 83.2% |
| ... search answers | 71.1% | 84.9% |
| ... dependency answers | 37.5% | 75.0% |
| answers citing the right code | 0.79 | 0.79 |

A model grading a model needs checking too. Reading 24 of the test verdicts (14 "partly",
10 "yes") against the code: the 10 "yes" were right. In all 14 "partly" the judge's
reason was accurate, and none of the statements was wrong about the code. What was
missing was context outside the cited lines: which function the lines belong to, the
loop around them, the other half of a comparison. Two were also loosely worded (a
condition left out, "positionally" where the code says "by reference"). The two "no"
verdicts on the dev half were both the judge misreading: one tripped on "this reverses
...", the other claimed `TemplateView` does not inherit from `View`. So "partly" is
mostly a measure of how tight the citations are, and 81% is a floor on how often a
reader who opens only the cited lines sees everything the statement says.

```bash
uv run atlas eval answers benchmarks/django-5.1 -t curated -t unanswerable -t impact --split test
uv run atlas eval judge benchmarks/django-5.1 --judge claude-sonnet-5-5 --split test
uv run atlas eval answers-report benchmarks/django-5.1 --split test     # free
```

`eval answers` says what the run will cost and asks before starting, saves after every
answer and picks up where it stopped. Everything in this section (both halves, the dev
re-run, three models and the judging) came to about $18. Every answer, every draft and every verdict with its reason is in
[benchmarks/django-5.1/results/answers](benchmarks/django-5.1/results/answers).

### Graph expansion: tried, not kept

The plan was to widen search results along the graph: add the callers and callees of
the top hits. On the dev questions it moved one or two more answers into the top 10 and
pushed the best answer down the list. Curated questions came out about even, commit
questions clearly worse (mrr 0.47 to 0.42 in the best setting, 0.28 in the worst).
Neighbours of a good hit are related code, and related code is exactly what crowds out
the right answer. It is not in the retriever.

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
- **TypeScript has graph numbers only.** There is no question benchmark for a TypeScript
  repository, so retrieval and answer quality on TypeScript are not measured. One question
  about Hono was asked by hand and came back with eight citations that all checked out,
  which shows the path works and nothing more.
- **TypeScript method calls on inferred types are missed** (see above), so `impact` on a
  method of a class that mostly arrives as a callback argument will list too few
  dependents. Its precision is not affected.
- Things in TypeScript that are not modelled: plain JavaScript files, methods on object
  literals (`export const api = { get() {} }`), namespaces (read as if the wrapper were
  not there), declaration merging, and `tsconfig` `extends` that points into a package.
- Commit subjects name the thing they fix more often than a newcomer would (37% of the
  words in the gold names appear in the question, against 28% for curated, counting
  inflected forms like "settings" for `setting`).
- A commit's gold answer is every function it touched, including the odd incidental one.
  That lowers scores for everything equally, so comparisons still hold.

Limits of the answer numbers in particular:

- **Django is in the model's training data.** The check makes sure every statement is
  tied to lines the model was shown, and the judge found none that the lines did not
  back at all, but the model still knows where things are. It shows in the "not covered"
  notes, which often name the function the search missed. Those notes are not checked
  against anything. A private codebase would be the real test.
- **"Cites the right code" is about location.** It says the answer points at the gold
  function, not that the explanation of it is correct. The judge covers part of that
  gap and is itself a model.
- **The judge only sees cited lines.** It cannot tell a statement that is wrong from one
  that is true but under-cited, which is why "partly" needed reading by hand, and the
  hand reading was 24 verdicts.
- **Small sets.** 17 unanswerable and 7 dependency questions on the test half. Dependency
  answers have no gold of their own: the dependents are scored in the graph section, the
  explanation only by the checker and the judge.
- **One retrieval pass.** In 8 of the 13 test questions the search missed, the note said
  the body of a method was not shown: the search had found the class or a caller. Letting
  the model ask for the lines it names would be the next thing to try. It is not built.
- **One judge.** All three models were graded by Sonnet 5.5, and only the Opus verdicts
  were read by hand.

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
    pipeline.py       route, retrieve, gate, write, check, repair, settle
  api/
    app.py            FastAPI routes, the event stream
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
  src/components/     the three tabs, the answer, the source panel
benchmarks/
  django-5.1/         questions, gold answers, saved runs, impact gold
  httpx/              impact gold
  hono/               impact gold for TypeScript
  tools/ts-references the script that asks the TypeScript language service
tests/
```

## License

MIT
