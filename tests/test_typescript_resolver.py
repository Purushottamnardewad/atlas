"""TypeScript through the same resolver Python goes through."""

from support import build_graph


def test_calls_across_files_through_named_default_and_namespace_imports():
    graph = build_graph(
        {
            "src/io.ts": """
                export function load() {}
                export default function save() {}
                export const close = () => {}
            """,
            "src/main.ts": """
                import save, { load as read } from "./io"
                import * as io from "./io.js"

                export function run() {
                  read()
                  save()
                  io.close()
                }
            """,
        }
    )

    assert graph.calls("src.main.run") == {
        ("src.io.load", "high"),
        ("src.io.save", "high"),
        ("src.io.close", "high"),
    }
    assert graph.targets("imports", "src.main") == {"src.io.load", "src.io.save", "src.io"}
    # naming its own function as the default is not the file importing anything
    assert graph.targets("imports", "src.io") == set()


def test_a_barrel_file_passes_names_on():
    graph = build_graph(
        {
            "src/store/cache.ts": "export class Cache { get() {} }\nexport function warm() {}\n",
            "src/store/index.ts": """
                export { Cache as Store } from "./cache"
                export * from "./cache"
            """,
            "src/app.ts": """
                import { Store, warm } from "./store"

                export function start() {
                  warm()
                  new Store().get()
                }
            """,
        }
    )

    assert graph.calls("src.app.start") == {
        ("src.store.cache.warm", "high"),
        ("src.store.cache.Cache", "high"),
        ("src.store.cache.Cache.get", "medium"),
    }


def test_an_import_means_the_name_in_the_module_not_the_file_next_to_it():
    # ./format exports a function called format, and the folder's index passes
    # it on. `import { format } from "./utils"` is the function, not the file
    graph = build_graph(
        {
            "src/utils/format.ts": "export function format() {}\n",
            "src/utils/index.ts": 'export { format } from "./format"\n',
            "src/app.ts": 'import { format } from "./utils"\nexport const run = () => format()\n',
        }
    )

    assert graph.calls("src.app.run") == {("src.utils.format.format", "high")}


def test_methods_on_this_on_typed_values_and_through_properties():
    graph = build_graph(
        {
            "src/http.ts": """
                export class Http { get(url: string) {} }
                export function makeHttp(): Http { return new Http() }
            """,
            "src/users.ts": """
                import { Http, makeHttp } from "./http"

                export class Users {
                  constructor(private http: Http) {}
                  find() { return this.fetch() }
                  fetch() { return this.http.get("/users") }
                }
                export function direct(client: Http) { client.get("/") }
                export function made() { const client = makeHttp(); client.get("/") }
            """,
        }
    )

    assert graph.calls("src.users.Users.find") == {("src.users.Users.fetch", "high")}
    assert graph.calls("src.users.Users.fetch") == {("src.http.Http.get", "medium")}
    assert graph.calls("src.users.direct") == {("src.http.Http.get", "medium")}
    assert ("src.http.Http.get", "medium") in graph.calls("src.users.made")


def test_inheritance_and_super():
    graph = build_graph(
        {
            "src/base.ts": """
                export class Base { save() {} }
                export interface Named { name(): string }
            """,
            "src/model.ts": """
                import { Base, Named } from "./base"

                export class Model extends Base implements Named {
                  name() { return "" }
                  store() { super.save(); this.save() }
                }
            """,
        }
    )

    assert graph.targets("inherits", "src.model.Model") == {"src.base.Base", "src.base.Named"}
    # super.save() names the parent's method outright. this.save() finds it by inheritance
    assert graph.calls("src.model.Model.store") == {
        ("src.base.Base.save", "high"),
        ("src.base.Base.save", "medium"),
    }


def test_a_call_through_an_interface_reaches_what_implements_it():
    graph = build_graph(
        {
            "src/router.ts": """
                export interface Router { add(path: string): void }
                export class TrieRouter implements Router { add(path: string) {} }
                export class RegExpRouter implements Router { add(path: string) {} }
                export class Unrelated { add(path: string) {} }
            """,
            "src/app.ts": """
                import type { Router } from "./router"
                import { TrieRouter } from "./router"

                export function register(router: Router) { router.add("/") }
                export function exact(router: TrieRouter) { router.add("/") }
            """,
        }
    )

    assert graph.calls("src.app.register") == {
        ("src.router.Router.add", "medium"),
        ("src.router.TrieRouter.add", "medium"),
        ("src.router.RegExpRouter.add", "medium"),
    }
    # and a call on one implementation is a use of what the interface promises
    assert graph.calls("src.app.exact") == {
        ("src.router.TrieRouter.add", "medium"),
        ("src.router.Router.add", "medium"),
    }
    # the implementations themselves depend on the declaration. the class that
    # merely has a method of that name does not
    assert graph.targets("inherits", "src.router.TrieRouter.add") == {"src.router.Router.add"}
    assert graph.targets("inherits", "src.router.Unrelated.add") == set()


def test_calling_a_property_is_not_a_call_to_its_type():
    graph = build_graph(
        {
            "src/app.ts": """
                interface Handler { (path: string): void }
                class App { get: Handler; run() { this.get("/") } }
            """,
        }
    )

    assert graph.calls("src.app.App.run") == set()
    assert graph.targets("references", "src.app.App") == {"src.app.Handler"}


def test_types_components_and_callbacks_are_references():
    graph = build_graph(
        {
            "src/ui.tsx": """
                export interface Props { label: string }
                export type Size = "s" | "l"
                export enum Tone { Calm, Loud }
                export const Button = (props: Props) => <button>{props.label}</button>
                export function onClick() {}
            """,
            "src/page.tsx": """
                import { Button, onClick, Tone, type Props, type Size } from "./ui"

                export function Page(props: Props, size: Size) {
                  const tone = Tone.Loud
                  return <Button label="go" onClick={onClick} />
                }
            """,
        }
    )

    assert graph.calls("src.page.Page") == {("src.ui.Button", "high")}
    assert graph.targets("references", "src.page.Page") == {
        "src.ui.Props",
        "src.ui.Size",
        "src.ui.Tone",
        "src.ui.onClick",
    }


def test_globals_and_packages_are_outside_and_never_guessed_at():
    graph = build_graph(
        {
            "src/log.ts": "export class Logger { log(line: string) {} push(x: unknown) {} }\n",
            "src/app.ts": """
                import axios from "axios"

                export function run(items, thing) {
                  console.log("x")
                  axios.get("/")
                  items.push(1)
                  thing.log("only one class here has this, but log is everybody's")
                  JSON.parse("{}")
                }
            """,
        }
    )

    assert graph.calls("src.app.run") == set()
    assert graph.outcomes["calls.external"] == 3
    assert graph.outcomes["calls.ambiguous"] == 2


def test_an_unknown_receiver_falls_back_to_a_rare_method_name():
    graph = build_graph(
        {
            "src/queue.ts": "export class Queue { enqueueJob(job: unknown) {} }\n",
            "src/app.ts": "export function run(q) { q.enqueueJob(1) }\n",
        }
    )

    assert graph.calls("src.app.run") == {("src.queue.Queue.enqueueJob", "low")}


def test_the_two_languages_do_not_resolve_into_each_other():
    graph = build_graph(
        {
            "api.py": """
                def fetch():
                    pass

                class Client:
                    def refresh_token(self):
                        pass
            """,
            "api.ts": "export function fetchAll() {}\n",
            "main.py": "import api\n\ndef run():\n    api.fetch()\n",
            "main.ts": """
                import { fetchAll } from "./api"
                export function run(client) { fetchAll(); client.refresh_token() }
            """,
        }
    )

    assert graph.calls("main.run") == {("api.fetch", "high"), ("api.fetchAll", "high")}
    # one edge each, to its own language: the names are the same, the symbols are not
    assert {e for e in graph.edges if e[0] == "calls"} == {
        ("calls", "main.run", "api.fetch", "high"),
        ("calls", "main.run", "api.fetchAll", "high"),
    }
