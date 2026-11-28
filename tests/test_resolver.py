from support import build_graph

# -- names and imports -----------------------------------------------------


def test_call_to_a_function_in_the_same_module():
    graph = build_graph(
        {
            "app.py": """
                def helper():
                    pass

                def run():
                    helper()
            """
        }
    )

    assert graph.calls("app.run") == {("app.helper", "high")}


def test_call_through_every_kind_of_import():
    graph = build_graph(
        {
            "pkg/__init__.py": "",
            "pkg/util.py": """
                def work():
                    pass
            """,
            "pkg/a.py": """
                from pkg.util import work

                def run():
                    work()
            """,
            "pkg/b.py": """
                from .util import work as do_work

                def run():
                    do_work()
            """,
            "pkg/c.py": """
                import pkg.util

                def run():
                    pkg.util.work()
            """,
            "pkg/d.py": """
                import pkg.util as u

                def run():
                    u.work()
            """,
            "pkg/e.py": """
                from pkg import util

                def run():
                    util.work()
            """,
            "pkg/f.py": """
                from . import util

                def run():
                    util.work()
            """,
        }
    )

    for module in "abcdef":
        assert graph.calls(f"pkg.{module}.run") == {("pkg.util.work", "high")}, module


def test_reexport_through_package_init_lands_on_the_definition():
    graph = build_graph(
        {
            "pkg/__init__.py": "from ._client import Client\n",
            "pkg/_client.py": """
                class Client:
                    def get(self):
                        pass
            """,
            "main.py": """
                import pkg
                from pkg import Client

                def one():
                    Client()

                def two():
                    pkg.Client.get()
            """,
        }
    )

    assert graph.calls("main.one") == {("pkg._client.Client", "high")}
    assert graph.calls("main.two") == {("pkg._client.Client.get", "high")}


def test_star_import():
    graph = build_graph(
        {
            "pkg/__init__.py": "from .impl import *\n",
            "pkg/impl.py": """
                def work():
                    pass
            """,
            "main.py": """
                from pkg import work
                from pkg.impl import *

                def one():
                    work()
            """,
            "other.py": """
                from pkg.impl import *

                def two():
                    work()
            """,
        }
    )

    assert graph.calls("main.one") == {("pkg.impl.work", "high")}
    assert graph.calls("other.two") == {("pkg.impl.work", "high")}


def test_import_inside_a_function_only_applies_there():
    graph = build_graph(
        {
            "util.py": """
                def work():
                    pass
            """,
            "main.py": """
                def one():
                    from util import work
                    work()

                def two():
                    work()
            """,
        }
    )

    assert graph.calls("main.one") == {("util.work", "high")}
    assert graph.calls("main.two") == set()


def test_external_calls_make_no_edges():
    graph = build_graph(
        {
            "main.py": """
                import os
                import requests
                from json import dumps

                def run():
                    os.path.join("a", "b")
                    requests.get("x")
                    dumps({})
                    len([])
            """
        }
    )

    assert graph.edges == set()
    assert graph.outcomes["calls.external"] == 4
    assert graph.outcomes["imports.external"] == 3


def test_stdlib_named_file_does_not_capture_stdlib_imports():
    graph = build_graph(
        {
            "scripts/json.py": """
                def dumps(x):
                    pass
            """,
            "scripts/tool.py": """
                import json

                def here():
                    json.dumps(1)
            """,
            "app/main.py": """
                import json

                def elsewhere():
                    json.dumps(1)
            """,
        }
    )

    # next to the file, `import json` really is that file. anywhere else it's the stdlib
    assert graph.calls("tool.here") == {("json.dumps", "high")}
    assert graph.calls("main.elsewhere") == set()


def test_two_modules_with_the_same_name_resolve_to_the_neighbour():
    graph = build_graph(
        {
            "one/helpers.py": "def work():\n    pass\n",
            "one/main.py": "import helpers\n\ndef run():\n    helpers.work()\n",
            "two/helpers.py": "def work():\n    pass\n",
            "three/main.py": "import helpers\n\ndef run():\n    helpers.work()\n",
        }
    )

    edges = {(src, dst) for kind, src, dst, _ in graph.edges if kind == "calls"}
    # both `main.run` have the same name here, but only the one in one/ may link
    assert edges == {("main.run", "helpers.work")}
    assert graph.outcomes["calls.high"] == 1


def test_circular_reexports_give_up_instead_of_hanging():
    graph = build_graph(
        {
            "a.py": "from b import ghost\n",
            "b.py": "from a import ghost\n",
            "main.py": """
                from a import ghost

                def run():
                    ghost()
            """,
        }
    )

    assert graph.calls("main.run") == set()


# -- classes ---------------------------------------------------------------


CLASSES = {
    "base.py": """
        class Base:
            def setup(self):
                pass

            def run(self):
                self.setup()
    """,
    "impl.py": """
        from base import Base

        class Impl(Base):
            def run(self):
                self.setup()
                self.finish()
                super().run()

            def finish(self):
                pass

            @classmethod
            def create(cls):
                return cls()
    """,
}


def test_self_method_on_own_class_and_inherited():
    graph = build_graph(CLASSES)

    assert graph.calls("base.Base.run") == {("base.Base.setup", "high")}
    assert graph.calls("impl.Impl.run") == {
        ("impl.Impl.finish", "high"),
        ("base.Base.setup", "medium"),
        ("base.Base.run", "high"),
    }
    assert graph.calls("impl.Impl.create") == {("impl.Impl", "medium")}


def test_inherits_edges():
    graph = build_graph(CLASSES)

    assert graph.targets("inherits", "impl.Impl") == {"base.Base"}


def test_class_body_names_are_skipped_when_resolving_inside_methods():
    graph = build_graph(
        {
            "app.py": """
                def helper():
                    pass

                class Thing:
                    def helper(self):
                        pass

                    def run(self):
                        helper()
            """
        }
    )

    assert graph.calls("app.Thing.run") == {("app.helper", "high")}


def test_constructor_and_typed_receivers():
    graph = build_graph(
        {
            "client.py": """
                class Client:
                    def get(self):
                        pass

                    def close(self):
                        pass
            """,
            "main.py": """
                from client import Client

                def built():
                    c = Client()
                    c.get()

                def annotated(c: Client):
                    c.get()

                def managed():
                    with Client() as c:
                        c.close()
            """,
        }
    )

    assert graph.calls("main.built") == {
        ("client.Client", "high"),
        ("client.Client.get", "medium"),
    }
    assert graph.calls("main.annotated") == {("client.Client.get", "medium")}
    assert ("client.Client.close", "medium") in graph.calls("main.managed")


def test_receiver_with_an_external_type_is_not_matched_by_name():
    graph = build_graph(
        {
            "store.py": """
                class Store:
                    def publish(self):
                        pass
            """,
            "main.py": """
                import redis

                def run(conn: redis.Redis):
                    conn.publish()
            """,
        }
    )

    # Store.publish is the only `publish` in the repo, but we know conn is a
    # redis client, so the name match must not fire
    assert graph.calls("main.run") == set()
    assert graph.outcomes["calls.external"] == 1


def test_missing_self_method_on_a_class_with_outside_bases_is_external():
    graph = build_graph(
        {
            "checks.py": """
                class Checker:
                    def assertEqual(self, a, b):
                        pass
            """,
            "test_things.py": """
                import unittest

                class ThingTests(unittest.TestCase):
                    def test_it(self):
                        self.assertEqual(1, 1)
            """,
        }
    )

    assert graph.calls("test_things.ThingTests.test_it") == set()
    assert graph.outcomes["calls.external"] == 1


# -- name-only matching ----------------------------------------------------


def test_unknown_receiver_falls_back_to_a_rare_method_name():
    graph = build_graph(
        {
            "models.py": """
                class Invoice:
                    def mark_paid(self):
                        pass
            """,
            "main.py": """
                def run(invoice):
                    invoice.mark_paid()
            """,
        }
    )

    assert graph.calls("main.run") == {("models.Invoice.mark_paid", "low")}


def test_common_method_names_are_not_matched():
    classes = "\n".join(f"class C{i}:\n    def process(self):\n        pass\n" for i in range(4))
    graph = build_graph(
        {
            "models.py": classes,
            "main.py": "def run(thing):\n    thing.process()\n",
        }
    )

    assert graph.calls("main.run") == set()
    assert graph.outcomes["calls.ambiguous"] == 1


def test_names_that_builtin_types_also_have_are_not_matched():
    graph = build_graph(
        {
            "models.py": """
                class Url:
                    def join(self, other):
                        pass

                class Headers:
                    def items(self):
                        pass
            """,
            "main.py": """
                def run(parts, mapping):
                    parts.join("x")
                    mapping.items()
            """,
        }
    )

    assert graph.calls("main.run") == set()


def test_name_matching_only_considers_methods():
    graph = build_graph(
        {
            "util.py": "def refresh():\n    pass\n",
            "main.py": "def run(thing):\n    thing.refresh()\n",
        }
    )

    assert graph.calls("main.run") == set()


# -- decorators and imports as edges ---------------------------------------


def test_decorator_is_a_call_from_the_decorated_function():
    graph = build_graph(
        {
            "deco.py": """
                def retry(times):
                    def wrap(fn):
                        return fn
                    return wrap

                def traced(fn):
                    return fn
            """,
            "main.py": """
                from deco import retry, traced

                @traced
                @retry(3)
                def run():
                    pass
            """,
        }
    )

    assert graph.calls("main.run") == {("deco.retry", "high"), ("deco.traced", "high")}


def test_decorator_defined_in_the_class_body():
    graph = build_graph(
        {
            "app.py": """
                class Thing:
                    def checked(fn):
                        return fn

                    @checked
                    def run(self):
                        pass
            """
        }
    )

    assert graph.calls("app.Thing.run") == {("app.Thing.checked", "high")}


def test_import_edges_point_at_the_most_specific_thing():
    graph = build_graph(
        {
            "pkg/__init__.py": "",
            "pkg/util.py": """
                LIMIT = 10

                def work():
                    pass
            """,
            "main.py": """
                import pkg.util
                from pkg.util import work, LIMIT
                import os
            """,
        }
    )

    # LIMIT isn't a symbol, so that import falls back to the module it lives in
    assert graph.targets("imports", "main") == {"pkg.util", "pkg.util.work"}
