import pytest

from atlas.eval.mine import changed_lines, enclosing_symbols, mine_commits
from atlas.indexing import index_repo
from support import commit_all, write_repo


def test_changed_lines_from_a_zero_context_diff():
    diff = "\n".join(
        [
            "diff --git a/x.py b/x.py",
            "@@ -10,3 +10,4 @@ def f():",
            "@@ -20 +21 @@",
            "@@ -30,0 +32,2 @@ class C:",
        ]
    )

    # three lines replaced, one line replaced, and an insertion after line 30
    assert changed_lines(diff) == [(10, 12), (20, 20), (30, 31)]


SOURCE = b"""
LIMIT = 3

class Basket:
    size = 0

    def add(self, item):
        self.size += 1
        return self

def total(basket):
    return basket.size
"""


def test_smallest_enclosing_symbol_is_picked():
    assert enclosing_symbols(SOURCE, "shop", [(8, 8)]) == {"shop.Basket.add"}
    assert enclosing_symbols(SOURCE, "shop", [(5, 5)]) == {"shop.Basket"}
    assert enclosing_symbols(SOURCE, "shop", [(12, 12), (8, 9)]) == {
        "shop.total",
        "shop.Basket.add",
    }


def test_changes_outside_any_definition_have_no_symbol():
    assert enclosing_symbols(SOURCE, "shop", [(2, 2)]) == set()
    # new lines added after the class ends, before the next function starts
    assert enclosing_symbols(SOURCE, "shop", [(9, 10)]) == set()
    assert enclosing_symbols(SOURCE, "shop", [(10, 11)]) == set()


def test_insertion_inside_a_class_body_belongs_to_the_class():
    # between `size = 0` and `def add`, e.g. a new method
    assert enclosing_symbols(SOURCE, "shop", [(5, 6)]) == {"shop.Basket"}


PAY = """
def charge(amount):
    return {charge}

def refund(amount):
    return {refund}
"""


@pytest.mark.db
def test_mining_a_small_history(db, tmp_path):
    root = write_repo(
        tmp_path / "shop",
        {
            "shop/__init__.py": "",
            "shop/pay.py": PAY.format(charge="amount", refund="-amount"),
            "tests/test_pay.py": "def test_charge():\n    assert True\n",
        },
    )
    base = commit_all(root, "initial import")
    report = index_repo(db, root)
    repo_id = db.execute("select id from repos where name = %s", (report.repo,)).fetchone()[0]

    pay = root / "shop/pay.py"
    pay.write_text(PAY.format(charge="round(amount, 2)", refund="-amount"))
    fix = commit_all(root, "Fixed #12 -- Rounded charges to whole cents.")

    pay.write_text(PAY.format(charge="round(amount, 2)", refund="-abs(amount)"))
    commit_all(root, "Tidied up refunds.")

    (root / "tests/test_pay.py").write_text("def test_charge():\n    assert 1 == 1\n")
    commit_all(root, "Fixed #13 -- Made the charge test less silly.")

    (root / "shop/tax.py").write_text("def vat(amount):\n    return amount * 0.2\n")
    commit_all(root, "[1.0.x] Fixed #14, #15 -- Added VAT calculation.")

    questions, stats = mine_commits(db, repo_id, base, "HEAD")

    assert questions == [
        {
            "id": f"commit-{fix[:10]}",
            "question": "Rounded charges to whole cents.",
            "gold": ["shop.pay.charge"],
            "source": fix,
        }
    ]
    assert dict(stats) == {
        "commits": 4,
        "kept": 1,
        "not a fix": 1,
        # one only touched a test, the other only added a file that isn't indexed
        "no indexed function touched": 2,
    }
