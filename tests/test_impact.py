import json

import pytest
from typer.testing import CliRunner

from atlas.cli import app
from atlas.eval import impact as impact_eval
from atlas.eval.impact import Tally
from atlas.graph import queries
from atlas.graph.impact import dependents, weakest
from atlas.indexing import index_repo
from support import commit_all, write_repo

runner = CliRunner()

SHOP = {
    "shop/__init__.py": "",
    "shop/pricing.py": """
        class Money:
            def __init__(self, cents):
                self.cents = cents

            def rounded(self):
                return self.cents

        def tax(amount: Money):
            return amount.rounded()

        def total(cart):
            return tax(cart.subtotal)
    """,
    "shop/orders.py": """
        from shop.pricing import Money, total

        class Order:
            def price(self, cart):
                return total(cart)

            def refund(self, payment):
                payment.mark_refunded()

        def checkout(order: Order, cart):
            return order.price(cart)

        def gift():
            return Money(0)
    """,
    "shop/payments.py": """
        class Payment:
            def mark_refunded(self):
                pass
    """,
}


@pytest.fixture
def shop(db, tmp_path):
    root = write_repo(tmp_path / "shop", SHOP)
    commit = commit_all(root, "first")
    report = index_repo(db, root)
    repo_id = db.execute("select id from repos where name = %s", (report.repo,)).fetchone()[0]
    return db, repo_id, root, commit


def found(conn, repo_id, symbol, **options) -> dict[str, tuple[int, str, str]]:
    [target] = queries.lookup_symbol(conn, repo_id, symbol)
    return {
        d.symbol.qualified_name: (d.distance, d.confidence, d.kind)
        for d in dependents(conn, target.id, **options)
    }


def test_weakest_link():
    assert weakest("high", "low") == "low"
    assert weakest("medium", "high") == "medium"
    assert weakest("high", "high") == "high"


# -- walking the graph -----------------------------------------------------


@pytest.mark.db
def test_direct_dependents(shop):
    conn, repo_id, _, _ = shop

    assert found(conn, repo_id, "shop.pricing.tax") == {"shop.pricing.total": (1, "high", "calls")}


@pytest.mark.db
def test_dependents_several_steps_away(shop):
    conn, repo_id, _, _ = shop

    result = found(conn, repo_id, "shop.pricing.tax", depth=3)

    assert result == {
        "shop.pricing.total": (1, "high", "calls"),
        # orders.py imports total by name, and Order.price calls it
        "shop.orders": (2, "high", "imports"),
        "shop.orders.Order.price": (2, "high", "calls"),
        # checkout reaches price through a typed parameter
        "shop.orders.checkout": (3, "medium", "calls"),
    }


@pytest.mark.db
def test_a_chain_is_as_sure_as_its_weakest_edge(shop):
    conn, repo_id, _, _ = shop

    # tax() -> Money.rounded is through a typed parameter (medium). everything
    # that reaches rounded through tax inherits that doubt
    result = found(conn, repo_id, "Money.rounded", depth=3)

    assert result["shop.pricing.tax"] == (1, "medium", "calls")
    assert result["shop.pricing.total"] == (2, "medium", "calls")
    assert result["shop.orders.Order.price"] == (3, "medium", "calls")


@pytest.mark.db
def test_minimum_confidence_cuts_the_walk(shop):
    conn, repo_id, _, _ = shop

    # Order.refund -> Payment.mark_refunded is a name-only match
    assert found(conn, repo_id, "Payment.mark_refunded") == {
        "shop.orders.Order.refund": (1, "low", "calls")
    }
    assert found(conn, repo_id, "Payment.mark_refunded", min_confidence="medium") == {}
    assert found(conn, repo_id, "Money.rounded", depth=3, min_confidence="high") == {}


@pytest.mark.db
def test_a_class_stands_for_its_methods(shop):
    conn, repo_id, _, _ = shop

    with_members = found(conn, repo_id, "shop.pricing.Money")
    alone = found(conn, repo_id, "shop.pricing.Money", include_members=False)

    # gift() builds one, tax() takes one and calls a method on it, orders imports it
    assert set(alone) == {"shop.orders", "shop.orders.gift", "shop.pricing.tax"}
    assert alone["shop.pricing.tax"] == (1, "high", "references")
    assert with_members["shop.pricing.tax"][0] == 1
    assert set(with_members) == set(alone)


@pytest.mark.db
def test_callers_of_a_class_depend_on_its_constructor(shop):
    conn, repo_id, _, _ = shop

    result = found(conn, repo_id, "Money.__init__")

    assert result["shop.orders.gift"] == (1, "high", "calls")


@pytest.mark.db
def test_the_trail_stops_at_a_module_that_imports(shop):
    conn, repo_id, _, _ = shop

    result = found(conn, repo_id, "shop.pricing.total", depth=5)

    # shop.orders imports total. nothing is reported just for importing shop.orders
    assert result["shop.orders"] == (1, "high", "imports")
    assert set(result) == {"shop.orders", "shop.orders.Order.price", "shop.orders.checkout"}


@pytest.mark.db
def test_an_interface_stands_for_its_methods_too(db, tmp_path):
    root = write_repo(
        tmp_path / "ts",
        {
            "src/store.ts": """
                export interface Store { get(key: string): string }
                export class Memory implements Store {
                  constructor(private size: number) {}
                  get(key: string) { return key }
                }
            """,
            "src/app.ts": """
                import { Memory, type Store } from "./store"

                export function read(store: Store) { return store.get("a") }
                export function build() { return new Memory(10) }
            """,
        },
    )
    index_repo(db, root)
    repo_id = queries.get_repo(db, "ts").id

    def direct(name: str) -> set[str]:
        [symbol] = queries.lookup_symbol(db, repo_id, name)
        found = dependents(db, symbol.id, depth=1)
        return {d.symbol.qualified_name for d in found if d.symbol.kind != "module"}

    # read() only says Store, and a change to Memory.get reaches it all the same
    assert direct("Memory.get") == {"src.app.read"}
    # the class that implements it, and the method that implements its method
    assert direct("Store") == {"src.app.read", "src.store.Memory", "src.store.Memory.get"}
    # nobody writes `constructor`: whoever builds a Memory depends on it
    assert direct("Memory.constructor") == {"src.app.build"}


def test_recursion_and_cycles_end(db, tmp_path):
    root = write_repo(
        tmp_path / "loop",
        {"loop.py": "def a():\n    b()\n\ndef b():\n    a()\n    b()\n\ndef c():\n    a()\n"},
    )
    report = index_repo(db, root)
    repo_id = db.execute("select id from repos where name = %s", (report.repo,)).fetchone()[0]

    result = found(db, repo_id, "loop.a", depth=10)

    assert result == {"loop.b": (1, "high", "calls"), "loop.c": (1, "high", "calls")}


# -- the command -----------------------------------------------------------


@pytest.mark.db
def test_impact_command(shop, cli_db):
    result = runner.invoke(app, ["impact", "shop.pricing.tax", "--depth", "3"])

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "function shop.pricing.tax  shop/pricing.py:9-10",
        "direct:",
        "  high   calls   shop.pricing.total  shop/pricing.py:13",
        "2 steps away:",
        "  high   shop.orders  shop/orders.py:2  (imports shop.pricing.total)",
        "  high   shop.orders.Order.price  shop/orders.py:6  (calls shop.pricing.total)",
        "3 steps away:",
        "  medium shop.orders.checkout  shop/orders.py:12  (calls shop.orders.Order.price)",
        "4 symbols in 2 files",
    ]


@pytest.mark.db
def test_property_with_a_setter_is_one_thing_to_ask_about(cli_db, tmp_path):
    root = write_repo(
        tmp_path / "props",
        {
            "props.py": """
                class Box:
                    @property
                    def size(self):
                        return self._size

                    @size.setter
                    def size(self, value):
                        self._size = value

                    def double(self):
                        return self.size * 2
            """
        },
    )
    runner.invoke(app, ["index", str(root)])

    result = runner.invoke(app, ["impact", "Box.size"])

    assert result.exit_code == 0, result.output
    assert "matches more than one" not in result.output
    assert "props.Box.double" in result.output
    # the setter is the same name, not something that depends on the getter
    assert "props.Box.size  props.py:10" not in result.output.split("direct:")[1]


@pytest.mark.db
def test_impact_command_with_nothing_depending(shop, cli_db):
    result = runner.invoke(app, ["impact", "shop.orders.checkout"])

    assert result.exit_code == 0
    assert "nothing in this repo depends on it" in result.output


@pytest.mark.db
def test_impact_command_rejects_an_unknown_confidence(shop, cli_db):
    result = runner.invoke(app, ["impact", "shop.pricing.tax", "-c", "certain"])

    assert result.exit_code == 1
    assert "confidence must be one of" in result.output


# -- measuring against jedi ------------------------------------------------


def write_impact_benchmark(directory, commit: str, rows: list[dict] | None = None):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "benchmark.toml").write_text(
        f'name = "shop"\nrepo = "https://example.com/shop"\ncommit = "{commit}"\n\n'
        '[impact]\nfile = "impact.jsonl"\ntool = "jedi"\n'
    )
    (directory / "impact.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows or []))
    return directory


@pytest.mark.db
def test_gold_built_with_jedi_matches_what_the_code_says(shop):
    conn, repo_id, _, _ = shop

    rows, skipped = impact_eval.build_gold(conn, repo_id)
    gold = {g["symbol"]: g for g in rows}

    assert skipped == []

    # dunder methods are not asked about
    assert "shop.pricing.Money.__init__" not in gold
    assert gold["shop.pricing.tax"]["dependents"] == ["shop.pricing.total"]
    assert gold["shop.pricing.total"]["dependents"] == ["shop.orders", "shop.orders.Order.price"]
    assert gold["shop.pricing.Money"]["dependents"] == [
        "shop.orders",
        "shop.orders.gift",
        "shop.pricing.tax",
    ]
    assert gold["shop.pricing.tax"]["kind"] == "function"
    assert (gold["shop.pricing.tax"]["path"], gold["shop.pricing.tax"]["line"]) == (
        "shop/pricing.py",
        9,
    )


@pytest.mark.db
def test_sampling_is_repeatable(shop):
    conn, repo_id, _, _ = shop

    first, _ = impact_eval.build_gold(conn, repo_id, sample=3, seed=5)
    second, _ = impact_eval.build_gold(conn, repo_id, sample=3, seed=5)

    assert len(first) == 3
    assert [g["symbol"] for g in first] == [g["symbol"] for g in second]


@pytest.mark.db
def test_tally_counts_agreement_per_confidence(shop):
    conn, repo_id, _, _ = shop
    targets = [
        impact_eval.Target(
            "shop.payments.Payment.mark_refunded",
            "shop/payments.py",
            3,
            "method",
            # jedi can't see this one: `payment` has no type
            [],
        ),
        impact_eval.Target(
            "shop.pricing.tax", "shop/pricing.py", 9, "function", ["shop.pricing.total", "ghost"]
        ),
    ]

    everything = impact_eval.tally(conn, repo_id, targets, "low")
    sure = impact_eval.tally(conn, repo_id, targets, "medium")

    assert [(t.predicted, t.expected, t.both) for t in everything] == [(1, 0, 0), (1, 2, 1)]
    assert [(t.predicted, t.expected, t.both) for t in sure] == [(0, 0, 0), (1, 2, 1)]


def test_precision_and_recall_are_pooled_over_symbols():
    tallies = [Tally("function", 4, 5, 4), Tally("method", 6, 5, 2), Tally("class", 0, 0, 0)]

    precision, recall = impact_eval.precision_recall(tallies)

    assert precision.mean == pytest.approx(6 / 10)
    assert recall.mean == pytest.approx(6 / 10)
    assert precision.low <= precision.mean <= precision.high
    assert impact_eval.precision_recall([])[0].mean == 0.0


@pytest.mark.db
def test_impact_gold_and_score_commands(shop, cli_db, tmp_path):
    _, _, _, commit = shop
    directory = write_impact_benchmark(tmp_path / "bench", commit)

    built = runner.invoke(app, ["eval", "impact-gold", str(directory)])
    assert built.exit_code == 0, built.output
    assert "wrote 11 symbols" in built.output
    _, targets = impact_eval.load_impact(directory)
    assert len(targets) == 11

    scored = runner.invoke(app, ["eval", "impact", str(directory)])
    assert scored.exit_code == 0, scored.output
    lines = scored.output.splitlines()
    assert lines[0] == "shop: 11 symbols, mean [95% interval]"
    # on this small typed example the two agree completely once guesses are left out
    assert lines[3].startswith("high + medium    1.00 [1.00, 1.00]   1.00 [1.00, 1.00]")
    assert any(line.startswith("functions      4  precision 1.00  recall 1.00") for line in lines)


@pytest.mark.db
def test_scores_split_by_decorator(cli_db, tmp_path):
    root = write_repo(
        tmp_path / "shop",
        {
            "shop.py": """
                import functools

                class Cart:
                    @property
                    def size(self):
                        return 1

                    @size.setter
                    def size(self, value):
                        pass

                    @functools.cached_property
                    def total(self):
                        return 2

                    @staticmethod
                    def empty():
                        pass

                    def clear(self):
                        pass

                @functools.lru_cache(maxsize=1)
                def rate():
                    return 3

                def use():
                    rate()
                    Cart.empty()

                keep = functools.wraps(use)

                @keep
                def kept():
                    pass
            """
        },
    )
    commit = commit_all(root, "first")
    index_repo(cli_db, root)

    def target(symbol: str, line: int, kind: str, *dependents: str) -> dict:
        return {
            "symbol": f"shop.{symbol}",
            "path": "shop.py",
            "line": line,
            "kind": kind,
            "dependents": list(dependents),
        }

    directory = write_impact_benchmark(
        tmp_path / "bench",
        commit,
        [
            target("Cart", 3, "class"),
            target("Cart.size", 5, "method"),
            target("Cart.size", 9, "method"),
            target("Cart.total", 13, "method"),
            target("Cart.empty", 17, "method", "shop.use"),
            target("Cart.clear", 20, "method"),
            target("rate", 24, "function", "shop.use", "gone"),
            target("use", 27, "function"),
            # the decorator is a variable, which is not stored as a reference
            target("kept", 34, "function"),
        ],
    )

    result = runner.invoke(app, ["eval", "impact", str(directory), "--by-decorator"])

    assert result.exit_code == 0, result.output
    lines = [" ".join(line.split()) for line in result.output.splitlines()]
    assert lines == [
        "shop: functions and methods by decorator, high + medium edges",
        "plain functions 1 precision 0.00 (0 of 1) recall - (0 of 0)",
        "plain methods 1 precision - (0 of 0) recall - (0 of 0)",
        "properties 3 precision - (0 of 0) recall - (0 of 0)",
        "other decorated 3 precision 1.00 (2 of 2) recall 0.67 (2 of 3)",
    ]


needs_typescript_tool = pytest.mark.skipif(
    not (impact_eval.TS_TOOL / "node_modules").is_dir(),
    reason="run `npm ci` in benchmarks/tools/ts-references to try this",
)


@needs_typescript_tool
def test_gold_built_with_the_typescript_compiler(db, tmp_path):
    root = write_repo(
        tmp_path / "ts",
        {
            "src/store.ts": """
                export interface Store {
                  get(key: string): string
                }
                export class Memory implements Store {
                  get(key: string) {
                    return key
                  }
                }
                export function open(): Store {
                  return new Memory()
                }
            """,
            "src/app.ts": """
                import { open, type Store } from "./store"

                export function read(store: Store) {
                  return store.get("a")
                }
                export const main = () => read(open())
            """,
            "src/app.test.ts": """
                import { main } from "./app"
                test("runs", () => { main() })
            """,
        },
    )
    index_repo(db, root)
    repo_id = queries.get_repo(db, "ts").id

    gold, skipped = impact_eval.build_gold(db, repo_id)
    found = {g["symbol"]: g["dependents"] for g in gold}

    assert skipped == []
    # nothing in the test file is asked about, and it still shows up as a dependent
    assert found == {
        "src.store.Store": ["src.app", "src.app.read", "src.store.Memory", "src.store.open"],
        # to the compiler a declaration and what implements it are one symbol, so
        # each is listed under the other, along with the call through the interface
        "src.store.Store.get": ["src.app.read", "src.store.Memory.get"],
        "src.store.Memory.get": ["src.app.read", "src.store.Store.get"],
        "src.store.Memory": ["src.store.open"],
        "src.store.open": ["src.app", "src.app.main"],
        "src.app.read": ["src.app.main"],
        "src.app.main": ["src.app_test"],
    }

    targets = [impact_eval.Target(**g) for g in gold]
    scores = {
        target.symbol: (t.predicted, t.expected, t.both)
        for target, t in zip(
            targets, impact_eval.tally(db, repo_id, targets, "medium"), strict=True
        )
    }
    # Atlas has every one of those except the interface "depending" on its own
    # implementation, which it does not claim
    assert scores.pop("src.store.Memory.get") == (1, 2, 1)
    assert all(predicted == expected == both for predicted, expected, both in scores.values())
