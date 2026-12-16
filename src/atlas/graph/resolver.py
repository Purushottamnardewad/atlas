"""Turn the references the parser recorded into edges between symbols.

This runs over the whole repo at once, because what a name means in one file
depends on what other files define and re-export.

Neither Python nor TypeScript can be resolved exactly from the text alone (the
second because this does not run its type checker), so every edge says how it
was found:

  high    followed a name through scopes and imports to a definition, or found
          the method on the class that `self` belongs to
  medium  needed inheritance, or a type that was worked out for the receiver:
          from an annotation, from what a variable or attribute was assigned,
          or from what a function returns
  low     only the method name matched (receiver unknown), and few enough
          methods in the repo share that name to be worth listing

Calls into the standard library or third-party packages produce no edge.

Besides calls there are `references` edges, for a name that is read without
being called: a class in a type annotation, a function passed as a callback,
a property. They matter for "what depends on this" as much as calls do.
"""

import posixpath
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from atlas.parsing.names import (
    JS_BUILTIN_METHODS,
    JS_GLOBALS,
    PYTHON_BUILTIN_METHODS,
    PYTHON_BUILTINS,
)

# a method name shared by more classes than this tells us nothing
MAX_NAME_MATCHES = 3

_MAX_HOPS = 8

# between a module and a name in it, where a dot would be ambiguous
_IN_MODULE = "::"

# returned as the confidence when the receiver's class is known and simply
# has no such member. guessing by method name would contradict what we know
_BLOCKED = "blocked"

# things an instance can be of, and that have members to look up. a type alias
# is one because `type Options = { retries: number }` is an interface by another name
_CLASSLIKE = ("class", "interface", "type")


@dataclass(slots=True, frozen=True)
class _Dialect:
    """What a language brings with it that no repository defines."""

    builtins: frozenset[str]
    # method names that say nothing about the receiver: `x.join()` or `x.map()`
    # is far more likely a str or an array than the one class here that has one
    builtin_methods: frozenset[str]
    # a loose json.py in some folder must not swallow every `import json`
    stdlib: frozenset[str] = frozenset()


_DIALECTS = {
    "python": _Dialect(PYTHON_BUILTINS, PYTHON_BUILTIN_METHODS, frozenset(sys.stdlib_module_names)),
    "typescript": _Dialect(JS_GLOBALS, JS_BUILTIN_METHODS),
}


class _External:
    """Resolved, but to something outside the repo."""

    def __repr__(self) -> str:
        return "EXTERNAL"


EXTERNAL = _External()


@dataclass(slots=True)
class FileRow:
    id: int
    path: str
    module: str
    language: str = "python"


@dataclass(slots=True)
class SymbolRow:
    id: int
    file_id: int
    parent_id: int | None
    kind: str
    name: str
    qualified_name: str
    start_line: int = 0


@dataclass(slots=True)
class ImportRow:
    scope_id: int
    module: str
    name: str | None
    alias: str | None
    is_star: bool
    line: int


@dataclass(slots=True)
class RefRow:
    scope_id: int
    kind: str
    expr: str
    receiver_type: str | None
    line: int


@dataclass(slots=True, frozen=True)
class Edge:
    kind: str
    src_id: int
    dst_id: int
    line: int
    confidence: str


@dataclass(slots=True)
class Resolution:
    edges: list[Edge] = field(default_factory=list)
    # "calls.high", "calls.external", "inherits.unresolved", ...
    outcomes: Counter = field(default_factory=Counter)


@dataclass(slots=True, frozen=True)
class Options:
    """Parts of the resolver that can be switched off, to measure what each adds."""

    references: bool = True
    attribute_types: bool = True
    return_types: bool = True


Target = SymbolRow | _External | None

_ORDER = ("high", "medium", "low")


def _weaker(a: str, b: str) -> str:
    return a if _ORDER.index(a) >= _ORDER.index(b) else b


class Resolver:
    def __init__(
        self,
        files: list[FileRow],
        symbols: list[SymbolRow],
        imports: list[ImportRow],
        refs: list[RefRow],
        options: Options | None = None,
    ) -> None:
        self.imports = imports
        self.refs = refs
        self.options = options or Options()
        self.by_id = {s.id: s for s in symbols}
        self.directory = {f.id: posixpath.dirname(f.path) for f in files}
        self.language = {f.id: f.language for f in files}

        # (parent id, name) -> symbol. a later definition of the same name wins,
        # which is what happens at runtime too
        self.children: dict[tuple[int, str], SymbolRow] = {}
        self.modules: dict[str, list[SymbolRow]] = defaultdict(list)
        self.methods: dict[str, list[SymbolRow]] = defaultdict(list)
        # every definition of a name in one scope: a property's getter and
        # setter, @overload variants, a function defined in both arms of an if
        self.definitions: dict[tuple[int, str], list[SymbolRow]] = defaultdict(list)
        for s in symbols:
            if s.kind == "module":
                self.modules[s.qualified_name].append(s)
            else:
                self.children[(s.parent_id, s.name)] = s
                self.definitions[(s.parent_id, s.name)].append(s)
                if s.kind == "method":
                    self.methods[s.name].append(s)
        self.top_level = {name.split(".")[0] for name in self.modules}

        self.bindings: dict[int, dict[str, str]] = defaultdict(dict)
        self.stars: dict[int, list[str]] = defaultdict(list)
        for imp in imports:
            if imp.is_star:
                self.stars[imp.scope_id].append(imp.module)
            elif imp.name:
                file_id = self.by_id[imp.scope_id].file_id
                target = self._member_of(imp.module, imp.name, file_id) if imp.module else imp.name
                self.bindings[imp.scope_id][imp.alias or imp.name] = target
            elif imp.alias:
                self.bindings[imp.scope_id][imp.alias] = imp.module
            elif self.language.get(self.by_id[imp.scope_id].file_id, "python") == "python":
                # `import a.b.c` binds `a`. the TypeScript import with no names,
                # `import "./setup"`, binds nothing
                root = imp.module.split(".")[0]
                self.bindings[imp.scope_id][root] = root

        self.bases: dict[int, list[SymbolRow]] = defaultdict(list)
        # classes with at least one base we couldn't find in the repo
        self.outside_bases: set[int] = set()
        self._mro_cache: dict[int, list[SymbolRow]] = {}
        self._bases_known = False
        self._edges: set[Edge] = set()
        self._outcomes: Counter = Counter()

        # what the parser could tell about types. function id -> its `returns`
        # fact, and class id -> attribute name -> the `attr` facts for it
        self.returns: dict[int, RefRow] = {}
        self.attributes: dict[int, dict[str, list[RefRow]]] = defaultdict(lambda: defaultdict(list))
        for ref in refs:
            if ref.kind == "returns" and self.options.return_types:
                self.returns[ref.scope_id] = ref
            elif ref.kind == "attr" and self.options.attribute_types:
                cls = self._enclosing_class(self.by_id[ref.scope_id])
                if cls is not None:
                    self.attributes[cls.id][ref.expr].append(ref)
        self._return_cache: dict[int, Target] = {}
        self._returning: set[int] = set()
        self._attribute_cache: dict[tuple[int, str], Target] = {}
        # scratch state for the reference being resolved: the symbols its text
        # names along the way, and whether a type had to be inferred to get there
        self._named: list[SymbolRow] = []
        self._inferred = False
        # the reference ended on an attribute, and what came back is the class
        # of the value it holds, not something the text names
        self._held = False
        # (scope id, name) -> what an import binds that name to, when it may be
        # that or the definition next to it. filled in run()
        self.imported_twins: dict[tuple[int, str], SymbolRow] = {}
        # class id -> the classes that extend or implement it. filled in run()
        self.subtypes: dict[int, list[SymbolRow]] = defaultdict(list)

    def run(self) -> Resolution:
        self._find_imported_twins()
        self._resolve_imports()
        # bases first, method lookup on self/super needs them
        for ref in self.refs:
            if ref.kind == "inherit":
                self._resolve_base(ref)
        self._bases_known = True
        for cls_id, bases in self.bases.items():
            for base in bases:
                self.subtypes[base.id].append(self.by_id[cls_id])
        self._link_overrides()
        for ref in self.refs:
            if ref.kind in ("call", "decorator"):
                self._resolve_call(ref)
            elif ref.kind == "use":
                self._resolve_use(ref)
        edges = sorted(self._edges, key=lambda e: (e.src_id, e.line, e.kind, e.dst_id))
        return Resolution(edges, self._outcomes)

    # -- imports and bases ---------------------------------------------------

    def _find_imported_twins(self) -> None:
        """Names that are either imported or defined here, depending on the run.

        `try: from ._fast import parse`, then `except ImportError: def parse()`.
        Lookup finds the one defined here, but which of the two a caller gets is
        only known at runtime, so whatever depends on one depends on the other.
        """
        for ref in self.refs:
            if ref.kind != "either":
                continue
            bound = self.bindings.get(ref.scope_id, {}).get(ref.expr)
            if bound is None:
                continue
            twin = self._resolve_dotted(bound, self.by_id[ref.scope_id].file_id)
            if isinstance(twin, SymbolRow) and twin.kind != "module":
                self.imported_twins[(ref.scope_id, ref.expr)] = twin

    def _resolve_imports(self) -> None:
        for imp in self.imports:
            scope = self.by_id[imp.scope_id]
            dotted = imp.name
            if imp.name and imp.module:
                dotted = self._member_of(imp.module, imp.name, scope.file_id)
            target = self._resolve_dotted(dotted or imp.module, scope.file_id)
            if not isinstance(target, SymbolRow) and imp.name:
                # `from pkg.mod import SOME_CONSTANT`: still a dependency on the module
                module = self._resolve_dotted(imp.module, scope.file_id) if imp.module else None
                target = module if isinstance(module, SymbolRow) else target
            if isinstance(target, SymbolRow) and target.file_id == scope.file_id:
                # `export { helper as default }`: a file naming its own symbol for
                # others to import is not a dependency on anything
                continue
            if isinstance(target, SymbolRow):
                self._add("imports", scope.id, target.id, imp.line, "high")
                self._outcomes["imports.resolved"] += 1
            elif target is EXTERNAL:
                self._outcomes["imports.external"] += 1
            else:
                self._outcomes["imports.unresolved"] += 1

    def _link_overrides(self) -> None:
        """A method that implements or overrides one further up depends on it.

        Change what the interface promises and every implementation has to
        follow. TypeScript only, where the relation is declared.
        """
        for (parent_id, name), method in self.children.items():
            owner = self.by_id.get(parent_id)
            if method.kind != "method" or owner is None or not self._is_typescript(method):
                continue
            if owner.kind not in _CLASSLIKE:
                continue
            for ancestor in self._mro(owner)[1:]:
                declared = self.children.get((ancestor.id, name))
                if declared is not None:
                    self._add("inherits", method.id, declared.id, method.start_line, "high")
                    self._outcomes["inherits.overrides"] += 1

    def _resolve_base(self, ref: RefRow) -> None:
        cls = self.by_id[ref.scope_id]
        # the base expression is evaluated where the class statement sits
        outside = self.by_id.get(cls.parent_id)
        target = self._resolve_expr(outside, ref.expr) if outside else None
        if isinstance(target, SymbolRow) and target.kind in _CLASSLIKE:
            self.bases[cls.id].append(target)
            self._add("inherits", cls.id, target.id, ref.line, "high")
            self._outcomes["inherits.resolved"] += 1
        elif target is EXTERNAL:
            self.outside_bases.add(cls.id)
            self._outcomes["inherits.external"] += 1
        else:
            self.outside_bases.add(cls.id)
            self._outcomes["inherits.unresolved"] += 1

    # -- calls and uses ------------------------------------------------------

    def _resolve_call(self, ref: RefRow) -> None:
        scope = self.by_id[ref.scope_id]
        if ref.kind == "decorator":
            # decorators are looked up from outside the thing they decorate
            scope = self.by_id.get(scope.parent_id, scope)
        target, confidence, named = self._resolve_written(scope, ref.expr, ref.receiver_type)

        if target is EXTERNAL:
            targets, outcome = [], "external"
        elif isinstance(target, SymbolRow) and self._held and self._is_typescript(scope):
            # app.get(...) where `get: HandlerInterface` is a property. what runs
            # is the value in it. the interface is its type, and calling a value
            # is not a call to its type
            targets, outcome = [], "unresolved"
        elif isinstance(target, SymbolRow):
            is_module = target.kind == "module"
            targets, outcome = ([], "unresolved") if is_module else ([target], confidence)
        elif confidence != _BLOCKED and "." in ref.expr:
            # receiver unknown: all that is left is the method name
            targets, outcome = self._by_method_name(ref.expr.rsplit(".", 1)[-1], scope.file_id)
        else:
            targets, outcome = [], "unresolved"

        self._outcomes[f"calls.{outcome}"] += 1
        for found in targets:
            self._add("calls", ref.scope_id, found.id, ref.line, outcome)
            for relative in self._family(found):
                self._add("calls", ref.scope_id, relative.id, ref.line, _weaker(outcome, "medium"))
        # `Client.build(...)` calls build, and also mentions Client
        self._add_references(ref, [s for s in named if s is not target])

    def _resolve_use(self, ref: RefRow) -> None:
        scope = self.by_id[ref.scope_id]
        _, _, named = self._resolve_written(scope, ref.expr, ref.receiver_type)
        self._add_references(ref, named)

    def _add_references(self, ref: RefRow, symbols: list[SymbolRow]) -> None:
        if not self.options.references:
            return
        plain = ref.receiver_type is None and ref.expr.split(".")[0] not in ("self", "cls")
        confidence = "high" if plain and not self._inferred else "medium"
        for symbol in symbols:
            if symbol.kind != "module" and symbol.id != ref.scope_id:
                self._add("references", ref.scope_id, symbol.id, ref.line, confidence)
                self._outcomes[f"references.{confidence}"] += 1
                for relative in self._family(symbol):
                    if relative.id != ref.scope_id:
                        self._add("references", ref.scope_id, relative.id, ref.line, "medium")

    def _resolve_written(
        self, scope: SymbolRow, expr: str, receiver_type: str | None
    ) -> tuple[Target, str, list[SymbolRow]]:
        """Resolve a reference as it appears in the code.

        Gives back the target, how confident the resolution is, and every
        symbol the text names on the way there (the target included).
        """
        self._named = []
        self._inferred = False
        self._held = False
        target, confidence = self._resolve_ref(scope, expr, receiver_type, 0)
        return target, confidence, self._named

    def _resolve_ref(
        self, scope: SymbolRow, expr: str, receiver_type: str | None, hops: int
    ) -> tuple[Target, str]:
        parts = expr.split(".")
        root = parts[0]

        if root == "?":
            return None, ""

        if root in ("self", "cls"):
            cls = self._enclosing_class(scope)
            if cls is None:
                return None, ""
            if len(parts) == 1:
                # cls(...) builds an instance of the class we're in
                return (cls, "medium") if root == "cls" else (None, "")
            own = (cls.id, parts[1].removesuffix("()")) in self.children
            target = self._walk(cls, parts[1:], scope.file_id, hops)
            return target, "high" if own and len(parts) == 2 else "medium"

        if root == "super()":
            cls = self._enclosing_class(scope)
            if cls is None or len(parts) < 2:
                return None, _BLOCKED
            name = parts[1].removesuffix("()")
            for base in self._mro(cls)[1:]:
                if (base.id, name) in self.children:
                    target = self._walk(base, parts[1:], scope.file_id, hops)
                    return target, "high" if len(parts) == 2 else "medium"
            # the parent that defines it isn't in this repo
            return EXTERNAL, ""

        if receiver_type:
            receiver = self._instance_type(scope, receiver_type, hops)
            if receiver is EXTERNAL:
                return EXTERNAL, ""
            if isinstance(receiver, SymbolRow):
                target = self._walk(receiver, parts[1:], receiver.file_id, hops)
                return target, "medium" if target is not None else _BLOCKED
            return None, ""

        base = self._lookup(scope, root.removesuffix("()"))
        if not isinstance(base, SymbolRow):
            return base, ""
        self._named.append(base)
        if root.endswith("()"):
            self._inferred = True
            base = self._as_instance(base, hops)
            if not isinstance(base, SymbolRow):
                return base, ""
        target = self._walk(base, parts[1:], scope.file_id, hops)
        return target, "medium" if self._inferred else "high"

    # -- types ---------------------------------------------------------------

    def _instance_type(self, scope: SymbolRow, type_expr: str, hops: int) -> Target:
        """The class of the value a type expression stands for.

        `Client` means an instance of Client. `make_client` means whatever
        make_client returns, which is how `x = make_client()` gets its type.
        """
        if hops > _MAX_HOPS:
            return None
        if type_expr in ("self", "cls"):
            return self._enclosing_class(scope)
        # this is a detour: what it names is not named by the reference itself
        saved = self._named, self._inferred, self._held
        self._named, self._inferred = [], False
        try:
            target, _ = self._resolve_ref(scope, type_expr, None, hops + 1)
        finally:
            self._named, self._inferred, self._held = saved
        return self._as_instance(target, hops + 1)

    def _as_instance(self, target: Target, hops: int) -> Target:
        if not isinstance(target, SymbolRow):
            return target
        if target.kind in _CLASSLIKE:
            return target
        if target.kind in ("function", "method"):
            return self._return_type(target, hops)
        return None

    def _return_type(self, function: SymbolRow, hops: int) -> Target:
        if function.id in self._return_cache:
            return self._return_cache[function.id]
        # a property's getter and setter share a name, and only the getter says
        # what it returns. take whichever definition does
        same_name = self.definitions.get((function.parent_id, function.name)) or [function]
        declaring = next((d for d in same_name if d.id in self.returns), None)
        if declaring is None or function.id in self._returning or hops > _MAX_HOPS:
            return None
        # a function can return a call to itself, or two can return each other
        self._returning.add(function.id)
        try:
            fact = self.returns[declaring.id]
            result = self._instance_type(declaring, fact.expr, hops + 1)
        finally:
            self._returning.discard(function.id)
        self._return_cache[function.id] = result
        return result

    def _attribute_type(self, cls: SymbolRow, name: str, hops: int) -> Target:
        """What an instance attribute holds, when every assignment to it agrees."""
        key = (cls.id, name)
        if key in self._attribute_cache:
            return self._attribute_cache[key]
        result: Target = None
        for owner in self._mro(cls):
            facts = self.attributes.get(owner.id, {}).get(name)
            if not facts:
                continue
            found = [
                self._instance_type(self.by_id[f.scope_id], f.receiver_type, hops + 1)
                for f in facts
            ]
            classes = {t.id: t for t in found if isinstance(t, SymbolRow)}
            if len(classes) == 1:
                result = next(iter(classes.values()))
            elif not classes and any(t is EXTERNAL for t in found):
                result = EXTERNAL
            break
        if hops <= _MAX_HOPS:
            self._attribute_cache[key] = result
        return result

    def _by_method_name(self, name: str, from_file: int) -> tuple[list[SymbolRow], str]:
        if name.startswith("__") and name.endswith("__"):
            return [], "unresolved"
        language = self.language.get(from_file, "python")
        if name in _DIALECTS[language].builtin_methods:
            return [], "ambiguous"
        # a Python call is never to a TypeScript method of the same name
        candidates = [
            m for m in self.methods.get(name, ()) if self.language.get(m.file_id) == language
        ]
        if 0 < len(candidates) <= MAX_NAME_MATCHES:
            return candidates, "low"
        return [], "ambiguous" if candidates else "unresolved"

    # -- name lookup ---------------------------------------------------------

    def _resolve_expr(self, scope: SymbolRow, expr: str) -> Target:
        """Resolve a dotted expression as seen from inside `scope`."""
        return self._resolve_written(scope, expr, None)[0]

    def _lookup(self, scope: SymbolRow, name: str) -> Target:
        current: SymbolRow | None = scope
        innermost = True
        while current is not None:
            # same rule in both languages: a class body is not an enclosing scope
            # for the functions defined in it
            if innermost or current.kind not in _CLASSLIKE:
                child = self.children.get((current.id, name))
                if child:
                    return child
                bound = self.bindings.get(current.id, {}).get(name)
                if bound is not None:
                    return self._resolve_dotted(bound, current.file_id)
                for module in self.stars.get(current.id, ()):
                    starred = self._member_of(module, name, current.file_id)
                    target = self._resolve_dotted(starred, current.file_id)
                    if isinstance(target, SymbolRow):
                        return target
            innermost = False
            current = self.by_id.get(current.parent_id)
        language = self.language.get(scope.file_id, "python")
        return EXTERNAL if name in _DIALECTS[language].builtins else None

    def _resolve_dotted(self, dotted: str, from_file: int, hops: int = 0) -> Target:
        """Resolve an absolute dotted path like pkg.mod.Class.method."""
        if hops > _MAX_HOPS:
            return None
        if _IN_MODULE in dotted:
            # the module is spelled out, so there is nothing to try
            name, _, rest = dotted.partition(_IN_MODULE)
            module = self._module(name, from_file)
            if module is None:
                return None if name.split(".")[0] in self.top_level else EXTERNAL
            return self._walk(module, rest.split("."), from_file, hops)
        parts = dotted.split(".")
        for cut in range(len(parts), 0, -1):
            module = self._module(".".join(parts[:cut]), from_file)
            if module:
                return self._walk(module, parts[cut:], from_file, hops)
        return None if parts[0] in self.top_level else EXTERNAL

    def _walk(self, start: SymbolRow, rest: list[str], from_file: int, hops: int) -> Target:
        """Follow attribute names from a symbol.

        A part written `name()` is called before going on, and reading an
        attribute off a method without calling it treats the method as a
        property. Both move on to the returned type, when it is known.
        """
        current = start
        last = len(rest) - 1
        for i, raw in enumerate(rest):
            called = raw.endswith("()")
            part = raw[:-2] if called else raw

            if current.kind == "module":
                child = self.children.get((current.id, part))
                if child is None:
                    # re-export: the module imported this name from somewhere else
                    bound = self.bindings.get(current.id, {}).get(part)
                    if bound is not None:
                        head = bound + ("()" if called else "")
                        tail = ".".join(rest[i + 1 :])
                        if tail and _IN_MODULE not in bound and not called:
                            # bound to a whole module: `export * as tools from "./tools"`
                            onward = self._member_of(bound, tail, current.file_id)
                        else:
                            onward = f"{head}.{tail}" if tail else head
                        return self._resolve_dotted(onward, current.file_id, hops + 1)
                    if self.language.get(current.file_id, "python") == "python":
                        # pkg.sub, where sub is a module nobody imported by name
                        child = self._module(f"{current.qualified_name}.{part}", from_file)
                if child is None:
                    for module in self.stars.get(current.id, ()):
                        onward = self._member_of(module, ".".join(rest[i:]), current.file_id)
                        target = self._resolve_dotted(onward, current.file_id, hops + 1)
                        if isinstance(target, SymbolRow):
                            return target
                    return None
                current = child
            elif current.kind in _CLASSLIKE:
                found = self._member(current, part)
                if found:
                    current = found[0]
                else:
                    holds = None if called else self._attribute_type(current, part, hops)
                    if isinstance(holds, SymbolRow):
                        # not a method: an attribute whose type we know
                        self._inferred = True
                        self._held = i == last
                        current = holds
                        continue
                    if holds is EXTERNAL or self._inherits_from_outside(current):
                        return EXTERNAL
                    return None
            else:
                # attribute of a plain function
                return None

            self._named.append(current)
            if called:
                self._inferred = True
                current = self._as_instance(current, hops)
            elif i < last and current.kind in ("function", "method"):
                self._inferred = True
                current = self._return_type(current, hops)
            if not isinstance(current, SymbolRow):
                return current
        return current

    def _member_of(self, module: str, name: str, file_id: int) -> str:
        """How "this name, from that module" is written down for later.

        In Python `pkg.name` can be a submodule or something defined in pkg,
        and which one is found out by trying. A TypeScript import always means
        a name inside the module, even when a file of that name sits next to
        it, so the two halves are kept apart.
        """
        if self.language.get(file_id, "python") == "python":
            return f"{module}.{name}"
        return f"{module}{_IN_MODULE}{name}"

    def _module(self, name: str, from_file: int) -> SymbolRow | None:
        # one repo can hold both languages, and neither imports the other's files
        language = self.language.get(from_file, "python")
        candidates = [
            c for c in self.modules.get(name, ()) if self.language.get(c.file_id) == language
        ]
        if not candidates:
            return None
        here = self.directory.get(from_file)
        if "." not in name and name in _DIALECTS[language].stdlib:
            # a loose json.py or logging.py in some folder must not swallow every
            # `import json` in the repo. only its neighbours can mean that file.
            candidates = [c for c in candidates if self.directory.get(c.file_id) == here]
        if len(candidates) == 1:
            return candidates[0]
        nearby = [c for c in candidates if self.directory.get(c.file_id) == here]
        return nearby[0] if len(nearby) == 1 else None

    # -- classes -------------------------------------------------------------

    def _enclosing_class(self, scope: SymbolRow) -> SymbolRow | None:
        current: SymbolRow | None = scope
        while current is not None:
            if current.kind in _CLASSLIKE:
                return current
            current = self.by_id.get(current.parent_id)
        return None

    def _is_typescript(self, symbol: SymbolRow) -> bool:
        return self.language.get(symbol.file_id) == "typescript"

    def _family(self, member: SymbolRow) -> list[SymbolRow]:
        """The same member further up and further down the hierarchy.

        `router.add(...)` on something typed as the Router interface runs
        whichever class implements it, and a call on one implementation is
        still a use of what the interface promises. The TypeScript compiler
        treats the declaration and its implementations as one symbol, and for
        "what depends on this" that is the right answer. TypeScript only:
        Python has no declared interfaces to go by.
        """
        if member.kind != "method" or not self._is_typescript(member):
            return []
        owner = self.by_id.get(member.parent_id)
        if owner is None or owner.kind not in _CLASSLIKE:
            return []
        found = []
        for ancestor in self._mro(owner)[1:]:
            relative = self.children.get((ancestor.id, member.name))
            if relative is not None:
                found.append(relative)
        seen = {owner.id}
        stack = list(self.subtypes.get(owner.id, ()))
        while stack:
            cls = stack.pop()
            if cls.id in seen:
                continue
            seen.add(cls.id)
            relative = self.children.get((cls.id, member.name))
            if relative is not None:
                found.append(relative)
            stack.extend(self.subtypes.get(cls.id, ()))
        return found

    def _mro(self, cls: SymbolRow) -> list[SymbolRow]:
        """The class, then its bases depth-first, left to right.

        Not real C3 linearisation. It differs only for diamond hierarchies, and
        there it still finds a definition of the method, just maybe not the one
        Python would pick first.
        """
        cached = self._mro_cache.get(cls.id)
        if cached is not None:
            return cached
        order: list[SymbolRow] = []
        seen: set[int] = set()
        stack = [cls]
        while stack:
            current = stack.pop()
            if current.id in seen:
                continue
            seen.add(current.id)
            order.append(current)
            stack.extend(reversed(self.bases.get(current.id, ())))
        # while bases are still being filled in, an answer may be incomplete
        if self._bases_known:
            self._mro_cache[cls.id] = order
        return order

    def _inherits_from_outside(self, cls: SymbolRow) -> bool:
        return any(c.id in self.outside_bases for c in self._mro(cls))

    def _member(self, cls: SymbolRow, name: str) -> tuple[SymbolRow, bool] | None:
        """Find `name` on a class. The flag says whether it was inherited."""
        for owner in self._mro(cls):
            member = self.children.get((owner.id, name))
            if member:
                return member, owner.id != cls.id
        return None

    def _add(self, kind: str, src: int, dst: int, line: int, confidence: str) -> None:
        target = self.by_id[dst]
        key = (target.parent_id, target.name)
        # a name defined more than once in a scope is one thing to whoever uses
        # it. `obj.value` depends on the property, getter and setter alike
        same_name = list(self.definitions.get(key) or [target])
        twin = self.imported_twins.get(key)
        if twin is not None:
            same_name += self.definitions.get((twin.parent_id, twin.name)) or [twin]
        for definition in same_name:
            if definition.id != src or definition.id == dst:
                self._edges.add(Edge(kind, src, definition.id, line, confidence))
