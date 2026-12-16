from atlas.graph.resolver import Options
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


def test_fallback_for_a_failed_import_does_not_hide_what_was_imported():
    graph = build_graph(
        {
            "pkg/__init__.py": """
                try:
                    from ._main import main
                except ImportError:
                    def main():
                        pass
            """,
            "pkg/_main.py": """
                def main():
                    pass
            """,
            "through_package.py": """
                import pkg

                def run():
                    pkg.main()

                def mention():
                    return [pkg.main]
            """,
            "by_name.py": """
                from pkg import main

                def run():
                    main()
            """,
            "direct.py": """
                from pkg._main import main

                def run():
                    main()
            """,
        }
    )

    both = {("pkg.main", "high"), ("pkg._main.main", "high")}
    assert graph.calls("through_package.run") == both
    assert graph.calls("by_name.run") == both
    assert ("references", "through_package.mention", "pkg._main.main", "high") in graph.edges
    # whoever skips the package never gets the fallback
    assert graph.calls("direct.run") == {("pkg._main.main", "high")}


def test_definition_that_replaces_an_import_for_good_is_the_only_target():
    graph = build_graph(
        {
            "base.py": """
                class Form:
                    pass
            """,
            "app.py": """
                from base import Form

                class Page:
                    form = Form

                class Form:
                    pass
            """,
            "user.py": """
                from app import Form

                def run():
                    Form()
            """,
        }
    )

    assert graph.calls("user.run") == {("app.Form", "high")}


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


# -- references that aren't calls ------------------------------------------


MODELS = """
    class Url:
        def copy(self):
            pass

    class Response:
        def __init__(self, url: Url):
            self._url = url

        @property
        def url(self) -> Url:
            return self._url

        @url.setter
        def url(self, value):
            self._url = value

        def json(self):
            pass

    class Client:
        def __init__(self):
            self.last = Response(None)

        def get(self) -> Response:
            pass

        def with_retries(self):
            return self

        def build(cls):
            pass
"""


def references(graph, source: str) -> set[tuple[str, str]]:
    return {
        (dst, conf)
        for kind, src, dst, conf in graph.edges
        if kind == "references" and src == source
    }


def test_annotations_callbacks_and_mentions_are_references():
    graph = build_graph(
        {
            "models.py": MODELS,
            "main.py": """
                from models import Client, Response

                def typed(client: Client) -> Response:
                    pass

                def passes_it_on():
                    return schedule(typed)

                def mentions():
                    Client.build()
            """,
        }
    )

    assert references(graph, "main.typed") == {
        ("models.Client", "high"),
        ("models.Response", "high"),
    }
    assert references(graph, "main.passes_it_on") == {("main.typed", "high")}
    # the call goes to build, and the class it was reached through is mentioned
    assert graph.calls("main.mentions") == {("models.Client.build", "high")}
    assert references(graph, "main.mentions") == {("models.Client", "high")}


def test_reading_a_property_depends_on_the_getter_and_the_setter():
    graph = build_graph(
        {
            "models.py": MODELS,
            "main.py": """
                from models import Response

                def show(response: Response):
                    return response.url
            """,
        }
    )

    edges = [
        (dst, conf)
        for kind, src, dst, conf in graph.edges
        if kind == "references" and src == "main.show" and dst == "models.Response.url"
    ]
    # one name, two definitions: both are the same attribute to whoever reads it
    assert edges == [("models.Response.url", "medium")]
    assert graph.outcomes["references.medium"] >= 1


def test_assigning_to_a_property_depends_on_it_too():
    graph = build_graph(
        {
            "models.py": MODELS,
            "main.py": """
                from models import Response

                def move(response: Response, somewhere):
                    response.url = somewhere

                class Wrapper(Response):
                    def reset(self):
                        self.url = None
                        self.plain_attribute = None
            """,
        }
    )

    assert references(graph, "main.move") == {
        ("models.Response", "high"),
        ("models.Response.url", "medium"),
    }
    # url is a property on the base class. plain_attribute is just data, no edge
    assert references(graph, "main.Wrapper.reset") == {("models.Response.url", "medium")}


def test_references_can_be_switched_off():
    files = {
        "models.py": MODELS,
        "main.py": "from models import Client\n\ndef typed(client: Client):\n    pass\n",
    }

    with_them = build_graph(files)
    without = build_graph(files, Options(references=False))

    assert references(with_them, "main.typed") == {("models.Client", "high")}
    assert references(without, "main.typed") == set()


# -- inferred types --------------------------------------------------------


def test_method_call_on_an_attribute_whose_type_is_known():
    graph = build_graph(
        {
            "models.py": MODELS,
            "main.py": """
                from models import Client, Response

                class Service:
                    def __init__(self, client: Client):
                        self.client = client
                        self.cached = Response(None)

                    def run(self):
                        self.client.get()
                        self.cached.json()
            """,
        }
    )

    assert graph.calls("main.Service.run") == {
        ("models.Client.get", "medium"),
        ("models.Response.json", "medium"),
    }


def test_without_attribute_types_the_same_call_is_only_a_name_match():
    files = {
        "models.py": MODELS,
        "main.py": """
            from models import Client

            class Service:
                def __init__(self, client: Client):
                    self.client = client

                def run(self):
                    self.client.with_retries()
        """,
    }

    assert build_graph(files).calls("main.Service.run") == {
        ("models.Client.with_retries", "medium")
    }
    assert build_graph(files, Options(attribute_types=False)).calls("main.Service.run") == {
        ("models.Client.with_retries", "low")
    }


def test_attribute_assigned_two_different_types_is_not_trusted():
    graph = build_graph(
        {
            "models.py": MODELS,
            "main.py": """
                from models import Client, Response

                class Service:
                    def one(self):
                        self.thing = Client()

                    def two(self):
                        self.thing = Response(None)

                    def run(self):
                        self.thing.json()
            """,
        }
    )

    # falls back to the method name, which only Response has
    assert graph.calls("main.Service.run") == {("models.Response.json", "low")}


def test_attribute_holding_something_from_outside_the_repo():
    graph = build_graph(
        {
            "models.py": MODELS,
            "main.py": """
                import redis

                class Service:
                    def __init__(self):
                        self.conn = redis.Redis()

                    def run(self):
                        self.conn.json()
            """,
        }
    )

    # Response.json is the only `json` around, but conn is known to be redis
    assert graph.calls("main.Service.run") == set()


def test_return_types_carry_through_assignments_and_chains():
    graph = build_graph(
        {
            "models.py": MODELS,
            "main.py": """
                from models import Client

                def make() -> Client:
                    pass

                def assigned():
                    response = make().get()
                    response.json()

                def chained():
                    make().with_retries().with_retries().get().url.copy()
            """,
        }
    )

    assert ("models.Response.json", "medium") in graph.calls("main.assigned")
    assert graph.calls("main.chained") == {
        ("main.make", "high"),
        ("models.Client.with_retries", "medium"),
        ("models.Client.get", "medium"),
        ("models.Url.copy", "medium"),
    }
    # .url is read along the way
    assert ("models.Response.url", "medium") in references(graph, "main.chained")


def test_return_types_can_be_switched_off():
    files = {
        "models.py": MODELS,
        "main.py": """
            from models import Client

            def run():
                Client().get().json()
        """,
    }

    assert ("models.Response.json", "medium") in build_graph(files).calls("main.run")
    assert ("models.Response.json", "low") in build_graph(files, Options(return_types=False)).calls(
        "main.run"
    )


def test_functions_that_return_each_other_do_not_loop():
    graph = build_graph(
        {
            "main.py": """
                def ping():
                    return pong()

                def pong():
                    return ping()

                def run():
                    ping().anything()
            """
        }
    )

    assert graph.calls("main.run") == {("main.ping", "high")}


def test_known_class_without_the_method_is_not_matched_by_name():
    graph = build_graph(
        {
            "models.py": MODELS,
            "main.py": """
                from models import Url

                def run(url: Url):
                    url.json()
            """,
        }
    )

    # Url has no json. Response.json must not be offered instead
    assert graph.calls("main.run") == set()
