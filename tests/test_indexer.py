import pytest

from atlas.graph import queries
from atlas.indexing import index_repo, indexer
from support import write_repo

pytestmark = pytest.mark.db

SHOP = {
    "shop/__init__.py": "from .orders import place_order\n",
    "shop/orders.py": """
        from .payments import Gateway, charge

        def place_order(cart):
            total = cart.total()
            charge(total)
            gateway = Gateway()
            gateway.capture(total)
    """,
    "shop/payments.py": """
        class Gateway:
            def capture(self, amount):
                self.log(amount)

            def log(self, amount):
                pass

        def charge(amount):
            return Gateway().capture(amount)
    """,
    "run.py": """
        from shop import place_order

        def main():
            place_order(None)
    """,
}


def caller_names(conn, repo: str, symbol: str) -> set[tuple[str, str]]:
    repo_id = queries.get_repo(conn, repo).id
    [target] = queries.lookup_symbol(conn, repo_id, symbol)
    return {(n.symbol.qualified_name, n.confidence) for n in queries.callers(conn, target.id)}


def count(conn, table: str) -> int:
    return conn.execute(f"select count(*) from {table}").fetchone()[0]


def test_first_index(db, tmp_path):
    root = write_repo(tmp_path / "shop-repo", SHOP)

    report = index_repo(db, root)

    assert report.repo == "shop-repo"
    assert (report.files_seen, report.files_parsed, report.files_unchanged) == (4, 4, 0)
    # 4 modules, place_order, Gateway + 2 methods, charge, main
    assert report.symbols == 10
    assert caller_names(db, "shop-repo", "shop.payments.charge") == {
        ("shop.orders.place_order", "high")
    }
    assert caller_names(db, "shop-repo", "Gateway.capture") == {
        ("shop.orders.place_order", "medium"),
        # Gateway().capture(...): the receiver is whatever Gateway() builds
        ("shop.payments.charge", "medium"),
    }
    # through the re-export in shop/__init__.py
    assert caller_names(db, "shop-repo", "place_order") == {("run.main", "high")}


def test_symbol_rows_have_locations_and_signatures(db, tmp_path):
    root = write_repo(tmp_path / "shop-repo", SHOP)
    index_repo(db, root)

    repo_id = queries.get_repo(db, "shop-repo").id
    [capture] = queries.lookup_symbol(db, repo_id, "shop.payments.Gateway.capture")

    assert capture.kind == "method"
    assert capture.location == "shop/payments.py:3-4"
    assert capture.signature == "def capture(self, amount)"


def test_second_run_parses_nothing(db, tmp_path):
    root = write_repo(tmp_path / "shop-repo", SHOP)
    first = index_repo(db, root)
    symbol_ids = db.execute("select array_agg(id order by id) from symbols").fetchone()[0]

    second = index_repo(db, root)

    assert (second.files_parsed, second.files_unchanged) == (0, 4)
    assert second.edges == first.edges
    # untouched rows keep their ids, which later tables will hang off
    assert db.execute("select array_agg(id order by id) from symbols").fetchone()[0] == symbol_ids


def test_changed_file_is_reparsed_and_edges_follow(db, tmp_path):
    root = write_repo(tmp_path / "shop-repo", SHOP)
    index_repo(db, root)
    orders_id = db.execute("select id from files where path = 'shop/orders.py'").fetchone()[0]

    # rename charge -> bill in payments.py only. orders.py still calls charge()
    write_repo(
        root,
        {
            "shop/payments.py": """
                class Gateway:
                    def capture(self, amount):
                        pass

                def bill(amount):
                    return Gateway().capture(amount)
            """
        },
    )
    report = index_repo(db, root)

    assert (report.files_parsed, report.files_unchanged) == (1, 3)
    # orders.py was not re-parsed, but its call to charge() no longer resolves
    assert db.execute("select id from files where path = 'shop/orders.py'").fetchone()[0] == (
        orders_id
    )
    repo_id = queries.get_repo(db, "shop-repo").id
    assert queries.lookup_symbol(db, repo_id, "shop.payments.charge") == []
    assert caller_names(db, "shop-repo", "shop.payments.bill") == set()
    assert ("shop.orders.place_order", "medium") in caller_names(db, "shop-repo", "Gateway.capture")


def test_deleted_file_disappears(db, tmp_path):
    root = write_repo(tmp_path / "shop-repo", SHOP)
    index_repo(db, root)

    (root / "run.py").unlink()
    report = index_repo(db, root)

    assert report.files_removed == 1
    assert report.symbols == 8
    assert caller_names(db, "shop-repo", "place_order") == set()


def test_adding_an_init_file_renames_the_modules_under_it(db, tmp_path):
    root = write_repo(tmp_path / "loose", {"lib/tool.py": "def go():\n    pass\n"})
    index_repo(db, root)
    repo_id = queries.get_repo(db, "loose").id
    assert queries.lookup_symbol(db, repo_id, "tool.go")

    write_repo(root, {"lib/__init__.py": ""})
    report = index_repo(db, root)

    # tool.py itself didn't change, its module name did
    assert report.files_parsed == 2
    assert [s.qualified_name for s in queries.lookup_symbol(db, repo_id, "lib.tool.go")] == [
        "lib.tool.go"
    ]


def test_ignored_files_are_not_indexed(db, tmp_path):
    root = write_repo(
        tmp_path / "repo",
        {".gitignore": "venv/\n", "app.py": "", "venv/lib/site.py": "def x():\n    pass\n"},
    )

    report = index_repo(db, root)

    assert report.files_seen == 1


def test_two_repos_do_not_mix(db, tmp_path):
    one = write_repo(tmp_path / "one", {"util.py": "def work():\n    pass\n"})
    two = write_repo(tmp_path / "two", {"main.py": "import util\n\ndef run():\n    util.work()\n"})

    index_repo(db, one)
    report = index_repo(db, two)

    # `util` exists, but in the other repo
    assert sum(report.edges.values()) == 0
    assert count(db, "repos") == 2


def test_name_clash_is_reported(db, tmp_path):
    index_repo(db, write_repo(tmp_path / "a" / "app", {"x.py": ""}))

    with pytest.raises(indexer.RepoNameTaken):
        index_repo(db, write_repo(tmp_path / "b" / "app", {"x.py": ""}))

    index_repo(db, tmp_path / "b" / "app", name="app-two")
    assert {r.name for r in queries.list_repos(db)} == {"app", "app-two"}


def test_failed_run_keeps_the_previous_index(db, tmp_path, monkeypatch):
    root = write_repo(tmp_path / "shop-repo", SHOP)
    index_repo(db, root)
    before = (count(db, "symbols"), count(db, "edges"))

    def boom(*args, **kwargs):
        raise RuntimeError("resolver fell over")

    monkeypatch.setattr(indexer, "_rebuild_edges", boom)
    (root / "run.py").write_text("def changed():\n    pass\n")
    with pytest.raises(RuntimeError):
        index_repo(db, root)

    assert (count(db, "symbols"), count(db, "edges")) == before
    assert caller_names(db, "shop-repo", "place_order") == {("run.main", "high")}


def test_parallel_parsing_gives_the_same_result(db, tmp_path):
    root = write_repo(tmp_path / "shop-repo", SHOP)

    serial = index_repo(db, root, jobs=1)
    db.execute("truncate repos cascade")
    parallel = index_repo(db, root, jobs=2)

    assert (parallel.symbols, parallel.edges) == (serial.symbols, serial.edges)


def test_chunks_are_stored_with_their_terms(db, tmp_path):
    root = write_repo(tmp_path / "shop-repo", SHOP)

    report = index_repo(db, root)

    # one per symbol that has text of its own. 10 symbols, but shop/payments.py
    # has nothing at module level besides its class and function
    assert report.chunks == count(db, "chunks") == 9
    row = db.execute(
        """
        select c.text, c.line_numbers, c.start_line, c.end_line, c.is_test, c.token_count
        from chunks c join symbols s on s.id = c.symbol_id
        where s.qualified_name = 'shop.payments.Gateway.capture'
        """
    ).fetchone()
    assert row[0] == "    def capture(self, amount):\n        self.log(amount)"
    assert row[1:5] == ([3, 4], 3, 4, False)
    terms = dict(
        db.execute(
            """
            select t.term, t.tf from chunk_terms t
            join chunks c on c.id = t.chunk_id join symbols s on s.id = c.symbol_id
            where s.qualified_name = 'shop.payments.Gateway.capture'
            """
        ).fetchall()
    )
    assert terms["captur"] >= 3
    assert sum(terms.values()) == row[5]


def test_test_files_are_marked(db, tmp_path):
    root = write_repo(
        tmp_path / "repo",
        {"app.py": "def run():\n    pass\n", "tests/test_app.py": "def test_run():\n    pass\n"},
    )
    index_repo(db, root)

    flags = dict(
        db.execute(
            "select f.path, bool_and(c.is_test) from chunks c join files f on f.id = c.file_id"
            " group by f.path"
        ).fetchall()
    )

    assert flags == {"app.py": False, "tests/test_app.py": True}


def test_changed_file_gets_new_chunks_and_old_ones_go(db, tmp_path):
    root = write_repo(tmp_path / "shop-repo", SHOP)
    index_repo(db, root)
    before = count(db, "chunks")

    (root / "run.py").write_text("def main():\n    return 1\n\ndef extra():\n    return 2\n")
    index_repo(db, root)

    assert count(db, "chunks") == before
    texts = [
        row[0]
        for row in db.execute(
            "select c.text from chunks c join files f on f.id = c.file_id where f.path = 'run.py'"
        )
    ]
    assert sorted(texts) == ["def extra():\n    return 2", "def main():\n    return 1"]
    # no postings left behind for chunks that are gone
    assert (
        db.execute(
            "select count(*) from chunk_terms t where not exists"
            " (select 1 from chunks c where c.id = t.chunk_id)"
        ).fetchone()[0]
        == 0
    )


def test_index_written_by_an_older_version_is_rebuilt(db, tmp_path):
    root = write_repo(tmp_path / "shop-repo", SHOP)
    index_repo(db, root)
    # what a repo indexed before chunks existed looks like
    db.execute("update repos set index_version = 1")
    db.execute("delete from chunks")

    report = index_repo(db, root)

    assert (report.files_parsed, report.files_unchanged) == (4, 0)
    assert report.chunks == 9
    assert index_repo(db, root).files_parsed == 0


WEB = {
    "web/tsconfig.json": '{ "compilerOptions": { "paths": { "@/*": ["./src/*"] } } }',
    "web/src/lib/api.ts": """
        export interface Repo { name: string }

        /** Every indexed repository. */
        export async function listRepos(): Promise<Repo[]> {
          return (await fetch("/repos")).json()
        }
    """,
    "web/src/App.tsx": """
        import { listRepos, type Repo } from "@/lib/api"
        import { useEffect } from "react"

        export function App() {
          useEffect(() => { void listRepos() }, [])
          return <main />
        }
    """,
    "web/src/App.test.tsx": """
        import { App } from "./App"

        test("renders", () => { render(<App />) })
    """,
    "server.py": "def serve():\n    pass\n",
}


def test_typescript_is_indexed_next_to_python(db, tmp_path):
    root = write_repo(tmp_path / "site", WEB)

    report = index_repo(db, root)

    # the tsconfig is read, not indexed
    assert report.files_seen == 4
    assert report.files_with_errors == 0
    repo_id = queries.get_repo(db, "site").id
    [found] = queries.lookup_symbol(db, repo_id, "listRepos")
    assert (found.kind, found.path) == ("function", "web/src/lib/api.ts")
    # the doc comment above it is part of the symbol
    assert (found.start_line, found.end_line) == (4, 7)
    assert found.signature == "export async function listRepos(): Promise<Repo[]>"
    kinds = dict(
        db.execute(
            "select qualified_name, kind from symbols where repo_id = %s and kind <> 'module'",
            (repo_id,),
        )
    )
    assert kinds == {
        "web.src.lib.api.Repo": "interface",
        "web.src.lib.api.listRepos": "function",
        "web.src.App.App": "function",
        "server.serve": "function",
    }

    # "@/lib/api" is only a file because the tsconfig says so
    assert caller_names(db, "site", "listRepos") == {("web.src.App.App", "high")}
    assert caller_names(db, "site", "App.App") == {("web.src.App_test", "high")}
    tests = db.execute(
        "select distinct f.path from chunks c join files f on f.id = c.file_id where c.is_test"
    ).fetchall()
    assert tests == [("web/src/App.test.tsx",)]


def test_a_changed_tsconfig_changes_what_imports_mean(db, tmp_path):
    root = write_repo(tmp_path / "site", WEB)
    index_repo(db, root)
    assert caller_names(db, "site", "listRepos") == {("web.src.App.App", "high")}

    # the alias now points somewhere that has no such file. App.tsx itself is
    # untouched, and its import still has to stop resolving
    (root / "web/tsconfig.json").write_text(
        '{ "compilerOptions": { "paths": { "@/*": ["./elsewhere/*"] } } }'
    )
    (root / "web/src/extra.ts").write_text("export const x = () => 1\n")
    index_repo(db, root)

    assert caller_names(db, "site", "listRepos") == set()
