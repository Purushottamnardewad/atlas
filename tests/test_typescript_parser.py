from support import parse_ts


def symbols(parsed) -> dict[str, str]:
    return {s.qualified_name: s.kind for s in parsed.symbols if s.kind != "module"}


def refs(parsed, kind: str, owner: str | None = None) -> set[tuple]:
    """(expression, receiver type) of one kind of reference, optionally in one symbol."""
    names = [s.qualified_name for s in parsed.symbols]
    return {
        (r.expr, r.receiver_type)
        for r in parsed.refs
        if r.kind == kind and (owner is None or names[r.scope] == owner)
    }


def imports(parsed) -> set[tuple]:
    return {(i.module, i.name, i.alias, i.is_star) for i in parsed.imports}


def test_every_kind_of_declaration_becomes_a_symbol():
    parsed = parse_ts(
        """
        export function load(id: string): User { return find(id) }
        export const save = async (user: User) => {}
        const legacy = function () {}
        export class Store {
          private items: Item[] = []
          add(item: Item) {}
          remove = (id: string) => {}
          get size(): number { return 0 }
        }
        export interface Reader {
          read(key: string): string
          onDone: (result: Result) => void
          limit: number
        }
        export type Options = { retries: number; log(line: string): void }
        export enum Level { Low, High }
        const count = 3
        """
    )

    assert symbols(parsed) == {
        "src.app.load": "function",
        "src.app.save": "function",
        "src.app.legacy": "function",
        "src.app.Store": "class",
        "src.app.Store.add": "method",
        "src.app.Store.remove": "method",
        "src.app.Store.size": "method",
        "src.app.Reader": "interface",
        "src.app.Reader.read": "method",
        "src.app.Reader.onDone": "method",
        "src.app.Options": "type",
        "src.app.Options.log": "method",
        "src.app.Level": "enum",
    }
    assert not parsed.has_errors


def test_a_symbol_starts_at_its_doc_comment_and_decorators():
    parsed = parse_ts(
        """
        // not a doc comment
        const first = () => 1

        /**
         * Looks a user up.
         * Returns null when there is none.
         */
        @Injectable()
        export class Users {
          /** by id */
          @Get(":id")
          find(id: string) {}
        }
        """
    )
    by_name = {s.name: s for s in parsed.symbols}

    assert (by_name["first"].start_line, by_name["first"].docstring) == (3, None)
    assert (by_name["Users"].start_line, by_name["Users"].end_line) == (5, 14)
    assert by_name["Users"].docstring == "Looks a user up.\nReturns null when there is none."
    assert by_name["Users"].signature == "export class Users"
    assert (by_name["find"].start_line, by_name["find"].docstring) == (11, "by id")
    assert by_name["find"].signature == "find(id: string)"
    assert refs(parsed, "decorator") == {("Injectable", None), ("Get", None)}


def test_this_super_new_and_jsx_are_written_the_way_the_resolver_reads_them():
    parsed = parse_ts(
        """
        class Page extends Base implements Routed, Named {
          render() {
            this.load()
            super.render()
            const cache = new Cache()
            return <Layout title="x"><ui.Panel /><div /></Layout>
          }
        }
        """,
        tsx=True,
    )

    assert refs(parsed, "inherit") == {("Base", None), ("Routed", None), ("Named", None)}
    assert refs(parsed, "call", "src.app.Page.render") == {
        ("self.load", None),
        ("super().render", None),
        ("Cache", None),
        ("Layout", None),
        ("ui.Panel", None),
    }


def test_a_typed_variable_carries_its_type_and_an_untyped_one_only_a_method_name():
    parsed = parse_ts(
        """
        function run(job: Job, other, maybe?: Queue | null) {
          const client = new Client()
          const made = makeClient()
          const cast = other as Worker
          let later: Promise<Result>
          job.start()
          other.stop()
          maybe.push(job)
          client.send()
          made.send()
          cast.work()
          later.done()
          for (const item of other.items) item.go()
          try {} catch (err) { err.report() }
          ;[1, 2].map((n) => n.toFixed())
          "a,b".split(",")
        }
        """
    )

    assert refs(parsed, "call", "src.app.run") == {
        ("Client", None),
        ("makeClient", None),
        ("job.start", "Job"),
        ("?.stop", None),
        ("maybe.push", "Queue"),
        ("client.send", "Client"),
        ("made.send", "makeClient"),
        ("cast.work", "Worker"),
        ("later.done", "Result"),
        ("?.go", None),
        ("?.report", None),
        ("?.toFixed", None),
    }


def test_uses_cover_types_and_callbacks_but_not_locals_globals_or_keys():
    parsed = parse_ts(
        """
        function build<T extends Shape>(input: T, opts: Options = defaults): Result<T> {
          const local = 1
          const table = { key: handler, local, [computed]: 2 }
          console.log(local, Math.max(1, 2), JSON.stringify(table))
          items.forEach(visit)
          return input as unknown as Result<T>
        }
        """
    )

    assert refs(parsed, "use", "src.app.build") == {
        ("Shape", None),
        ("Options", None),
        ("defaults", None),
        ("Result", None),
        ("handler", None),
        ("computed", None),
        ("visit", None),
    }
    assert refs(parsed, "returns") == {("Result", None)}


def test_attribute_facts_come_from_fields_constructor_parameters_and_assignments():
    parsed = parse_ts(
        """
        class Service {
          private readonly http: HttpClient
          cache = new Cache()
          constructor(private repo: Repo, plain: Plain, public log?: Logger) {
            this.queue = new Queue()
            this.plain = plain
          }
        }
        interface Context { req: HonoRequest; env: unknown }
        """
    )

    assert refs(parsed, "attr") == {
        ("http", "HttpClient"),
        ("cache", "Cache"),
        ("repo", "Repo"),
        ("log", "Logger"),
        ("queue", "Queue"),
        ("plain", "Plain"),
        ("req", "HonoRequest"),
    }


def test_return_types_declared_unwrapped_or_worked_out_from_the_body():
    parsed = parse_ts(
        """
        function a(): Promise<User> { return load() }
        function b() { if (x) return null; return new User() }
        const c = () => new Session()
        function d(): string { return "" }
        function e() { return x ? new User() : new Admin() }
        class Builder { with() { return this } }
        """
    )
    names = [s.qualified_name for s in parsed.symbols]
    returns = {
        names[r.scope].rsplit(".", 1)[-1]: r.expr for r in parsed.refs if r.kind == "returns"
    }

    assert returns == {"a": "User", "b": "User", "c": "Session", "with": "self"}


def test_imports_are_worked_out_to_module_names():
    parsed = parse_ts(
        """
        import React, { useState, type FC as Component } from "react"
        import * as api from "./api"
        import store from "../store/index.js"
        import { helper } from "./util.test"
        import "./setup"
        import styles from "./page.module.css"
        import { api as other } from "@/lib/api"
        const page = () => import("./pages/home")
        """,
        module="src.app.page",
    )

    assert imports(parsed) == {
        ("npm:react", "default", "React", False),
        ("npm:react", "useState", None, False),
        ("npm:react", "FC", "Component", False),
        ("src.app.api", None, "api", False),
        ("src.store", "default", "store", False),
        ("src.app.util_test", "helper", None, False),
        ("src.app.setup", None, None, False),
        ("npm:./page.module.css", "default", "styles", False),
        ("npm:@/lib/api", "api", "other", False),
        ("src.app.pages.home", None, None, False),
    }


def test_an_index_file_imports_relative_to_its_own_folder():
    parsed = parse_ts('import { a } from "./a"\nimport { b } from ".."\n', "src.store", True)

    assert imports(parsed) == {("src.store.a", "a", None, False), ("src", "b", None, False)}


def test_exports_that_rename_or_pass_things_on():
    parsed = parse_ts(
        """
        export { load, save as store } from "./io"
        export * from "./types"
        export * as tools from "./tools"
        function main() {}
        function helper() {}
        export { helper as assist, main }
        export default main
        """
    )

    assert imports(parsed) == {
        ("src.io", "load", None, False),
        ("src.io", "save", "store", False),
        ("src.types", None, None, True),
        ("src.tools", None, "tools", False),
        # a file's own names under another name, for whoever imports them
        ("src.app", "helper", "assist", False),
        ("src.app", "main", "default", False),
    }


def test_default_exports_with_and_without_a_name():
    named = parse_ts("export default function Home() {}\n")
    anonymous = parse_ts("export default () => 1\n")
    wrapped = parse_ts("function App() {}\nexport default memo(App)\n")

    assert symbols(named) == {"src.app.Home": "function"}
    assert imports(named) == {("src.app", "Home", "default", False)}
    assert symbols(anonymous) == {"src.app.default": "function"}
    assert imports(wrapped) == {("src.app", "App", "default", False)}


def test_a_wrapped_component_is_still_a_function():
    parsed = parse_ts(
        """
        export const Button = memo(forwardRefless((props: Props) => <b />))
        export const Field = forwardRef((props: Props, ref) => { return <Input ref={ref} /> })
        const rows = items.map((item) => <Row item={item} />)
        """,
        tsx=True,
    )

    assert symbols(parsed) == {"src.app.Field": "function"}
    assert refs(parsed, "call", "src.app.Field") == {("forwardRef", None), ("Input", None)}
    # anything else that takes a callback is a call, and the callback is part of it
    assert ("Row", None) in refs(parsed, "call", "src.app")


def test_type_aliases_say_what_they_stand_for():
    parsed = parse_ts(
        """
        type App = Hono<Env>
        type Both = Readable & Writable
        type Id = string | number
        type Handler = (c: Context, next: Next) => Response
        """
    )

    assert refs(parsed, "inherit", "src.app.App") == {("Hono", None)}
    assert refs(parsed, "inherit", "src.app.Both") == {("Readable", None), ("Writable", None)}
    # nothing to look members up on, and the resolver is told so
    assert refs(parsed, "inherit", "src.app.Id") == {("?", None)}
    assert refs(parsed, "use", "src.app.Handler") == {("Context", None), ("Next", None)}


def test_a_variable_called_self_is_not_this():
    parsed = parse_ts("function f() { const self = make(); self.run(); cls.go() }\n")

    assert refs(parsed, "call") == {("make", None), ("?.run", None), ("?.go", None)}


def test_generic_call_signatures_without_semicolons_still_parse():
    # tree-sitter-typescript 0.23 fails on the second signature and takes the
    # rest of the file with it. hono's types.ts is 2000 lines of this
    parsed = parse_ts(
        """
        interface Get {
          (key: string): string
          <K extends keyof Vars>(key: K): Vars[K]
          <K>(
            key: K
          ): unknown
        }
        export type * from "./types"
        export function after(): Late { return make() }
        """
    )

    assert not parsed.has_errors
    assert symbols(parsed) == {"src.app.Get": "interface", "src.app.after": "function"}
    assert ("src.types", None, None, True) in imports(parsed)
    by_name = {s.name: s for s in parsed.symbols}
    assert (by_name["Get"].start_line, by_name["Get"].end_line) == (2, 8)


def test_a_file_that_really_is_broken_says_so_and_keeps_what_it_can():
    parsed = parse_ts("export function ok() {}\nfunction broken( {\n")

    assert parsed.has_errors
    assert "src.app.ok" in symbols(parsed)
