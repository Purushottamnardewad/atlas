from support import parse


def symbols(parsed):
    return {s.qualified_name: s for s in parsed.symbols}


def calls(parsed, kind="call"):
    """(owner, expr, receiver type) for every recorded reference of a kind."""
    names = [s.qualified_name for s in parsed.symbols]
    return [(names[r.scope], r.expr, r.receiver_type) for r in parsed.refs if r.kind == kind]


# -- symbols ---------------------------------------------------------------


def test_module_is_the_first_symbol():
    parsed = parse('"""Top of file."""\nx = 1\n', module="pkg.mod")

    module = parsed.symbols[0]
    assert (module.kind, module.name, module.qualified_name) == ("module", "mod", "pkg.mod")
    assert (module.start_line, module.end_line) == (1, 2)
    assert module.docstring == "Top of file."
    assert module.parent is None


def test_functions_classes_and_methods():
    parsed = parse(
        """
        def top():
            def inner():
                pass

        class Thing:
            def method(self):
                pass

            class Nested:
                def deep(self):
                    pass
        """
    )

    found = {s.qualified_name: s.kind for s in parsed.symbols}
    assert found == {
        "pkg.mod": "module",
        "pkg.mod.top": "function",
        "pkg.mod.top.inner": "function",
        "pkg.mod.Thing": "class",
        "pkg.mod.Thing.method": "method",
        "pkg.mod.Thing.Nested": "class",
        "pkg.mod.Thing.Nested.deep": "method",
    }
    by_name = symbols(parsed)
    parent = parsed.symbols[by_name["pkg.mod.Thing.Nested.deep"].parent]
    assert parent.qualified_name == "pkg.mod.Thing.Nested"


def test_line_range_starts_at_the_first_decorator():
    parsed = parse(
        """
        import functools

        @functools.cache
        @other
        def cached(x):
            return x
        """
    )

    cached = symbols(parsed)["pkg.mod.cached"]
    assert (cached.start_line, cached.end_line) == (4, 7)


def test_signature_is_one_line_without_the_colon():
    parsed = parse(
        """
        async def fetch(
            url: str,
            *,
            timeout: float = 5.0,
        ) -> bytes:  # network call
            ...

        class Client(Base, metaclass=Meta):
            pass
        """
    )

    found = symbols(parsed)
    assert found["pkg.mod.fetch"].signature == (
        "async def fetch( url: str, *, timeout: float = 5.0, ) -> bytes"
    )
    assert found["pkg.mod.Client"].signature == "class Client(Base, metaclass=Meta)"


def test_docstrings_are_dedented():
    parsed = parse(
        '''
        def documented():
            """First line.

            More detail,
              with indentation kept.
            """

        def raw():
            r"""Has a \\d in it."""

        def formatted():
            f"""not a {docstring}"""

        def bare():
            return 1
        '''
    )

    found = symbols(parsed)
    assert found["pkg.mod.documented"].docstring == (
        "First line.\n\nMore detail,\n  with indentation kept."
    )
    assert found["pkg.mod.raw"].docstring == r"Has a \d in it."
    assert found["pkg.mod.formatted"].docstring is None
    assert found["pkg.mod.bare"].docstring is None


def test_defs_inside_conditionals_are_found():
    parsed = parse(
        """
        try:
            import fast
        except ImportError:
            def fallback():
                pass

        if True:
            class Late:
                pass
        """
    )

    assert {"pkg.mod.fallback", "pkg.mod.Late"} <= set(symbols(parsed))


def test_broken_file_still_gives_what_it_can():
    parsed = parse(
        """
        def fine():
            return 1

        def broken(:
            pass

        def also_fine():
            return 2
        """
    )

    assert parsed.has_errors
    assert {"pkg.mod.fine", "pkg.mod.also_fine"} <= set(symbols(parsed))


def test_line_count_with_and_without_trailing_newline():
    assert parse("a = 1\nb = 2\n").line_count == 2
    assert parse("a = 1\nb = 2").line_count == 2
    assert parse("").line_count == 0


# -- imports ---------------------------------------------------------------


def imports(parsed):
    return [(i.module, i.name, i.alias, i.is_star) for i in parsed.imports]


def test_plain_and_from_imports():
    parsed = parse(
        """
        import os
        import os.path as osp, sys
        from collections import OrderedDict, defaultdict as dd
        from typing import *
        from __future__ import annotations
        """
    )

    assert imports(parsed) == [
        ("os", None, None, False),
        ("os.path", None, "osp", False),
        ("sys", None, None, False),
        ("collections", "OrderedDict", None, False),
        ("collections", "defaultdict", "dd", False),
        ("typing", None, None, True),
    ]


def test_what_an_import_binds():
    parsed = parse(
        """
        import a.b.c
        import a.b.c as abc
        from a.b import c
        from a.b import c as renamed
        """
    )

    assert [(i.bound_name, i.target) for i in parsed.imports] == [
        ("a", "a"),
        ("abc", "a.b.c"),
        ("c", "a.b.c"),
        ("renamed", "a.b.c"),
    ]


def test_relative_imports_from_a_module():
    parsed = parse(
        """
        from . import sibling
        from .sibling import thing
        from .. import uncle
        from ..other.deep import leaf
        """,
        module="pkg.sub.mod",
    )

    assert [(i.module, i.name) for i in parsed.imports] == [
        ("pkg.sub", "sibling"),
        ("pkg.sub.sibling", "thing"),
        ("pkg", "uncle"),
        ("pkg.other.deep", "leaf"),
    ]


def test_relative_imports_from_a_package_init():
    # in pkg/sub/__init__.py a single dot means pkg.sub itself
    parsed = parse(
        """
        from . import child
        from .child import thing
        from .. import sibling
        """,
        module="pkg.sub",
        is_package=True,
    )

    assert [(i.module, i.name) for i in parsed.imports] == [
        ("pkg.sub", "child"),
        ("pkg.sub.child", "thing"),
        ("pkg", "sibling"),
    ]


def test_relative_import_past_the_top_is_dropped():
    parsed = parse("from ... import nope\n", module="pkg.mod")

    assert parsed.imports == []


def test_import_inside_a_function_belongs_to_it():
    parsed = parse(
        """
        def lazy():
            import json
            return json.dumps({})
        """
    )

    assert parsed.symbols[parsed.imports[0].scope].qualified_name == "pkg.mod.lazy"


# -- calls -----------------------------------------------------------------


def test_call_shapes():
    parsed = parse(
        """
        import helpers

        def run():
            setup()
            helpers.util.go()
            make()()
            make().then()
            items[0].start()
            ", ".join(names)
            [1, 2].count(1)
            handlers["x"]()
        """
    )

    assert calls(parsed) == [
        ("pkg.mod.run", "setup", None),
        ("pkg.mod.run", "helpers.util.go", None),
        ("pkg.mod.run", "make", None),
        # a call in the middle of a chain is kept, written with ()
        ("pkg.mod.run", "make().then", None),
        ("pkg.mod.run", "make", None),
        ("pkg.mod.run", "?.start", None),
    ]


def test_self_cls_and_super_are_kept_as_written():
    parsed = parse(
        """
        class Thing(Base):
            def run(self):
                self.prepare()
                self.engine.start()
                super().run()
                super(Thing, self).run()

            @classmethod
            def make(cls):
                return cls.build()
        """
    )

    assert calls(parsed) == [
        ("pkg.mod.Thing.run", "self.prepare", None),
        ("pkg.mod.Thing.run", "self.engine.start", None),
        ("pkg.mod.Thing.run", "super().run", None),
        ("pkg.mod.Thing.run", "super().run", None),
        ("pkg.mod.Thing.make", "cls.build", None),
    ]


def test_call_line_is_where_the_name_is_written():
    parsed = parse(
        """
        def run(builder):
            (builder
                .configure()
                .launch())
        """
    )

    assert [(r.expr, r.line) for r in parsed.refs] == [("?.launch", 5), ("?.configure", 4)]


def test_calls_at_module_and_class_level():
    parsed = parse(
        """
        configure()

        class Settings:
            value = load()
        """
    )

    assert calls(parsed) == [("pkg.mod", "configure", None), ("pkg.mod.Settings", "load", None)]


# -- variables -------------------------------------------------------------


def test_calling_a_local_variable_is_not_a_reference():
    parsed = parse(
        """
        def run(callback, items):
            callback()
            for handler in items:
                handler()
            fn = pick()
            fn()
        """
    )

    assert calls(parsed) == [("pkg.mod.run", "pick", None)]


def test_method_on_an_untyped_local_keeps_only_the_name():
    parsed = parse(
        """
        def run(thing):
            thing.start()
            thing.engine.stop()
        """
    )

    assert calls(parsed) == [("pkg.mod.run", "?.start", None), ("pkg.mod.run", "?.stop", None)]


def test_annotated_parameters_carry_their_type():
    parsed = parse(
        """
        def run(a: Client, b: "Client", c: Client | None, d: Optional[models.Client],
                e: list[Client], *rest: Client, f: typing.Optional[Client] = None):
            a.go()
            b.go()
            c.go()
            d.go()
            e.go()
            rest.go()
            f.go()
        """
    )

    assert calls(parsed) == [
        ("pkg.mod.run", "a.go", "Client"),
        ("pkg.mod.run", "b.go", "Client"),
        ("pkg.mod.run", "c.go", "Client"),
        ("pkg.mod.run", "d.go", "models.Client"),
        ("pkg.mod.run", "e.go", "list"),
        ("pkg.mod.run", "?.go", None),
        ("pkg.mod.run", "f.go", "Client"),
    ]


def test_assignment_from_a_constructor_gives_a_type():
    parsed = parse(
        """
        def run():
            client = http.Client(timeout=1)
            client.get()
            typed: Session = make()
            typed.close()
        """
    )

    assert calls(parsed) == [
        ("pkg.mod.run", "http.Client", None),
        ("pkg.mod.run", "client.get", "http.Client"),
        ("pkg.mod.run", "make", None),
        ("pkg.mod.run", "typed.close", "Session"),
    ]


def test_variable_assigned_two_different_things_has_no_type():
    parsed = parse(
        """
        def run(flag):
            thing = A()
            if flag:
                thing = B()
            thing.go()
        """
    )

    assert ("pkg.mod.run", "?.go", None) in calls(parsed)


def test_variable_used_before_its_assignment_is_still_a_variable():
    parsed = parse(
        """
        def run():
            while True:
                if ready:
                    conn.send()
                conn = Connection()
        """
    )

    assert ("pkg.mod.run", "conn.send", "Connection") in calls(parsed)


def test_with_and_except_targets():
    parsed = parse(
        """
        def run():
            with Client() as client, open(path) as (a, b):
                client.get()
                a.read()
            try:
                pass
            except errors.Timeout as exc:
                exc.retry()
        """
    )

    assert calls(parsed) == [
        ("pkg.mod.run", "Client", None),
        ("pkg.mod.run", "open", None),
        ("pkg.mod.run", "client.get", "Client"),
        ("pkg.mod.run", "?.read", None),
        ("pkg.mod.run", "exc.retry", "errors.Timeout"),
    ]


def test_inner_function_sees_outer_variables():
    parsed = parse(
        """
        def outer(conn):
            def inner():
                conn.close()
        """
    )

    assert calls(parsed) == [("pkg.mod.outer.inner", "?.close", None)]


def test_module_level_variables_count_too():
    parsed = parse(
        """
        import logging

        logger = logging.getLogger(__name__)

        def run():
            logger.info("hi")
        """
    )

    assert ("pkg.mod.run", "logger.info", "logging.getLogger") in calls(parsed)


def test_class_attributes_are_not_visible_inside_methods():
    parsed = parse(
        """
        class Thing:
            helper = make()

            def run(self):
                helper.go()
        """
    )

    # `helper` in run() is a global lookup, the class attribute doesn't shadow it
    assert ("pkg.mod.Thing.run", "helper.go", None) in calls(parsed)


def test_defs_and_imports_win_over_assignments_of_the_same_name():
    parsed = parse(
        """
        import tool

        def helper():
            pass

        helper = wrap(helper)
        tool = tool

        def run():
            helper()
            tool.go()
        """
    )

    assert {("pkg.mod.run", "helper", None), ("pkg.mod.run", "tool.go", None)} <= set(calls(parsed))


def test_global_names_are_not_locals():
    parsed = parse(
        """
        def run():
            global handler
            handler = pick()
            handler()
        """
    )

    assert ("pkg.mod.run", "handler", None) in calls(parsed)


def test_lambda_and_comprehension_variables():
    parsed = parse(
        """
        def run(rows):
            return [row.save() for row in rows] + list(map(lambda r: r.load(), rows))
        """
    )

    assert set(calls(parsed)) == {
        ("pkg.mod.run", "?.save", None),
        ("pkg.mod.run", "?.load", None),
        ("pkg.mod.run", "list", None),
        ("pkg.mod.run", "map", None),
    }


# -- decorators and bases --------------------------------------------------


def test_decorators_belong_to_what_they_decorate():
    parsed = parse(
        """
        @register
        @app.route("/x", handler=make_handler())
        def view():
            pass
        """
    )

    assert calls(parsed, "decorator") == [
        ("pkg.mod.view", "register", None),
        ("pkg.mod.view", "app.route", None),
    ]
    assert calls(parsed) == [("pkg.mod.view", "make_handler", None)]


def test_default_arguments_are_attributed_to_the_function():
    parsed = parse(
        """
        def run(when=now()):
            pass
        """
    )

    assert calls(parsed) == [("pkg.mod.run", "now", None)]


def test_base_classes():
    parsed = parse(
        """
        class Thing(Base, mixins.Loud, Generic[T], metaclass=Meta):
            pass
        """
    )

    assert calls(parsed, "inherit") == [
        ("pkg.mod.Thing", "Base", None),
        ("pkg.mod.Thing", "mixins.Loud", None),
        ("pkg.mod.Thing", "Generic", None),
    ]


# -- uses: names that are read without being called ------------------------


def uses(parsed):
    return calls(parsed, "use")


def test_annotations_and_callbacks_are_uses():
    parsed = parse(
        """
        from models import Client, Response

        def fetch(client: Client, retries: int = DEFAULT) -> Response:
            return run(on_done, client)
        """
    )

    assert uses(parsed) == [
        # the signature is read where the function is defined
        ("pkg.mod.fetch", "Client", None),
        ("pkg.mod.fetch", "DEFAULT", None),
        ("pkg.mod.fetch", "Response", None),
        # passed along, not called
        ("pkg.mod.fetch", "on_done", None),
    ]


def test_builtins_are_not_recorded_unless_the_file_redefines_them():
    parsed = parse(
        """
        def one(x: int) -> str:
            return isinstance(x, ValueError)

        def filter(items):
            pass

        def two():
            return apply(filter)
        """
    )

    assert uses(parsed) == [("pkg.mod.two", "filter", None)]


def test_attribute_reads_depend_on_what_the_receiver_is():
    parsed = parse(
        """
        import settings

        class View:
            def render(self, response: Response, other):
                self.template
                response.url
                other.url
                settings.DEBUG
                self
        """
    )

    assert uses(parsed) == [
        ("pkg.mod.View.render", "Response", None),
        ("pkg.mod.View.render", "self.template", None),
        ("pkg.mod.View.render", "response.url", "Response"),
        # `other` has no type, so nothing can be said about other.url
        ("pkg.mod.View.render", "settings.DEBUG", None),
    ]


def test_plain_names_being_written_are_not_uses():
    parsed = parse(
        """
        def run(items):
            total = 0
            self.count = total
            holder.value.inner = total
            for item in items:
                pass
            with open(path) as handle:
                pass
            call(keyword=total)
        """
    )

    # total, item and handle are just variables. attributes are different: a
    # store to obj.attr may be running a property setter, so it is kept
    assert uses(parsed) == [
        ("pkg.mod.run", "self.count", None),
        ("pkg.mod.run", "holder.value.inner", None),
        ("pkg.mod.run", "holder.value", None),
        ("pkg.mod.run", "path", None),
    ]


def test_a_name_is_recorded_once_per_symbol():
    parsed = parse(
        """
        def run():
            a = Config
            b = Config
            return Config
        """
    )

    assert uses(parsed) == [("pkg.mod.run", "Config", None)]


def test_string_annotation_is_a_use():
    parsed = parse(
        """
        def run(client: "Client") -> "Optional[Client]":
            pass
        """
    )

    assert ("pkg.mod.run", "Client", None) in uses(parsed)


def test_uses_in_decorators_and_bases():
    parsed = parse(
        """
        @register(handler=on_event)
        class Thing(Base[Model], metaclass=Meta):
            pass
        """
    )

    assert uses(parsed) == [
        ("pkg.mod.Thing", "on_event", None),
        ("pkg.mod.Thing", "Model", None),
        ("pkg.mod.Thing", "Meta", None),
    ]


def test_chain_through_a_call_keeps_the_call_and_its_arguments():
    parsed = parse(
        """
        class Pool:
            def run(self):
                self.connect(build()).cursor.execute()
        """
    )

    assert calls(parsed) == [
        ("pkg.mod.Pool.run", "self.connect().cursor.execute", None),
        ("pkg.mod.Pool.run", "self.connect", None),
        ("pkg.mod.Pool.run", "build", None),
    ]


# -- facts about types -----------------------------------------------------


def facts(parsed, kind):
    names = [s.qualified_name for s in parsed.symbols]
    return [(names[r.scope], r.expr, r.receiver_type) for r in parsed.refs if r.kind == kind]


def test_attribute_types_from_assignments_in_methods():
    parsed = parse(
        """
        class Client:
            def __init__(self, transport: Transport, name, pool=None):
                self.session = Session()
                self.transport = transport
                self.limits: Limits = make_limits()
                self.name = name
                self.count = 0
                other.thing = Session()
        """
    )

    assert facts(parsed, "attr") == [
        ("pkg.mod.Client.__init__", "session", "Session"),
        ("pkg.mod.Client.__init__", "transport", "Transport"),
        ("pkg.mod.Client.__init__", "limits", "Limits"),
    ]


def test_attribute_types_from_the_class_body():
    parsed = parse(
        """
        class Settings:
            timeout: Timeout
            retries = RetryPolicy()
            debug = False
        """
    )

    assert facts(parsed, "attr") == [
        ("pkg.mod.Settings", "timeout", "Timeout"),
        ("pkg.mod.Settings", "retries", "RetryPolicy"),
    ]


def test_return_type_from_the_annotation():
    parsed = parse(
        """
        def one() -> Client: ...
        def two() -> Optional[Client]: ...
        def three() -> "Client": ...
        def four() -> None: ...
        def five(): ...
        """
    )

    assert facts(parsed, "returns") == [
        ("pkg.mod.one", "Client", None),
        ("pkg.mod.two", "Client", None),
        ("pkg.mod.three", "Client", None),
    ]


def test_return_type_inferred_when_every_return_builds_the_same_thing():
    parsed = parse(
        """
        class Query:
            def clone(self):
                return Query()

            def where(self, x):
                self.filters.append(x)
                return self

            def first(self):
                if self.rows:
                    return Row(self.rows[0])
                return None

            def either(self):
                if self.flag:
                    return Row()
                return Query()

            def passthrough(self, value):
                return value

            def declared(self) -> int:
                return Query()
        """
    )

    assert facts(parsed, "returns") == [
        ("pkg.mod.Query.clone", "Query", None),
        ("pkg.mod.Query.where", "self", None),
        # None and nothing-at-all don't count against it
        ("pkg.mod.Query.first", "Row", None),
        # the annotation wins over the body, even one we can't place
        ("pkg.mod.Query.declared", "int", None),
    ]


def test_names_that_are_either_imported_or_defined():
    parsed = parse(
        """
        from fast import replaced, also_replaced
        import sys

        try:
            from fast import fallback
        except ImportError:
            def fallback():
                pass

        if sys.platform == "win32":
            def by_platform():
                pass
        else:
            from fast import by_platform

        def speed_up():
            pass

        try:
            from fast import speed_up
        except ImportError:
            pass

        def replaced():
            pass

        class also_replaced:
            try:
                from fast import inner
            except ImportError:
                @staticmethod
                def inner():
                    pass

        if sys.argv:
            def never_imported():
                pass
        """
    )

    assert sorted(calls(parsed, "either")) == [
        ("pkg.mod", "by_platform", None),
        ("pkg.mod", "fallback", None),
        ("pkg.mod", "speed_up", None),
        ("pkg.mod.also_replaced", "inner", None),
    ]
