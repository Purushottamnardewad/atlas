# Design

How the pieces work and why they are the way they are. The numbers behind the choices are
in [evaluation.md](evaluation.md).

## How search works

Search runs over **chunks**. A chunk is one symbol's own lines, with nested definitions
cut out (a class is its header, docstring and attributes, each method is a chunk of its
own) so no line is stored twice. Symbols longer than about 1,500 characters are split
into pieces of similar size. Three ways to search them:

**`keyword`** is BM25, computed in Postgres over an ordinary inverted-index table.
Postgres' built-in full-text ranking has no idea how rare a word is, which is most of
what makes BM25 work on plain-English questions so the scoring is written out as a
query instead. The terms are code-aware:

- identifiers are split so `get_host` is also `get` and `host`
- words are stemmed so "hashed" in a question meets `hash` in the code
- each chunk is indexed together with its file path and qualified name, because a
  function body often never says what it is called

**`vector`** embeds each chunk (with its path and qualified name in front) and finds the
nearest ones with pgvector. The model is pluggable: `local:<model>` for anything
sentence-transformers can load, `openai:<model>` for any server that speaks the OpenAI
embeddings API and `hashing` for a model-free stand-in used by the tests. Set it with
`ATLAS_EMBEDDER`. The default is `BAAI/bge-small-en-v1.5`, small enough to embed Django
in ten minutes on a laptop GPU. The hosted adapter is covered by tests against a fake
server but has not been run against a real API.

**`hybrid`** runs both and merges the two rankings with reciprocal rank fusion. It is the
default.

All three give matches in test files half the weight of matches elsewhere. Tests repeat
the vocabulary of the code they test, usually more densely and without this they take
about half of the top ten. The `-all` variants (`keyword-all`, `vector-all`,
`hybrid-all`) switch that off.

## How an answer is produced

What happens between a question and the answer:

1. **Route.** A question that asks about dependents and names a symbol the index knows
   ("What depends on `Paginator.page`?") goes to the graph. Everything else goes to
   search. A name that matches several symbols gets the list back instead of a guess.
2. **Retrieve.** The top ten symbols from hybrid search, as excerpts: the symbol's own
   lines, each with its real line number and a note wherever lines were left out. For a
   dependency question the excerpts are the target and a few lines around each place
   that uses it and the list of dependents comes from the graph, not the model.
3. **Gate.** If the closest chunk in the index is further from the question than any
   answerable question on the dev half was, stop here. No model call.
4. **Write.** Claude returns JSON: whether the excerpts answer the question, a few
   statements each with file and line citations and what it could not find. The shape
   is enforced by the API so there is nothing to parse out of prose.
5. **Fetch, once.** Search questions only. If the note on what it could not find names
   code the index has ("the body of `QuerySet._fetch_all` is not in the excerpts"), that
   code is looked up by name, added to the excerpts and the question is asked again
   over the larger set. At most four symbols. A name that fits several is taken to mean
   the one in a file already among the excerpts and is skipped if that still leaves more
   than three. A class is shown without its methods so when the note names a class, the
   two things defined inside it that the search ranks highest for the question come too.
   The new draft replaces the first unless nothing in it survives the check.
6. **Check.** For every citation: the file exists, the lines exist and every line was
   in an excerpt the model was shown when it wrote that draft. Then every identifier the
   statement puts in backticks has to occur in the lines cited for it (or be the name of
   the function those lines are in). No model is involved in this step.
7. **Repair, once.** If anything failed, the model gets the same question again with
   its failures listed. The better of the two drafts is kept.
8. **Settle.** Citations that still fail are removed, a statement left with none is
   dropped and a statement that names something its lines don't contain is shown with
   a warning. If nothing is left, the answer is "no answer".

Claude's own citations feature was the obvious alternative. It guarantees that a quoted
span exists in a document, which is weaker than what step 6 checks and the API does not
allow it together with structured output. So the citations here are plain line numbers
and checking them is this project's job.

What the check proves is narrow and worth being exact about: a citation points at real
lines the model saw and the names in the statement are in those lines. It does not
prove the statement describes the lines correctly. That is measured separately, by a
second model and by hand: see [evaluation.md](evaluation.md#answers).

## What the stream sends

**The stream does not send the model's words as they are written.** That is the usual
thing to stream and here it would mean showing text nobody has checked, then taking
some of it back a few seconds later. So the stream carries what is known to be true at
each moment: where the question was routed, which code was retrieved (useful to look at
while waiting, since it is on screen in under half a second), how the check went and
then the statements that passed. An answer takes 7 seconds on average, about 10 when it
goes back for a second try.

Some choices worth knowing about:

- Errors before the stream starts (no such repo, no API key, nothing embedded) are
  ordinary status codes. After that the status line is gone so a failure is an `error`
  event in place of `answer`.
- If the reader disconnects, the model call already in flight still finishes, since it
  is paid for either way but no call is made after it. The web UI's Stop button works
  by closing the connection.
- `/source` reads the index, not the disk so it shows the lines the citations were
  checked against even if the working tree has moved on.
- `impact` on a name several symbols share returns 409 with the candidates.
- Search and impact need no API key. `ask` returns 503 and says so if there is none.
- There is no login and no rate limit and every `ask` costs a few cents. The server
  binds to 127.0.0.1 by default. Leave it there.
- Browsers on another origin are refused unless `ATLAS_CORS_ORIGINS` lists them. The web
  UI does not need this: it is served from the same origin.

## How the call graph is built

Python can't be resolved exactly without running it so every edge records how it was
found instead of pretending to be certain:

| Confidence | Meaning |
|---|---|
| `high` | The name was followed through scopes and imports (including re-exports and `import *`) to a definition or the method is defined on the class `self` belongs to. |
| `medium` | Needed inheritance or a type that was worked out for the receiver (see below). |
| `low` | Receiver unknown. Only the method name matched and at most three methods in the repo have that name. |

There are four kinds of edge: `calls`, `imports`, `inherits` and `references` for a name
that is read without being called: a class in a type annotation, a function passed as a
callback, a property being read or assigned.

Where the receiver of a call is not a plain name, its type is worked out from what the
code says, never by running anything:

- an annotation on a parameter or variable, `x = Thing()`, `with Thing() as x`
- an instance attribute, from `self.session = Session()` in a method, a class-level
  `session: Session` or `self.client = client` where the parameter is annotated
- a function's return annotation or what every `return` in it constructs when there is
  none. That carries through chains: in `make_client().get(url).json()` each step is
  resolved from what the previous one returns.

A name can be imported in a `try` and defined again in the `except ImportError`. Which one
a caller gets is only known at runtime so a use of it is linked to both. When the later
one always runs it has replaced the other and only that one is linked.

Calls into the standard library and third-party packages produce no edge and when a
receiver is known to be an outside type no guess is made. Name-only matching is skipped
for names that builtin types also have (`join`, `items`, `get`, ...), because `x.join()`
is almost always a string and not the one class in the repo that happens to define
`join`.

### TypeScript

TypeScript goes through the same resolver. Its parser writes down what it sees in the
terms the resolver already knows: `this.save()` as a call on the enclosing class,
`new Client()` and `<Button />` as calls, `extends` and `implements` as inheritance and
`x: Client`, `x = new Client()` or `constructor(private x: Client)` as "x holds a Client".
What is different:

- **More kinds of symbol.** Interfaces, type aliases and enums are symbols next to
  functions, classes and methods. A `const` is a function when it is given one, including
  through `memo()` and `forwardRef()`. A callback written inline has no name anybody could
  ask about so it is read as part of the function it sits in.
- **Modules are paths.** `src/store/index.ts` is `src.store`. `export { x } from`,
  `export *` and default exports are followed so a name imported from a barrel file ends
  up at its definition.
- **Imports that are not relative** (`@/lib/api`, `@acme/ui`) are looked up in the nearest
  tsconfig's `paths` and `baseUrl`, then among the `package.json` names in the repository.
  What none of those places is an npm package and outside. This is redone on every index
  run so editing a tsconfig takes effect without touching the files that import through it.
- **An interface method and what implements it are one thing.** A call to `router.add()`
  on something typed as the `Router` interface is an edge to every class that implements
  `add` and a call on one implementation is an edge to the interface's declaration. That
  is how the TypeScript compiler counts references and it is the right answer to "what
  depends on this". These edges are `medium`. Each implementing method also has an
  `inherits` edge to the method it implements or overrides.
- **No type checker is run.** Types come from annotations and from what is constructed, as
  for Python. Anything the compiler would have to infer is unknown here. The
  [results](evaluation.md#typescript) say what that costs.

The tree-sitter grammar (0.23) cannot read an interface where a generic call signature
follows a member with no semicolon and loses the rest of the file when it meets one.
Hono's `types.ts` is 2,000 lines of exactly that. A file that fails to parse is retried
with a semicolon put into the space before such a line, which moves no byte and so no
line number and the retry is kept only if it parses better. That took Hono from 8 files
with errors to none.

### How I checked it

- **Symbols** are compared against CPython's `ast` module, which is an unrelated parser.
  Kind, qualified name and line range agree for all 40,819 definitions in httpx and
  Django 5.1. The same check runs in the test suite against this repo's own source.
- **Call edges** on httpx were compared against what [jedi](https://github.com/davidhalter/jedi)
  resolves at the same call site. It agreed on 1416 of 1426 `high` edges (the other 10
  are a decorated classmethod where jedi stops at the decorator), all 475 `medium` ones
  and 112 of the 116 `low` ones it could resolve.

- **TypeScript symbols** were checked one way round only: for all 1,275 non-test symbols
  in Hono, the TypeScript compiler finds a declaration of that name inside the line range
  Atlas gives. Whether the compiler has declarations Atlas lacks was not checked.

That was a check of the edges Atlas has. Whether it has all the edges it should is
measured separately, under [evaluation.md](evaluation.md#dependency-graph).
