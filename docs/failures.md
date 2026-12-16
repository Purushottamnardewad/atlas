# Where Atlas goes wrong

The scores are in [evaluation.md](evaluation.md). This page is about the questions behind
the misses: what was asked, what came back and why. Everything here comes from the saved
runs under [benchmarks/django-5.1/results](../benchmarks/django-5.1/results) and the
impact gold files so each case can be looked up.

The short version:

| Stage | How often it fails | The main reason |
|---|---|---|
| Search | right function outside the top 10 for 13 of 64 curated and 25 of 90 commit questions | the right file is found, a neighbour of the right function is ranked above it |
| Writing the answer | 0 of 13 answers pretended nothing was missing when search had missed | the model says which part it was not shown |
| Fetching what is missing | 8 of 13 search misses recovered, 5 not (Sonnet 5.5) | the note points at a class or a range of lines, not at the method |
| Similarity gate | 2 of 126 answerable questions turned away, until it was fixed | it asked an approximate index for the one nearest chunk |
| Citation check | 1 bad citation in 919 | models do not cite lines they were not shown |
| Name check | about 1 answer in 6 sent back, a few of them for no good reason | a name left out on purpose looks the same as a name made up |
| Graph, Python | 5 to 8% of dependents missed, 9 to 16% of reported ones unconfirmed | method calls where the receiver's type is unknown |
| Graph, TypeScript | 57% of method dependents missed | callback parameters whose type only the compiler can infer |

## Search

All counts are for hybrid search on the test half, with the dev half next to them where
it tells a different story.

### Nearly always the right file, the wrong function

Of the 13 curated questions where the right function was outside the top 10, the right
**file** was in the top 10 for 12. For commits it was 21 of 25. Search gets to the right
neighbourhood and then picks the wrong house.

> Where does the in-process memory cache throw out entries when it is full?

The answer is `LocMemCache._cull`. What came back, in order: the `locmem` module itself,
`InMemoryStorage.location` (which is file storage, not a cache), `BaseCache.__init__`
and then `FileBasedCache._cull`, the same method on the wrong backend. `LocMemCache._cull` is nine lines that never say "memory", "full" or "entries".
The words that would identify it are in the file path and the class name and the module
chunk, which has those words too and more of them, won.

When this question went through `atlas ask`, the model declined: *"The `_cull` shown
belongs to the file-based cache, not the in-memory one."* Which is the right call and
also a question a person would have expected an answer to.

### Fusion throws away what one side found

Hybrid search merges two rankings. A function that vector search puts at rank 3 and
keyword search puts at rank 70 ends up below functions both of them put around rank 12.
On the curated test half that happened to 7 of the 13 misses: vector search alone had the
answer in its top 10 and the merged list did not.

| Question | Gold | vector | keyword | hybrid |
|---|---|---|---|---|
| Where are the registered system checks executed and their messages gathered? | `CheckRegistry.run_checks` | 1 | 58 | 13 |
| Where does a formset work out how many forms were submitted? | `BaseFormSet.total_form_count` | 3 | 71 | 18 |
| Where are two query condition objects merged with AND or OR? | `Q._combine` | 7 | 56 | 13 |
| Where does the admin apply the text typed in the search box to the list of objects? | `ModelAdmin.get_search_results` | 8 | 11 | 16 |
| Where does the admin work out everything that would be removed along with an object? | `get_deleted_objects` | 9 | 73 | 13 |
| What happens to an uploaded file's name when that name already exists in storage? | `Storage.get_available_name` | 10 | 63 | 17 |
| Where is markup removed from a string, leaving only its text? | `strip_tags` | 10 | not in 100 | 39 |

On the commits track it runs the other way, as you would expect: 6 of the 25 misses were
in keyword search's top 10 and 2 in vector's.

Against that, fusion found 2 curated and 2 commit answers that neither side had in its
own top 10. So on this half it lost more than it gained on curated questions, which is
the detail behind "hybrid is no different from vector on curated" in the results.

I have not changed the fusion because of this, for two reasons. The table above is the
test half and choosing a setting from it would make the test numbers worthless. And the
dev half, where a change would have to be justified, shows a much weaker version of the
same thing: 4 of 13 curated misses, not 7. Sixty-odd questions per half is not enough to
say whether keeping anything either side ranks in its top 3 would help in general. It is
the first thing I would test with a bigger question set.

### The function is too short to describe itself

> Where does a queryset hit the database and keep the rows the first time it is evaluated?

The answer is `QuerySet._fetch_all`:

```python
def _fetch_all(self):
    if self._result_cache is None:
        self._result_cache = list(self._iterable_class(self))
    if self._prefetch_related_lookups and not self._prefetch_done:
        self._prefetch_related_objects()
```

No docstring, no word in common with the question except "fetch" for "hit the database".
Keyword search did not have it in its top 100, vector search had it at 99. `QuerySet.__iter__`,
which calls it, was fifth.

The answer built from those was honest about it: it said iteration goes through
`__iter__`, which calls `self._fetch_all()` and then *"The body of `QuerySet._fetch_all`
is not in the excerpts. It is the method that would show the check that `_result_cache`
is empty, the query being run and the cache being stored."* The model named the function
search should have found. This pattern is the most common one: in 8 of the 13 test
questions that search missed, the note at the end of the answer said the body of some
named method had not been shown.

### The words in the question belong to a different layer

> How does the development server notice that a source file was modified?

The gold answers are `StatReloader.tick` and `snapshot_files` in
`django/utils/autoreload.py`. That file was at rank 21. The top results were about
`runserver`, static files and `get_modified_time` on storage classes: everything that
says "server", "file" and "modified". The reloader says "mtime", "tick" and "snapshot".
This is the only curated test question where even the file was missed.

### Commit questions: the fix is not where the subject points

A commit subject describes the symptom. The change is often in a helper the subject never
mentions.

- *"Updated validate_constraints to consider db_default."* The top result was
  `Model.validate_constraints`. The commit changed `DatabaseDefault`.
- *"Fixed createsuperuser crash on Python 3.13+ when username is unavailable."* The top
  three results are all in the `createsuperuser` command. The fix was in
  `get_system_username`, in the package's `__init__`.
- *"Avoided server error on password reset when email sending fails."* Top result
  `PasswordResetForm.save`, which calls the gold `PasswordResetForm.send_mail`.

None of these is a search bug exactly. Someone debugging the symptom would start where
Atlas pointed. But the benchmark scores them as misses and they are a real limit of
answering "where is the fix" from one retrieval pass.

### One miss that is the benchmark's fault

*"Prevented F.__contains__() from hanging."* The top result was `F.__contains__`. It
scored zero, because the gold answer for that commit is the class `F` and a method of a
gold class does not count. The method is already in the 5.1 tree, most likely because the
fix was backported so on the main branch the commit looks like one that added a method
to `F`. I left the question in. Taking out questions after seeing which ones the system
fails is how benchmarks stop meaning anything and the rule that made it a miss
(a method is not its class) is right far more often than it is wrong.

## Answers

### When search misses, the answer is partial, not wrong

On the test half, search failed to bring back the gold function for 13 of 64 curated
questions. Those are the dangerous ones: the model has ten excerpts of related code and
probably knows Django well enough to answer from memory.

| What the answer did | test | dev |
|---|---|---|
| declined | 3 | 5 |
| answered the part it was shown and said what was missing | 10 | 8 |
| answered as if nothing was missing | 0 | 0 |

That 0 holds for Opus 5.5. Sonnet 5.5 and Haiku 5.5 each had one on the test half.

The cost is in the middle row. Ten people got a correct description of the code around
the answer plus a pointer to where the answer is, when the system had the file indexed
and could have gone and read it. A second retrieval step, fetching the lines the model
says it is missing, was the obvious fix. It is built now and the next section is about
where it stops.

### What the fetch does not reach

With the step on, Sonnet 5.5 on the test half cites the right code for 58 of 64
questions, up from 51 ([evaluation.md](evaluation.md#answers)). Of the 13 questions its
search missed, 8 were recovered. The other 5 and a sixth that was lost for another
reason:

- **Three name a class that is already an excerpt.** *"The code that combines two `Q`
  objects with `&` or `|` is not shown, because the body of `Q` (lines 50-189) was left
  out."* The model is right and exact. A class's excerpt is its own lines, with its
  methods cut out and a note saying which lines are gone. `Q` is already there so
  nothing is fetched and the method the question is about (`Q._combine`) is inside the
  lines the note mentions. The same happened with the in-memory cache module (lines
  14-117) and `MemoryFileUploadHandler` (lines 197-236).
- **One fetched the class and got the same cut.** For the development server's reloader
  the note named `StatReloader`. It was fetched, as a class, without `tick` and
  `snapshot_files`, which are the answer.
- **One named nothing.** *"The excerpts do not show the full autodetector (lines 755-853
  omitted)"*: lines and no name to look up.
- **One never reached the model.** It was turned away by the gate, below.

So four of the six are one gap: when the model points at a class or at a range of lines
that were left out, the step looked up the name and not what is inside it.

That much is now built: when the note names a class, the two things defined inside it
that the search ranks highest for the question are fetched as well. It was chosen on the
dev half and without spending anything, by putting the notes of saved first drafts
through the lookup and counting how often the right function comes back. That is a count
of what would reach the model, not of answers:

| saved first drafts, questions the search missed | names only | with what is inside a named class |
|---|---|---|
| dev half, Opus 5.5 (13) | 11 | 12 |
| dev half, Haiku 5.5 (13) | 3 | 3 |
| test half, Sonnet 5.5 (13) | 8 | 9 |
| test half, Opus 5.5 (13) | 8 | 9 |

One more question on each set that had a class to look inside, none lost and about 200
characters more code per fetch. The test rows were looked at once, after the setting was
fixed and they say the gap is smaller to close than the four cases above made it look.
Only `Q._combine` comes back. For `MemoryFileUploadHandler` the method that answers the
question is the class's third-ranked, behind two that do not. The reloader's `tick` and
`snapshot_files` are not in the first 500 results for "How does the development server
notice that a source file was modified?" at all. And a note that gives a file path or a
range of lines, with no name, still finds nothing. No answer run has been made with this
in so there is no number for what it does to answers.

The step is also wasteful. It asks again whenever the note names something it can look
up and in 18 of 27 test questions the search had already found the right code and the
note was about something off to the side. A third more calls is the price of not trying
to guess which notes matter.

### The gate asked an approximate index for the nearest chunk

Before any model call, a question is turned away if the closest chunk in the index is
further from it than 0.65. "Closest" came from the same approximate index that search
uses, asked for one neighbour and an approximate index does not always return the
nearest. On the index built for the fetch runs it returned a worse chunk for 8 of the
126 curated questions and for two of them the worse chunk is under the threshold:

| Question | nearest by the index | nearest by an exact scan |
|---|---|---|
| Where is a signed value rejected because it was signed too long ago? (test) | 0.63 | 0.72 |
| Where is a stored password hash upgraded to the current algorithm after the user enters the right password? (dev) | 0.62 | 0.77 |

Both have their answer in the index and got "nothing in the index is close to this
question". The earlier runs did not show this. The index is rebuilt whenever the
embeddings are, the build is not the same twice and the one those runs used happened
to return the true nearest for both: the 0.72 above is the number saved in the earlier
Sonnet run. The threshold was "the highest that turned away no answerable dev question",
which was true of that index and is not true of this one.

The gate now does an exact scan over the repository's embeddings, which is what it
needed all along: one nearest chunk, the true one. On Django that is 54 ms a question
against 19. With it, none of the 126 curated questions is turned away, the two above
score 0.72 and 0.77 and 10 of the 40 questions about absent features are still stopped
before a model call. The answer runs reported in [evaluation.md](evaluation.md#answers)
were made before this fix so each still has its one question lost to the gate.

### The name check flags things that are fine

About one answer in six goes back for a second draft because a statement names something
that is not in its cited lines. Most of those are real and get fixed by citing one more
line. Some are not:

- A statement like *"registered without `wrap`"* names `wrap` to say it is absent. The
  checker sees a name that is not in the lines, which is exactly what the statement says.
  Cost: one more model call and about three seconds. Nothing wrong reaches the reader.
- The checker had a bug of its own. For the code `"%s__iexact" % field` it read the name
  as `s__iexact` so a statement that correctly said `__iexact` was shown with a warning,
  once each in the Sonnet and Haiku runs. Fixed, with a test.

The first kind cannot be fixed by a program that only matches names. Telling "this is
absent" from "this is made up" needs to understand the sentence.

### "Every citation holds" is not "every statement is right"

The check proves that cited lines exist, were shown to the model and contain the names
the statement uses. A second model then read each statement against its cited lines
alone: 80.9% fully backed, 19.1% partly, none unbacked.

I read 14 of the "partly" verdicts against the code. None of the statements was wrong.
In each, something the statement relied on was just outside the cited range: the name of
the enclosing function, the loop around the lines, the other side of a comparison. Two
were also worded loosely (a condition left out, "positionally" where the code passes by
reference). So roughly one statement in five needs the reader to scroll a few lines to
see all of it. The "Show earlier lines" button in the source panel is there for that.

Fourteen is a small sample and the two "no" verdicts on the dev half were both the
judge misreading the code. A model grading a model is a noisy instrument and I would not
quote the 81% to more than one digit.

### The smallest model answered a question it should have declined

Asked about CORS, Haiku 5.5 described Django's generic `OPTIONS`
handler and said in the same answer that this is not CORS handling. Every citation
passed, because every line it cited was real and said what it claimed. The checker has
no notion of whether an answer is an answer to the question. That is 1 of 17 on Haiku and
0 of 17 on the other two, on a set too small to rank them by.

## Dependency graph

### Python: name-only matches

With every edge counted, 16% of the dependents Atlas reports for Django are not
confirmed by jedi and 9% for httpx. I read 62 of them: 50 were correct and jedi had
missed them (it cannot follow `Book.objects.aggregate(...)` through Django's manager).
All 12 wrong ones were `low` confidence edges: a call like `x.render_row()` where nothing
is known about `x`, linked to a method of that name because at most three in the
repository have it. That is why `impact` leaves `low` edges out unless asked and with them out
precision is 0.96 and 0.99.

What is missed (5% of dependents with every edge counted, 6 to 8% at the default
setting) is mostly method calls where the receiver's type is not written anywhere Atlas
reads. Method recall is 0.88 and 0.90, against 0.93 to 1.00 for functions and classes.

Decorators are not part of this. Split by what is above the `def`, at the default setting
and on both repositories together: plain functions 100% of dependents found, plain
methods 86%, properties 79% and other decorated functions and methods 93% (39 targets,
with every miss on one click command). A property is the worst case because it is read as
`obj.name` with no call and nothing says what `obj` is. Code that is only reached at
runtime, such as a signal handler, has no caller in the source and is not in the graph
at all.

### TypeScript: callbacks

Method dependents in Hono are found 43% of the time. The rest of the graph is at 99%.
Half of the 637 missed dependents are on three classes and they all look like this:

```ts
app.get('/users/:id', (c) => c.json({ id: c.req.param('id') }))
```

`c` has no annotation. The compiler knows it is a `Context` because of the declared type
of `app.get`'s second parameter. Atlas reads annotations and constructions and has
nothing to go on. `json` and `param` are too common to match by name.

For a framework whose whole API is "we hand you a context object", this is the main way
code depends on those classes so `atlas impact Context.json` on Hono lists well under
half of what a rename would break. What it does list is right (precision 0.99 overall,
0.91 for methods).

### A mistake caught by measuring

The first TypeScript graph scored 0.96 precision. Reading the wrong edges showed one
cause: `app.get(...)` was being counted as a call to `HandlerInterface`, because `get` is
a property whose type is an interface with call signatures and the resolver followed
the type. The compiler counts that as a use of the property. Dropping those edges took
precision to 0.99. Without a reference to compare against, those would have shipped as
plausible-looking wrong edges.

### Two ways the measurement itself was wrong

Both are in [evaluation.md](evaluation.md#dependency-graph) and belong on this page too,
because they were failures of mine and not of the code. jedi silently stops after 30
files that contain a name, which made Django precision look like 0.55. With that lifted,
its parser cache started evicting files and jedi crashed on popular names, which dropped
the hardest third of the sample and made the numbers look like 0.96 and 0.99. The real
ones are 0.84 and 0.95. A measurement that quietly skips the hard cases gives better
numbers every time so skipped symbols are now counted and printed.

## What I would do next, in order

1. **Use the lines and paths an answer points at.** The fetch step took Sonnet 5.5 from
   51 to 58 of 64 on names alone. What it still misses often says exactly where to look
   ("lines 14-117 of `locmem.py` were left out") and a path would also settle which of
   several functions with one name is meant.
2. **A larger question set, then revisit fusion.** The test half says fusion costs
   curated questions more than it gains. The dev half does not say it clearly enough to
   act on.
3. **Infer callback parameter types in TypeScript.** It is most of the method gap and
   it is a well-defined piece of work: the declared type of the parameter the callback is
   passed as.
4. **Questions about a TypeScript repository and about a codebase the model has never
   seen.** Both are gaps in what was measured, not in what was built. The second matters
   more now: the fetch step works best when the model can name code it was not shown.
