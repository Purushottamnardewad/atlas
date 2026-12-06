from types import SimpleNamespace

import anthropic
import pytest
from typer.testing import CliRunner

from atlas import cli
from atlas.answer import pipeline, prompt
from atlas.answer.claude import ClaudeGenerator, Generation, GeneratorError, cost
from atlas.answer.excerpts import Excerpt, load_excerpts, render
from atlas.answer.model import (
    AMBIGUOUS,
    DECLINED,
    NO_MATCH,
    NO_SUCH_FILE,
    NO_SUCH_LINES,
    NOT_IN_EXCERPTS,
    NOT_SHOWN,
    OK,
    UNVERIFIABLE,
    Citation,
    Claim,
    Draft,
    Usage,
)
from atlas.answer.pipeline import Answerer, build_answerer, named_but_not_shown
from atlas.answer.route import asks_about_dependents, named_symbols, route
from atlas.answer.verify import (
    KnownFile,
    check_claims,
    has_problems,
    named_identifiers,
    settle,
)
from atlas.config import get_settings
from atlas.embedding import store as embedding_store
from atlas.embedding.hashing import HashingEmbedder
from atlas.indexing import index_repo
from atlas.retrieval import registry
from atlas.retrieval.base import Hit
from atlas.retrieval.vector import VectorRetriever
from support import commit_all, write_repo

runner = CliRunner()

# line numbers below count from the blank first line each file starts with
SHOP = {
    "shop/__init__.py": "",
    "shop/pricing.py": '''
        TAX_RATE = 0.2

        class Money:
            """An amount in cents."""

            def __init__(self, cents):
                self.cents = cents

            def rounded(self):
                return round(self.cents)

        def tax(amount: Money):
            """Work out the tax owed on an amount."""
            return amount.rounded() * TAX_RATE

        def total(cart):
            return tax(cart.subtotal)
    ''',
    "shop/orders.py": """
        from shop.pricing import Money, total

        class Order:
            def price(self, cart):
                return total(cart)

        def checkout(order: Order, cart):
            return order.price(cart)
    """,
}
PRICING = "shop/pricing.py"


def claim(text: str, *cited: tuple[str, int, int]) -> Claim:
    return Claim(
        text=text,
        citations=[Citation(path=p, start_line=a, end_line=b) for p, a, b in cited],
    )


def draft(*claims: Claim, answerable: bool = True, missing: str = "") -> Draft:
    return Draft(answerable=answerable, claims=list(claims), missing=missing)


class Scripted:
    """Stands in for the model: hands back the drafts it was given, in order."""

    name = "scripted"

    def __init__(self, *drafts: Draft | None) -> None:
        self._drafts = list(drafts)
        self.messages: list[str] = []
        self.systems: list[str] = []

    def generate(self, system: str, message: str) -> Generation:
        self.systems.append(system)
        self.messages.append(message)
        reply = self._drafts.pop(0)
        return Generation(reply, "end_turn" if reply else "refusal", Usage(1, 100, 10))


class Fixed:
    """A retriever that always returns the same symbols."""

    name = "fixed"

    def __init__(self, symbol_ids: list[int]) -> None:
        self._ids = symbol_ids

    def search(self, query: str, k: int) -> list[Hit]:
        return [Hit(s, 1.0) for s in self._ids[:k]]


@pytest.fixture
def shop(db, tmp_path):
    root = write_repo(tmp_path / "shop", SHOP)
    commit_all(root, "first")
    report = index_repo(db, root)
    repo_id = db.execute("select id from repos where name = %s", (report.repo,)).fetchone()[0]
    ids = dict(db.execute("select qualified_name, id from symbols where repo_id = %s", (repo_id,)))
    return db, repo_id, ids


def answerer(shop, generator, names=("shop.pricing.tax", "shop.pricing.total"), **options):
    conn, repo_id, ids = shop
    return Answerer(conn, repo_id, Fixed([ids[n] for n in names]), generator, **options)


# -- excerpts ----------------------------------------------------------------


@pytest.mark.db
def test_excerpts_carry_real_line_numbers(shop):
    conn, _, ids = shop

    (excerpt,) = load_excerpts(conn, [ids["shop.pricing.tax"]])

    assert excerpt.location == "shop/pricing.py:13-15"
    assert excerpt.lines[0] == (13, "def tax(amount: Money):")
    assert "13: def tax(amount: Money):" in render([excerpt])
    assert 'symbol="shop.pricing.tax" kind="function"' in render([excerpt])


@pytest.mark.db
def test_excerpt_of_a_class_says_which_lines_were_cut_out(shop):
    conn, _, ids = shop

    (excerpt,) = load_excerpts(conn, [ids["shop.pricing.Money"]])

    # the class line and its docstring. the two methods are symbols of their own
    assert [n for n, _ in excerpt.lines] == [4, 5]
    assert "[lines 6-11 are not shown]" in render([excerpt])


@pytest.mark.db
def test_excerpt_marks_a_method_cut_out_of_the_middle(db, tmp_path):
    source = "class A:\n    x = 1\n\n    def f(self):\n        pass\n\n    y = 2\n"
    report = index_repo(db, write_repo(tmp_path / "mid", {"mid.py": source}))
    repo_id = db.execute("select id from repos where name = %s", (report.repo,)).fetchone()[0]
    ids = dict(db.execute("select qualified_name, id from symbols where repo_id = %s", (repo_id,)))

    text = render(load_excerpts(db, [ids["mid.A"]]))

    assert "2:     x = 1" in text and "7:     y = 2" in text
    assert "[lines 4-5 are not shown]" in text
    assert "def f" not in text


@pytest.mark.db
def test_long_symbols_and_long_lists_are_cut_to_the_budget(db, tmp_path):
    body = "\n".join(f"    step_{i} = compute_something_long_enough({i})" for i in range(200))
    files = {"big.py": f"def huge():\n{body}\n", "small.py": "def tiny():\n    return 1\n"}
    report = index_repo(db, write_repo(tmp_path / "big", files))
    repo_id = db.execute("select id from repos where name = %s", (report.repo,)).fetchone()[0]
    ids = dict(db.execute("select qualified_name, id from symbols where repo_id = %s", (repo_id,)))

    (cut,) = load_excerpts(db, [ids["big.huge"]], per_symbol=3000)
    assert cut.cut is not None and cut.cut[1] == 201
    assert f"[lines {cut.cut[0]}-201 are not shown]" in render([cut])
    assert cut.end_line == cut.cut[0] - 1

    # the first symbol always gets in. the second no longer fits
    assert len(load_excerpts(db, [ids["big.huge"], ids["small.tiny"]], total=1000)) == 1


# -- the verifier --------------------------------------------------------------


def excerpt_of(path: str, name: str, lines: dict[int, str], kind: str = "function") -> Excerpt:
    return Excerpt(path, kind, name, sorted(lines.items()))


TAX = excerpt_of(
    PRICING,
    "shop.pricing.tax",
    {
        13: "def tax(amount: Money):",
        14: '    """Work out the tax owed on an amount."""',
        15: "    return amount.rounded() * TAX_RATE",
    },
)
TOTAL = excerpt_of(
    PRICING, "shop.pricing.total", {17: "def total(cart):", 18: "    return tax(cart.subtotal)"}
)
FILES = {PRICING: KnownFile(18, {**dict(TAX.lines), **dict(TOTAL.lines), 2: "TAX_RATE = 0.2"})}


def check(*claims: Claim, excerpts=(TAX, TOTAL)):
    return check_claims(list(claims), list(excerpts), FILES)


def test_a_citation_of_shown_lines_passes():
    (checked,) = check(claim("`tax` multiplies by `TAX_RATE`.", (PRICING, 13, 15)))

    assert checked.verified
    assert checked.citations[0].status == OK
    assert checked.citations[0].symbols == ["shop.pricing.tax"]


def test_each_way_a_citation_can_fail():
    statuses = [
        check(claim("x", cited))[0].citations[0].status
        for cited in (
            ("shop/billing.py", 1, 5),  # no such file
            (PRICING, 15, 40),  # runs past the end
            (PRICING, 15, 13),  # backwards
            (PRICING, 0, 2),  # line 0
            (PRICING, 2, 2),  # a real line the model was never shown
            (PRICING, 2, 15),  # starts outside what was shown
        )
    ]

    assert statuses == [
        NO_SUCH_FILE,
        NO_SUCH_LINES,
        NO_SUCH_LINES,
        NO_SUCH_LINES,
        NOT_SHOWN,
        NOT_SHOWN,
    ]


def test_blank_lines_between_two_shown_stretches_are_let_through():
    # line 16 is blank and belongs to neither function
    (checked,) = check(claim("`total` calls `tax`.", (PRICING, 13, 18)))

    assert checked.citations[0].status == OK
    assert set(checked.citations[0].symbols) == {"shop.pricing.tax", "shop.pricing.total"}


def test_a_path_written_with_a_leading_dot_slash_still_matches():
    (checked,) = check(claim("`tax` is here.", ("./shop/pricing.py", 13, 13)))

    assert checked.citations[0].status == OK
    assert checked.citations[0].path == PRICING


def test_names_in_a_statement_must_be_in_the_lines_it_cites():
    (wrong,) = check(claim("`tax` calls `apply_discount` first.", (PRICING, 13, 15)))
    (right,) = check(claim("`total` passes `cart.subtotal` to `tax`.", (PRICING, 17, 18)))

    assert wrong.unsupported == ["apply_discount"]
    assert wrong.grounded and not wrong.verified
    assert right.unsupported == []


def test_the_symbol_name_and_path_count_as_evidence():
    # line 15 alone mentions neither `tax` nor `pricing`, but it is inside tax() in pricing.py
    (checked,) = check(claim("`shop.pricing.tax` uses `TAX_RATE`.", (PRICING, 15, 15)))

    assert checked.unsupported == []


def test_a_name_glued_to_a_format_directive_is_still_found():
    lookup = excerpt_of(
        PRICING,
        "shop.pricing.find",
        {
            20: "def find(field, value):",
            21: '    return {"%s__iexact" % field: value, "%(key)s": 1}',
        },
    )
    (checked,) = check(
        claim("`find` builds an `__iexact` lookup and a `key` entry.", (PRICING, 20, 21)),
        excerpts=[lookup],
    )

    assert checked.unsupported == []


def test_which_words_count_as_names():
    text = "`Money.rounded()` returns `None` when retry_count is 0, unlike JavaScript."

    assert named_identifiers(text) == ["Money", "rounded", "retry_count"]


def test_settling_drops_what_has_no_valid_citation_left():
    checked = check(
        claim("`tax` is here.", (PRICING, 13, 15), ("nowhere.py", 1, 2)),
        claim("`total` is there.", ("nowhere.py", 1, 2)),
        claim("`tax` calls `apply_discount`.", (PRICING, 13, 15)),
        claim("Nothing cited."),
    )
    assert has_problems(checked)

    kept, dropped = settle(checked)

    assert [c.text for c in kept] == ["`tax` is here.", "`tax` calls `apply_discount`."]
    assert [len(c.citations) for c in kept] == [1, 1]
    assert kept[1].unsupported == ["apply_discount"]
    assert [c.text for c in dropped] == ["`total` is there.", "Nothing cited."]


def test_repair_note_spells_out_every_problem():
    checked = check(
        claim("`tax` is fine.", (PRICING, 13, 15)),
        claim("`total` is off.", (PRICING, 2, 2), ("gone.py", 1, 1)),
        claim("`tax` calls `apply_discount`.", (PRICING, 13, 15)),
        claim("No citation at all."),
    )

    note = prompt.repair_note(checked)

    assert "cited shop/pricing.py:13-15 (fine)" in note
    assert "shop/pricing.py:2 (problem: the range includes lines that are not in the" in note
    assert "gone.py:1 (problem: there is no such file" in note
    assert "the cited lines do not contain `apply_discount`" in note
    assert "problem: no citation" in note


# -- routing -------------------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "What depends on `Money.rounded`?",
        "who calls tax?",
        "Which functions use Money?",
        "Where is total used?",
        "callers of shop.pricing.tax",
        "What would break if I change Money?",
        "Is it safe to remove total?",
        "What subclasses Order?",
    ],
)
def test_dependency_questions_are_recognised(question):
    assert asks_about_dependents(question)


@pytest.mark.parametrize(
    "question",
    [
        "Where is the tax worked out?",
        "How does checkout price an order?",
        "Where is the view function actually called?",
    ],
)
def test_other_questions_are_not(question):
    # the last one has the wording but names nothing, which route() sorts out
    assert asks_about_dependents(question) == ("called" in question)


def test_names_are_picked_out_of_a_question():
    assert named_symbols("What depends on `Money.rounded()` and on checkout_order?") == [
        "Money.rounded",
        "checkout_order",
    ]
    assert named_symbols("Who uses Money in the shop?") == ["Money"]
    assert named_symbols("Where is the view function actually called?") == []


@pytest.mark.db
def test_route_needs_both_the_wording_and_a_known_symbol(shop):
    conn, repo_id, ids = shop

    found = route(conn, repo_id, "What depends on `Money.rounded`?")
    assert found.mode == "impact" and found.matches[0].id == ids["shop.pricing.Money.rounded"]
    assert not found.ambiguous

    assert route(conn, repo_id, "How does `Money.rounded` work?").mode == "search"
    assert route(conn, repo_id, "What depends on `Basket.add`?").mode == "search"
    assert route(conn, repo_id, "Where is the view function actually called?").mode == "search"
    assert route(conn, repo_id, "Money", assume_dependents=True).mode == "impact"


# -- the whole thing, with a scripted model -----------------------------------


GOOD = draft(
    claim("`tax` multiplies the rounded amount by `TAX_RATE`.", (PRICING, 13, 15)),
    claim("`total` hands `cart.subtotal` to `tax`.", (PRICING, 17, 18)),
)


@pytest.mark.db
def test_a_clean_answer_takes_one_call(shop):
    model = Scripted(GOOD)

    answer = answerer(shop, model).ask("Where is tax worked out?")

    assert answer.answered and answer.mode == "search"
    assert [c.verified for c in answer.claims] == [True, True]
    assert not answer.repaired and not answer.dropped
    assert answer.usage == Usage(1, 100, 10)
    assert model.systems == [prompt.SEARCH_SYSTEM]
    assert model.messages[0].endswith("Question: Where is tax worked out?")
    assert "13: def tax(amount: Money):" in model.messages[0]


@pytest.mark.db
def test_a_bad_citation_gets_one_repair(shop):
    bad = draft(claim("`tax` multiplies by `TAX_RATE`.", (PRICING, 1, 15)), GOOD.claims[1])
    model = Scripted(bad, GOOD)

    answer = answerer(shop, model).ask("Where is tax worked out?")

    assert answer.answered and answer.repaired
    assert answer.usage.calls == 2
    assert [c.verified for c in answer.claims] == [True, True]
    # the first draft is kept for the record, failure and all
    assert answer.attempts[0][0].citations[0].status == NOT_SHOWN
    assert "You answered this once already" in model.messages[1]
    assert model.messages[1].startswith(model.messages[0])


@pytest.mark.db
def test_what_still_fails_after_the_repair_is_dropped(shop):
    bad = draft(claim("`tax` is in billing.", ("shop/billing.py", 1, 9)), GOOD.claims[1])
    model = Scripted(bad, bad)

    answer = answerer(shop, model).ask("Where is tax worked out?")

    assert answer.answered
    assert [c.text for c in answer.claims] == [GOOD.claims[1].text]
    assert [c.text for c in answer.dropped] == ["`tax` is in billing."]
    assert model.messages == model.messages[:2]


@pytest.mark.db
def test_a_repair_that_makes_things_worse_is_not_used(shop):
    half = draft(GOOD.claims[0], claim("`total` is elsewhere.", ("gone.py", 1, 2)))
    worse = draft(claim("`total` is elsewhere.", ("gone.py", 1, 2)))

    answer = answerer(shop, Scripted(half, worse)).ask("Where is tax worked out?")

    assert answer.answered and len(answer.attempts) == 2
    assert [c.text for c in answer.claims] == [GOOD.claims[0].text]


@pytest.mark.db
def test_no_answer_when_nothing_can_be_verified(shop):
    invented = draft(claim("`tax` is in billing.", ("shop/billing.py", 1, 9)))

    answer = answerer(shop, Scripted(invented, invented)).ask("Where is tax worked out?")

    assert not answer.answered and answer.reason == UNVERIFIABLE
    assert answer.claims == [] and len(answer.dropped) == 1


@pytest.mark.db
def test_the_model_can_say_the_code_is_not_there(shop):
    model = Scripted(draft(answerable=False, missing="Nothing here handles GraphQL."))

    answer = answerer(shop, model).ask("Where is the GraphQL schema built?")

    assert not answer.answered and answer.reason == NOT_IN_EXCERPTS
    assert answer.detail == "Nothing here handles GraphQL."
    assert answer.usage.calls == 1


# what search brings back in the tests below: `total`, which calls `tax`, and
# not `tax` itself
ONLY_TOTAL = ("shop.pricing.total",)
PARTIAL = draft(GOOD.claims[1], missing="The body of `tax` is not in the excerpts.")


@pytest.mark.db
def test_code_the_draft_says_is_missing_is_fetched_and_asked_about_again(shop):
    model = Scripted(PARTIAL, GOOD)

    answer = answerer(shop, model, names=ONLY_TOTAL).ask("Where is tax worked out?")

    assert answer.answered and answer.usage.calls == 2
    assert [e.qualified_name for e in answer.fetched] == ["shop.pricing.tax"]
    assert [e.qualified_name for e in answer.excerpts] == ["shop.pricing.total", "shop.pricing.tax"]
    assert "13: def tax(amount: Money):" not in model.messages[0]
    assert "13: def tax(amount: Money):" in model.messages[1]
    # the second message is the question over more code, not a correction
    assert "You answered this once already" not in model.messages[1]
    assert model.messages[1].endswith("Question: Where is tax worked out?")
    assert [c.verified for c in answer.claims] == [True, True]
    # the draft that was replaced does not count as a failed attempt
    assert not answer.repaired and answer.detail == ""


@pytest.mark.db
def test_a_fetch_can_turn_no_answer_into_an_answer(shop):
    nothing = draft(answerable=False, missing="None of this is `tax` from `shop.pricing`.")
    model = Scripted(nothing, GOOD)

    answer = answerer(shop, model, names=ONLY_TOTAL).ask("Where is tax worked out?")

    assert answer.answered and [c.verified for c in answer.claims] == [True, True]


@pytest.mark.db
def test_still_no_answer_after_a_fetch_keeps_the_later_note(shop):
    first = draft(answerable=False, missing="Maybe `tax` handles GraphQL.")
    second = draft(answerable=False, missing="Nothing here handles GraphQL.")
    model = Scripted(first, second)

    answer = answerer(shop, model, names=ONLY_TOTAL).ask("Where is the GraphQL schema built?")

    assert not answer.answered and answer.reason == NOT_IN_EXCERPTS
    assert answer.detail == "Nothing here handles GraphQL."
    assert answer.usage.calls == 2


@pytest.mark.db
def test_a_second_draft_that_is_no_use_leaves_the_first_one_standing(shop):
    # the first draft guesses at the lines of `tax` before it has seen them
    guess = claim("`tax` multiplies by `TAX_RATE`.", (PRICING, 13, 15))
    first = draft(GOOD.claims[1], guess, missing=PARTIAL.missing)
    model = Scripted(first, None, first)

    answer = answerer(shop, model, names=ONLY_TOTAL).ask("Where is tax worked out?")

    assert answer.answered and answer.usage.calls == 3
    assert [c.text for c in answer.claims] == [GOOD.claims[1].text]
    # fetched afterwards or not, lines a draft was not shown are not evidence for it
    assert [c.text for c in answer.dropped] == [guess.text]
    assert answer.attempts[0][1].citations[0].status == NOT_SHOWN
    assert answer.detail == PARTIAL.missing
    # the repair is asked over what the first draft saw
    assert model.messages[2].startswith(model.messages[0])


@pytest.mark.db
def test_nothing_is_fetched_without_a_name_the_index_knows(shop):
    shown = draft(GOOD.claims[0], missing="`tax` is here, but no `graphql_schema` or CORS code.")
    off = Scripted(PARTIAL)

    answer = answerer(shop, Scripted(shown)).ask("Where is tax worked out?")
    switched_off = answerer(shop, off, names=ONLY_TOTAL, fetch_missing=False).ask("Where is tax?")

    assert answer.answered and answer.usage.calls == 1 and not answer.fetched
    assert switched_off.usage.calls == 1 and not switched_off.fetched
    assert switched_off.detail == PARTIAL.missing


@pytest.mark.db
def test_a_dependency_question_never_fetches(shop):
    model = Scripted(draft(GOOD.claims[1], missing="The body of `Money` is not shown."))

    answer = answerer(shop, model).ask("What depends on `shop.pricing.tax`?")

    assert answer.mode == "impact" and answer.usage.calls == 1 and not answer.fetched


@pytest.mark.db
def test_a_vague_name_means_the_one_in_a_file_already_being_read(db, tmp_path):
    files = {f"jobs/{n}.py": "\nclass Job:\n    def run(self):\n        return 1\n" for n in "abcd"}
    root = write_repo(tmp_path / "jobs", {"jobs/__init__.py": "", **files})
    commit_all(root, "first")
    report = index_repo(db, root)
    repo_id = db.execute("select id from repos where name = %s", (report.repo,)).fetchone()[0]
    ids = dict(db.execute("select qualified_name, id from symbols where repo_id = %s", (repo_id,)))
    reading = load_excerpts(db, [ids["jobs.b.Job"]])
    note = "The body of `run` is not shown, e.g. in `Job.run`. Neither is `nothing_like_this`."

    assert named_but_not_shown(db, repo_id, note, reading) == [ids["jobs.b.Job.run"]]
    # four files have one, and nothing says which is meant
    assert named_but_not_shown(db, repo_id, note, []) == []
    exact = "`jobs.c.Job.run` and `jobs.d.Job.run` are not shown."
    assert named_but_not_shown(db, repo_id, exact, reading, limit=1) == [ids["jobs.c.Job.run"]]


@pytest.mark.db
def test_naming_a_class_brings_the_methods_the_search_ranks_highest(shop):
    conn, repo_id, ids = shop
    money, rounded, init = (
        ids[f"shop.pricing.{n}"] for n in ("Money", "Money.rounded", "Money.__init__")
    )
    shown = load_excerpts(conn, [money])
    note = "The body of `Money` (lines 7-11) was left out."

    def fetch(ranking, excerpts=shown, **options):
        return named_but_not_shown(conn, repo_id, note, excerpts, ranking=ranking, **options)

    # the class is already there. what is wanted is inside it
    assert fetch(lambda: [ids["shop.pricing.tax"], rounded, init]) == [rounded, init]
    assert fetch(lambda: [init, rounded], limit=1) == [init]
    # a class that was not shown comes first, then its methods
    assert fetch(lambda: [rounded], excerpts=[]) == [money, rounded]
    # nothing inside it ranks for this question, or nobody is ranking
    assert fetch(lambda: []) == [] and fetch(None) == []
    # a method that is already an excerpt is not fetched again
    assert fetch(lambda: [rounded, init], excerpts=load_excerpts(conn, [money, rounded])) == [init]


@pytest.mark.db
def test_a_draft_that_points_at_a_class_gets_its_methods(shop):
    names = ("shop.pricing.total", "shop.pricing.Money", "shop.pricing.Money.rounded")
    pointed = draft(GOOD.claims[1], missing="How `Money` rounds is in lines 7-11, not shown.")
    full = draft(GOOD.claims[1], claim("`rounded` rounds `cents`.", (PRICING, 10, 11)))
    model = Scripted(pointed, full)

    # the search shows two symbols and ranks a third just below them
    answer = answerer(shop, model, names=names, k=2).ask("How is money rounded?")

    assert [e.qualified_name for e in answer.fetched] == ["shop.pricing.Money.rounded"]
    assert "def rounded(self):" not in model.messages[0]
    assert "def rounded(self):" in model.messages[1]
    assert answer.answered and [c.verified for c in answer.claims] == [True, True]


@pytest.mark.db
def test_a_refusal_is_not_an_answer(shop):
    answer = answerer(shop, Scripted(None)).ask("Where is tax worked out?")

    assert not answer.answered and answer.reason == DECLINED


@pytest.mark.db
def test_a_question_far_from_everything_never_reaches_the_model(shop):
    model = Scripted()
    far = answerer(shop, model, closeness=lambda q: 0.4, min_similarity=0.65)
    near = answerer(shop, Scripted(GOOD), closeness=lambda q: 0.8, min_similarity=0.65)

    answer = far.ask("Where are Kafka offsets committed?")

    assert not answer.answered and answer.reason == NO_MATCH
    assert answer.similarity == 0.4 and answer.usage.calls == 0
    assert model.messages == []
    assert near.ask("Where is tax worked out?").answered


@pytest.mark.db
def test_the_gate_measures_closeness_with_an_exact_scan(shop, monkeypatch):
    conn, repo_id, _ = shop
    embedder = HashingEmbedder()
    embedding_store.embed_repo(conn, repo_id, embedder)
    built: list[dict] = []

    class Watched(VectorRetriever):
        def __init__(self, *args, **options) -> None:
            built.append(options)
            super().__init__(*args, **options)

    monkeypatch.setattr(pipeline, "VectorRetriever", Watched)
    context = registry.Context(conn, repo_id, lambda: embedder)
    model = Scripted()

    # no gate without embeddings to measure against
    build_answerer(context, model, retriever="keyword", min_similarity=0.99)
    gated = build_answerer(context, model, retriever="vector", min_similarity=0.99)
    answer = gated.ask("Where are Kafka offsets committed?")

    # the approximate index can return a chunk that is not the nearest, which
    # is enough to turn away a question the repo does answer
    assert built == [{"test_weight": 1.0, "exact": True}]
    assert answer.reason == NO_MATCH and model.messages == []


@pytest.mark.db
def test_a_dependency_question_is_answered_from_the_graph(shop):
    conn, _, ids = shop
    explained = draft(
        claim("`total` calls `tax` on the cart's subtotal.", (PRICING, 17, 18)),
    )
    model = Scripted(explained)

    # the retriever would return nothing useful. it is not asked
    answer = answerer(shop, model, names=()).ask("What depends on `shop.pricing.tax`?")

    assert answer.answered and answer.mode == "impact"
    assert answer.target.id == ids["shop.pricing.tax"]
    direct = [d.symbol.qualified_name for d in answer.dependents if d.distance == 1]
    assert direct == ["shop.pricing.total"]
    assert {d.symbol.qualified_name for d in answer.dependents} >= {
        "shop.pricing.total",
        "shop.orders.Order.price",
    }
    assert model.systems == [prompt.IMPACT_SYSTEM]
    assert 'relation="calls" to="shop.pricing.tax" at="18" confidence="high"' in model.messages[0]
    assert "Direct dependents found: 1. Excerpts are given for 1 of them." in model.messages[0]
    assert answer.claims[0].verified


@pytest.mark.db
def test_nothing_depending_on_a_symbol_needs_no_model(shop):
    model = Scripted()

    answer = answerer(shop, model).ask("What calls `shop.orders.checkout`?")

    assert answer.answered and answer.claims == [] and answer.dependents == []
    assert "nothing in this repo depends on it" in answer.detail
    assert model.messages == []


@pytest.mark.db
def test_a_name_shared_by_several_symbols_is_asked_about(db, tmp_path):
    files = {"a.py": "def run():\n    pass\n", "b.py": "def run():\n    pass\n"}
    report = index_repo(db, write_repo(tmp_path / "twins", files))
    repo_id = db.execute("select id from repos where name = %s", (report.repo,)).fetchone()[0]

    answer = Answerer(db, repo_id, Fixed([]), Scripted()).ask("Who calls `run`?")

    assert not answer.answered and answer.reason == AMBIGUOUS
    assert sorted(c.qualified_name for c in answer.candidates) == ["a.run", "b.run"]


# -- the Claude client, without the network -------------------------------------


class StubMessages:
    def __init__(self, text: str, stop_reason: str = "end_turn") -> None:
        self._text = text
        self._stop_reason = stop_reason
        self.requests: list[dict] = []

    def create(self, **request):
        self.requests.append(request)
        return SimpleNamespace(
            content=[
                SimpleNamespace(type="thinking", thinking=""),
                SimpleNamespace(type="text", text=self._text),
            ],
            stop_reason=self._stop_reason,
            usage=SimpleNamespace(input_tokens=1200, output_tokens=300),
        )


def stub_client(messages: StubMessages):
    return SimpleNamespace(messages=messages, api_key="test", auth_token=None, credentials=None)


def test_claude_reply_is_parsed_into_a_draft():
    messages = StubMessages(GOOD.model_dump_json())
    generator = ClaudeGenerator("claude-opus-5-5", effort="low", client=stub_client(messages))

    generation = generator.generate("system text", "the message")

    assert generation.draft == GOOD
    assert generation.usage == Usage(1, 1200, 300)
    (request,) = messages.requests
    assert request["model"] == "claude-opus-5-5"
    assert request["system"] == "system text"
    assert request["messages"] == [{"role": "user", "content": "the message"}]
    assert request["output_config"]["effort"] == "low"
    schema = request["output_config"]["format"]["schema"]
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert set(schema["properties"]) == {"answerable", "claims", "missing"}
    assert schema["additionalProperties"] is False
    # no sampling settings: the current models reject them
    assert "temperature" not in request


def test_claude_refusals_and_cut_off_replies_give_no_draft():
    refused = ClaudeGenerator("m", client=stub_client(StubMessages("", "refusal")))
    cut_off = ClaudeGenerator(
        "m", client=stub_client(StubMessages('{"answerable": tr', "max_tokens"))
    )

    assert refused.generate("s", "m").draft is None
    assert refused.generate("s", "m").stop_reason == "refusal"
    assert cut_off.generate("s", "m").draft is None
    assert cut_off.generate("s", "m").stop_reason == "max_tokens"
    assert "effort" not in refused._client.messages.requests[0]["output_config"]


@pytest.fixture
def no_credentials(monkeypatch, tmp_path):
    """Make sure nothing on this machine can stand in for an API key."""
    for name in (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_PROFILE",
        "ANTHROPIC_CONFIG_DIR",
        "XDG_CONFIG_HOME",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))  # no saved login to fall back on
    monkeypatch.chdir(tmp_path)  # away from any .env
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_a_missing_key_is_reported_before_any_request(no_credentials):
    with pytest.raises(GeneratorError, match="Put ANTHROPIC_API_KEY in"):
        ClaudeGenerator("claude-opus-5-5")


def test_api_errors_become_one_kind_of_error():
    class Unreachable:
        def create(self, **request):
            raise anthropic.APIConnectionError(request=None)

    generator = ClaudeGenerator("m", client=stub_client(Unreachable()))

    with pytest.raises(GeneratorError, match="could not reach"):
        generator.generate("s", "m")


def test_cost_uses_list_prices():
    assert cost("claude-opus-5-5", Usage(1, 1_000_000, 100_000)) == pytest.approx(6.0)
    assert cost("some-other-model", Usage(1, 10, 10)) is None


# -- the command ----------------------------------------------------------------


@pytest.fixture
def cli_shop(cli_db, tmp_path, monkeypatch):
    root = write_repo(tmp_path / "shop", SHOP)
    commit_all(root, "first")
    assert runner.invoke(cli.app, ["index", str(root)]).exit_code == 0

    def use(model: Scripted) -> Scripted:
        monkeypatch.setattr(cli, "_build_generator", lambda name: model)
        return model

    return use


@pytest.mark.db
def test_ask_prints_statements_with_numbered_sources(cli_shop):
    flagged = draft(
        GOOD.claims[0],
        claim("`total` also calls `apply_discount`.", (PRICING, 17, 18)),
        claim("`Money` lives in billing.", ("shop/billing.py", 1, 3)),
        missing="How the cart computes its subtotal.",
    )
    cli_shop(Scripted(flagged, flagged))

    result = runner.invoke(cli.app, ["ask", "Where is tax worked out?", "-R", "keyword"])

    assert result.exit_code == 0, result.output
    assert "`tax` multiplies the rounded amount by `TAX_RATE`. [1]" in result.output
    assert "[1] shop/pricing.py:13-15  pricing.tax" in result.output
    assert "[2] shop/pricing.py:17-18  pricing.total" in result.output
    assert "check this one: the cited lines do not mention apply_discount" in result.output
    assert "1 statement left out" in result.output
    assert "Not covered: How the cart computes its subtotal." in result.output
    assert "billing.py" not in result.output
    assert "2 calls" in result.output


@pytest.mark.db
def test_ask_says_so_when_there_is_no_answer(cli_shop):
    cli_shop(Scripted(draft(answerable=False, missing="No GraphQL code in the excerpts.")))

    result = runner.invoke(cli.app, ["ask", "Where is the tax schema built?", "-R", "keyword"])

    assert result.exit_code == 0, result.output
    assert result.output.strip() == "No answer: No GraphQL code in the excerpts."


@pytest.mark.db
def test_ask_about_dependents_shows_what_the_graph_found(cli_shop):
    cli_shop(Scripted(draft(claim("`total` calls `tax`.", (PRICING, 17, 18)))))

    result = runner.invoke(cli.app, ["ask", "What calls `shop.pricing.tax`?", "-R", "keyword"])

    assert result.exit_code == 0, result.output
    assert "function shop.pricing.tax  shop/pricing.py:13-15" in result.output
    assert "1 direct dependents, 3 within reach" in result.output
    assert "`total` calls `tax`. [1]" in result.output


def test_ask_without_a_key_fails_with_the_reason(no_credentials):
    result = runner.invoke(cli.app, ["ask", "anything"])

    assert result.exit_code == 1
    assert "Put ANTHROPIC_API_KEY in the environment or in .env" in result.output
