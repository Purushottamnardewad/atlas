# Evaluation

How Atlas is measured, every number and what the numbers cannot tell you. Where it goes
wrong, with examples, is in [failures.md](failures.md).

Everything retrieval-related gets measured on [benchmarks/django-5.1](../benchmarks/django-5.1),
which is pinned to the Django 5.1 release commit. Two sets of questions:

- **curated** (126): "where is X done" questions worded without the name of the function
  that answers them so plain text search doesn't win by construction. `atlas eval check`
  refuses a question that spells out its own answer.
- **commits** (183): subjects of ticket-fixing commits made between Django 5.1 and 5.2,
  for example *"Fixed RecursionError when stacking FilteredRelation joins."* The gold
  answer is whatever functions that commit changed, limited to ones that already existed
  in 5.1. Nobody working on Atlas wrote these, which is the point.

Every question and a link to its gold answer is in
[QUESTIONS.md](../benchmarks/django-5.1/QUESTIONS.md).

## Scoring

Each retriever returns a ranked list of symbols out of the 41,763 in the repo.

- **Right symbol**: the result has to be the gold function itself or a function defined
  inside it (a closure is part of the function that contains it). A method of a gold
  class does not count and neither does the class around a gold method.
- **Right file** is the same ranking with repeated files removed.
- `hit@k` is the share of questions with a gold answer in the top k, `mrr` is the mean
  of 1/rank of the first one (0 below rank 10).
- Brackets are 95% bootstrap intervals over questions. With 126 and 183 questions they
  are wide and differences inside them should not be read as wins.

## Results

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
baseline. The rest are described under [how search works](design.md#how-search-works).

What the numbers say, using paired differences on the same questions (`atlas eval
compare`) for anything called a difference:

- **Hybrid against the BM25 baseline**: right function in the top 10 goes from 0.30 to
  0.80 on curated and from 0.27 to 0.72 on commits. Paired gain +0.50 [+0.38, +0.62]
  and +0.46 [+0.36, +0.56].
- **The two tracks want different things.** Curated questions avoid the answer's name
  and there vector search is far ahead of keyword search (0.84 against 0.61). Commit
  subjects tend to name what they fix and there keyword search is ahead (0.72 against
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

## Dependency graph

"What depends on this" is only as good as the graph so the graph is measured too. For
each symbol, [jedi](https://github.com/davidhalter/jedi) is asked for every reference
to it anywhere in the repo and the symbols those references sit in are its dependents.
Atlas' direct dependents are compared with that list. This is done for all 404
functions, methods and classes in httpx (2,520 dependents) and a random 400 from Django
(1,866 dependents). Test code and dunder methods are not used as targets.

The graph was built up in steps, each switched on in turn:

| | httpx precision | httpx recall | Django precision | Django recall |
|---|---|---|---|---|
| calls, imports, inheritance | 0.88 | 0.64 | 0.82 | 0.84 |
| + references that aren't calls | 0.91 | 0.94 | 0.84 | 0.94 |
| + instance attribute types | 0.91 | 0.95 | 0.84 | 0.95 |
| + return types | 0.91 | 0.96 | 0.84 | 0.95 |

And the final graph by how sure the edges are, with 95% intervals:

| Edges counted | httpx precision | httpx recall | Django precision | Django recall |
|---|---|---|---|---|
| `high` | 1.00 [1.00, 1.00] | 0.68 [0.56, 0.78] | 1.00 [0.99, 1.00] | 0.59 [0.45, 0.75] |
| `high` + `medium` | 0.96 [0.91, 0.98] | 0.95 [0.93, 0.97] | 0.99 [0.99, 1.00] | 0.92 [0.85, 0.96] |
| all | 0.91 [0.85, 0.96] | 0.96 [0.93, 0.97] | 0.84 [0.69, 0.96] | 0.95 [0.92, 0.98] |

What this says:

- **Calls alone miss a lot.** About 30% of httpx's dependents and 10% of Django's are
  not calls: type annotations, properties, callbacks, a class mentioned on the way to a
  method. Adding them is worth far more than either kind of type inference. httpx gains
  more because it is fully annotated and every annotation is a reference.
- **`high` + `medium` is the setting to trust**: nearly everything it reports is
  confirmed and it finds 92 to 95% of what jedi finds. It is the default for `impact`.
- **Name-only matches buy one to three points of recall and cost precision**, on Django
  especially, where one popular method name can add dozens of wrong callers.
- **Methods are where it is weakest** (recall 0.88 and 0.90, against 0.99 to 1.00 for
  functions and classes), because a method call needs the receiver's type.

Precision here is a lower bound, because jedi misses things too. I read a random sample
of the dependents Atlas reports and jedi doesn't: 33 of 40 on httpx and 17 of 22 on
Django were correct, typically `Book.objects.aggregate(...)`, which jedi cannot follow
through Django's manager. All 12 wrong ones were `low` confidence.

Two things about jedi nearly spoiled the measurement and are worth knowing if you use it
this way. It stops after parsing 30 files that contain a name so references to anything
popular were silently cut short and Django precision looked like 0.55. With that
lifted, the parser underneath started dropping files from its cache after 600, which
makes jedi fail outright on widely used names. That lost a third of the Django sample,
the popular third and what was left looked like 0.96 precision and 0.99 recall. Both
limits are lifted in `atlas eval impact-gold` and skipped symbols are now reported
instead of dropped.

### Decorated targets

The same check at the default setting, split by what is written above the `def`. Both
repositories together, 630 functions and methods:

| Target | targets | dependents found | precision |
|---|---|---|---|
| plain functions | 123 | 397 of 398 (1.00) | 1.00 |
| plain methods | 365 | 1,059 of 1,231 (0.86) | 0.92 |
| properties and cached properties | 103 | 405 of 512 (0.79) | 0.96 |
| other decorated functions and methods | 39 | 156 of 156 (1.00) | 0.96 |

- **A decorator on its own costs nothing.** A function under `@classmethod`,
  `@staticmethod`, `@contextmanager`, `@register.filter` or `@click.command` is still
  found by its name. The first run of this split found 145 of 156 and all 11 misses were
  one function, httpx's click command `main`. The decorator was not the reason. `main` is
  imported in a `try` and defined again in the `except ImportError` and every use was
  linked to the fallback. Such a name is now linked to both.
- **Properties are the weak ones.** A property is read as `response.status_code` with
  no call, so finding it needs the receiver's type just as a method call does.
- **This says nothing about calls made only at runtime.** A signal handler or a
  function looked up in a registry has no caller in the source. jedi does not see those
  either so they are in neither list.

39 targets is a small group so read 1.00 as "no sign of a problem", not as a promise. The
one bug it had was found on these same targets.

```bash
uv run atlas eval impact benchmarks/httpx --by-decorator
uv run atlas eval impact benchmarks/django-5.1 --by-decorator
```

Each prints its counts and the table above is the two added up.

```bash
uv run atlas eval impact benchmarks/httpx
uv run atlas eval impact benchmarks/django-5.1
```

### TypeScript

The same measurement on [Hono](https://github.com/honojs/hono) 4.6.14, with the TypeScript
language service in place of jedi. That is the compiler itself, the engine behind an
editor's "find all references" and it has full type information. All 1,275 functions,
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
  finder so a dependent Atlas lists and the compiler does not is very likely wrong, which could
  not be said of jedi. The wrong ones are mostly `low` edges, a method name matched with no receiver
  type. One caveat: the language service ran without Hono's npm dependencies installed
  so a value typed by an outside package is as unknown to it as it is to Atlas.
- **Everything with a name you import is found.** Functions, classes, interfaces, types
  and enums are at 0.99 recall. Imports, re-exports through barrel files, type
  annotations and JSX are all a matter of following names and that works.
- **Methods are found less than half the time and this is the real limit.** Of 1,124
  method dependents, 637 are missed. Half of those are on three classes: `Context`,
  `HonoRequest` and `ClientResponse`. The code looks like this:

  ```ts
  app.get('/users/:id', (c) => c.json({ id: c.req.param('id') }))
  ```

  Nothing says what `c` is. The compiler works it out from the type of `app.get`'s second
  parameter, through several type aliases. Atlas reads annotations and does not infer so
  `c.json` has no receiver type and `json` is too common a name to guess from. Where a
  method is called on `this`, on a typed parameter or on something just constructed, it
  is found. For comparison, method recall on the two Python repositories is 0.88 and 0.90.
- **Two decisions moved the numbers.** Linking an interface method with its
  implementations finds callers that only ever name the interface. And a call like
  `app.get(...)`, where `get` is a property typed as an interface with call signatures,
  was first counted as a call to that interface. The compiler says it is a use of the
  property so those edges were dropped. Together the two took overall precision from
  0.96 to 0.99 and method recall from 0.34 to 0.43. I did not measure them apart.

Closing the method gap means inferring a callback parameter's type from the function it
is passed to. That is the first piece of a type checker and it is not built.

```bash
(cd benchmarks/tools/ts-references && npm ci)   # once, for rebuilding the gold file
uv run atlas eval impact benchmarks/hono
```

## Answers

Three sets of questions go through `atlas ask` end to end with Claude Opus 5.5: the 126
curated questions, 20 dependency questions made from the impact gold ("What depends on
`X`?") and 40 questions about things Django does not have (GraphQL, JWT, a task queue,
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

**The ceiling is the search.** In these runs, which have one retrieval pass (what
changes with a second is [further down](#answers), under "Going back for what is
missing"), "cites the right code" equals "right code was among the
excerpts" on both halves: whenever the search brought the gold function back, the answer
cited it. The other 13 questions are the interesting ones, because the model is holding
ten excerpts of related code and a question it probably knows the answer to from
training. In 3 it gave no answer. In 10 it answered the part the excerpts did cover and
said what was missing ("the body of `get_available_name` is not shown so the excerpts
don't confirm that it uses `get_alternative_name`"). In none did it answer as if nothing
was missing. The dev half split 5, 8 and 0.

**Refusing.** All 40 questions about absent features were declined over the two halves,
12 by the similarity gate before any model call and 28 by the model. Forty out of forty
still leaves room for a true rate anywhere above about 92%. The gate is cheap and weak
by design: its threshold is the highest that turned away no answerable dev question.

**What the checker caught.** Very little, with this model. Of 919 citations in first
drafts over both halves, one pointed at a line that had not been shown. The name check
did more: about one answer in six went back for a second try because a statement named
something its cited lines did not contain and every one came back clean. Mostly the fix
was to cite the extra line, sometimes to drop the name. A few flags were for sentences
like "registered without `wrap`", where the name is absent on purpose. Those cost a
second call and nothing else.

**Smaller models.** I expected the checker to earn its keep on cheaper models so the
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
not been shown: numbered lines in the prompt seem to be enough for that and that part
of the checker is a guarantee that never had to act. The name check is the part that
works harder as the model gets cheaper, about twice as often on Sonnet and Haiku as on
Opus. Sonnet is close to Opus on everything measured here for a bit over half the
price. Haiku costs a thirtieth, says less, is looser about it and answered one
question it should have declined: asked about CORS it described the generic `OPTIONS`
handler, while saying in the same breath that this is not CORS handling. One caveat on
the judge row: the judge is Sonnet 5.5 so the middle column is a model grading itself.

One statement in each of the two smaller runs was shown with a warning for naming
`__iexact`. That was the checker's mistake: the code says `"%s__iexact" % field` and the
checker read `s__iexact` as the name. It is fixed and has a test.

**Going back for what is missing.** The 13 questions above end the same way most of the
time: the answer names the method it was not shown. So a step was added after the first
draft. If its note on what is missing names code the index has, that code is fetched by
name and the question is asked again over the larger set
([design.md](design.md#how-an-answer-is-produced), step 5). The first prompt is unchanged
so the tables above are what the first call still produces.

It was built and adjusted on the dev half with Haiku 5.5, the cheapest model and the one
most likely to answer something it should not, with the step off and on:

| dev half, Haiku 5.5 (62 curated, 23 absent) | fetch off | fetch on |
|---|---|---|
| answer cites the right code | 0.76 [0.65, 0.85] | 0.85 [0.76, 0.94] |
| right code among the excerpts: by search + by fetch | 48 + 0 | 48 + 6 |
| still missed: no answer / said so / silent | 5 / 8 / 1 | 3 / 5 / 0 |
| questions a fetch happened for | | 22 curated, 6 absent |
| absent features declined | 23 of 23 | 23 of 23 |
| calls to the model, cost | 89, $0.10 | 119, $0.14 |

Then the test half once, with Sonnet 5.5. "Before" is the Sonnet run in the table above,
which is the same pipeline without the step:

| test half, Sonnet 5.5 (64 curated, 17 absent) | before | with the fetch |
|---|---|---|
| answer cites the right code | 0.80 [0.69, 0.89] | 0.91 [0.83, 0.97] |
| ... as a count | 51 of 64 | 58 of 64 |
| right code among the excerpts: by search + by fetch | 51 + 0 | 50 + 8 |
| still missed: no answer / said so / silent | 3 / 9 / 1 | 3 / 3 / 0 |
| questions a fetch happened for | | 27 curated, 2 absent |
| absent features declined | 17 of 17 | 16 of 17 |
| calls to the model, cost | 94, $1.90 | 119, $2.53 |
| one curated question | $0.027, 7.1 s | $0.036, 8.9 s |

Eight questions gained the right code, all eight through the fetch and all eight answers
cite it. Two things in the table are not the fetch's doing and I checked each because
they are the kind of thing it could have caused:

- The search column went from 51 to 50. One question
  ("Where is a signed value rejected because it was signed too long ago?") was turned away
  by the similarity gate before any model call. That was a fault in the gate that the
  index built for this run exposed, described in
  [failures.md](failures.md#the-gate-asked-an-approximate-index-for-the-nearest-chunk)
  and fixed after this run. Without it the count would most likely be 59.
- The absent feature that was answered is CORS, the same question and the same answer
  Haiku gave in the table further up: the generic `OPTIONS` handler, described as not
  being CORS handling. No fetch happened for it. It was one call, with the prompt the
  earlier run declined on. Of the 8 absent-feature questions a fetch did happen for,
  over both halves and both models, all 8 were still declined.

What it costs is a third more calls. The step fires whenever the note names something
that can be looked up and in about half of those the search had already found the right
code and the note was about something to the side of the question (13 of 22 on dev, 18
of 27 on test). Those are a second call that changes little.

Two changes followed these runs: the gate fix above and fetching the two best-ranked
members of a class the note names ([failures.md](failures.md#what-the-fetch-does-not-reach)).
The dev half was asked again with Haiku 5.5 as a check that neither broke anything. The
saved Haiku dev run is this one:

| dev half, Haiku 5.5 (62 curated, 23 absent) | fetch on, as above | with both changes |
|---|---|---|
| answer cites the right code | 0.85 [0.76, 0.94] | 0.89 [0.81, 0.97] |
| ... as a count | 53 of 62 | 55 of 62 |
| right code among the excerpts: by search + by fetch | 48 + 6 | 49 + 7 |
| still missed: no answer / said so / silent | 3 / 5 / 0 | 2 / 4 / 0 |
| questions a fetch happened for | 22 curated, 6 absent | 24 curated, 9 absent |
| absent features declined | 23 of 23 | 23 of 23 |
| calls to the model, cost | 119, $0.14 | 125, $0.14 |

One more question reached the model through the search, which is the gate no longer
turning it away and one more through the fetch. Two questions is within what the same
model gives from one run to the next so this shows no harm and not a measured gain. The
test half was not asked again: the members idea came from reading its misses so a
number from it would not be a clean one.

What is not measured: Opus 5.5 with the step, which would have taken the spending past
its limit. The dependency questions, which do not use it. And how well the new statements
are backed by their lines, since the judge was not run again.

```bash
uv run atlas eval answers benchmarks/django-5.1 --split test --model claude-sonnet-5-5
uv run atlas eval answers-report benchmarks/django-5.1 --split test --model claude-sonnet-5-5 --no-fetch   # the run before, free
```

**Do the lines say what the statement says?** The checker cannot tell so a second model
(Sonnet 5.5) reads each statement next to only the lines it cites and answers yes, partly
or no. This is where reading the failures paid off. On the first dev run 65% of
statements came back "yes" and 34% "partly". The "partly" reasons fell into three groups:
a range too tight to include the `if` or `return` the statement mentions, a statement
saying what a function does when only a call to it was shown and dependency answers
restating counts ("six direct dependents") that come from the graph and cannot be read
off any line. The prompt was changed for all three: cite every line the statement rests
on, say that a function is called and not what it does inside and leave the counting to
the graph. On the same dev questions:

| dev half | before | after |
|---|---|---|
| statements fully backed, all | 64.9% | 83.2% |
| ... search answers | 71.1% | 84.9% |
| ... dependency answers | 37.5% | 75.0% |
| answers citing the right code | 0.79 | 0.79 |

A model grading a model needs checking too. Reading 24 of the test verdicts (14 "partly",
10 "yes") against the code: the 10 "yes" were right. In all 14 "partly" the judge's
reason was accurate and none of the statements was wrong about the code. What was
missing was context outside the cited lines: which function the lines belong to, the
loop around them, the other half of a comparison. Two were also loosely worded (a
condition left out, "positionally" where the code says "by reference"). The two "no"
verdicts on the dev half were both the judge misreading: one tripped on "this reverses
...", the other claimed `TemplateView` does not inherit from `View`. So "partly" is
mostly a measure of how tight the citations are and 81% is a floor on how often a
reader who opens only the cited lines sees everything the statement says.

```bash
uv run atlas eval answers benchmarks/django-5.1 -t curated -t unanswerable -t impact --split test
uv run atlas eval judge benchmarks/django-5.1 --judge claude-sonnet-5-5 --split test
uv run atlas eval answers-report benchmarks/django-5.1 --split test     # free
```

`eval answers` says what the run will cost and asks before starting, saves after every
answer and picks up where it stopped. Everything in this section (both halves, the dev
re-run, three models and the judging) came to about $18 and the three runs for the fetch
step to $2.77 more. Every answer, every draft and every verdict with its reason is in
[benchmarks/django-5.1/results/answers](../benchmarks/django-5.1/results/answers).

## Graph expansion: tried, not kept

The plan was to widen search results along the graph: add the callers and callees of
the top hits. On the dev questions it moved one or two more answers into the top 10 and
pushed the best answer down the list. Curated questions came out about even, commit
questions clearly worse (mrr 0.47 to 0.42 in the best setting, 0.28 in the worst).
Neighbours of a good hit are related code and related code is exactly what crowds out
the right answer. It is not in the retriever.

## Running it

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
[benchmarks/django-5.1/results](../benchmarks/django-5.1/results). `eval compare` gives the
paired difference between two runs, which is the number to look at before claiming one
retriever beats another.

## Limits

- **The test-weighting gain is flattered by this benchmark.** No gold answer is in a test
  file: the curated questions ask about implementation and the commits track excludes
  test files when it picks gold functions. So pushing tests down can only help here and
  the benchmark cannot show what it costs when the thing you want is a test. The `-all`
  rows are the numbers without it.
- One embedding model. A larger or code-specific one would probably do better. The small
  one was chosen because it embeds 44,000 chunks in ten minutes on a laptop.
- The dev and test halves have 62 to 93 questions each so the intervals are wide.
  Settings like the fusion constant were left at their usual values because the dev half
  could not tell the alternatives apart.
- One codebase. Django is large and well documented. Numbers will differ elsewhere.
- **TypeScript has graph numbers only.** There is no question benchmark for a TypeScript
  repository so retrieval and answer quality on TypeScript are not measured. One question
  about Hono was asked by hand and came back with eight citations that all checked out,
  which shows the path works and nothing more.
- **TypeScript method calls on inferred types are missed** (see [TypeScript](#typescript)) so `impact` on a
  method of a class that mostly arrives as a callback argument will list too few
  dependents. Its precision is not affected.
- Things in TypeScript that are not modelled: plain JavaScript files, methods on object
  literals (`export const api = { get() {} }`), namespaces (read as if the wrapper were
  not there), declaration merging and `tsconfig` `extends` that points into a package.
- Commit subjects name the thing they fix more often than a newcomer would (37% of the
  words in the gold names appear in the question, against 28% for curated, counting
  inflected forms like "settings" for `setting`).
- A commit's gold answer is every function it touched, including the odd incidental one.
  That lowers scores for everything equally so comparisons still hold.

Limits of the answer numbers in particular:

- **Django is in the model's training data.** The check makes sure every statement is
  tied to lines the model was shown and the judge found none that the lines did not
  back at all but the model still knows where things are. It shows in the "not covered"
  notes, which often name the function the search missed. Those notes are not checked
  against anything. A private codebase would be the real test.
- **The fetch step leans on that.** It works when the note names the missing code. On
  Django a model can name a function it has never been shown, because it remembers the
  project. On code it has not seen it can only name what the excerpts mention, such as a
  function one of them calls so the gain there is probably smaller. It was measured with
  Sonnet 5.5 on the test half and Haiku 5.5 on the dev half, not with Opus 5.5.
- **"Cites the right code" is about location.** It says the answer points at the gold
  function, not that the explanation of it is correct. The judge covers part of that
  gap and is itself a model.
- **The judge only sees cited lines.** It cannot tell a statement that is wrong from one
  that is true but under-cited, which is why "partly" needed reading by hand and the
  hand reading was 24 verdicts.
- **Small sets.** 17 unanswerable and 7 dependency questions on the test half. Dependency
  answers have no gold of their own: the dependents are scored in the graph section, the
  explanation only by the checker and the judge.
- **One retrieval pass.** In 8 of the 13 test questions the search missed, the note said
  the body of a method was not shown: the search had found the class or a caller. Letting
  the model ask for the lines it names would be the next thing to try. It is not built.
- **One judge.** All three models were graded by Sonnet 5.5 and only the Opus verdicts
  were read by hand.
