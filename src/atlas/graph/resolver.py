"""Turn the references the parser recorded into edges between symbols.

This runs over the whole repo at once, because what a name means in one file
depends on what other files define and re-export.

Python can't be resolved exactly without running it, so every edge says how
it was found:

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

import builtins
import io
import posixpath
import sys
import types
from collections import Counter, defaultdict
from dataclasses import dataclass, field

# a method name shared by more classes than this tells us nothing
MAX_NAME_MATCHES = 3

_MAX_HOPS = 8

# returned as the confidence when the receiver's class is known and simply
# has no such member. guessing by method name would contradict what we know
_BLOCKED = "blocked"

_BUILTINS = frozenset(dir(builtins))


def _names_on(*types: type) -> frozenset[str]:
    return frozenset(name for t in types for name in dir(t))


# when all we have is a method name, `x.join()` or `x.items()` is far more
# likely a str or a dict than the one class in the repo that also defines it
_BUILTIN_METHODS = _names_on(
    str, bytes, bytearray, list, dict, set, frozenset, tuple, int, float,
    io.BufferedReader, io.TextIOWrapper, io.BytesIO, types.GeneratorType, types.CoroutineType,
)  # fmt: skip
_STDLIB = frozenset(sys.stdlib_module_names)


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


@dataclass(slots=True)
class SymbolRow:
    id: int
    file_id: int
    parent_id: int | None
    kind: str
    name: str
    qualified_name: str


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
                target = f"{imp.module}.{imp.name}" if imp.module else imp.name
                self.bindings[imp.scope_id][imp.alias or imp.name] = target
            elif imp.alias:
                self.bindings[imp.scope_id][imp.alias] = imp.module
            else:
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

    def run(self) -> Resolution:
        self._resolve_imports()
        # bases first, method lookup on self/super needs them
        for ref in self.refs:
            if ref.kind == "inherit":
                self._resolve_base(ref)
        self._bases_known = True
        for ref in self.refs:
            if ref.kind in ("call", "decorator"):
                self._resolve_call(ref)
            elif ref.kind == "use":
                self._resolve_use(ref)
        edges = sorted(self._edges, key=lambda e: (e.src_id, e.line, e.kind, e.dst_id))
        return Resolution(edges, self._outcomes)

    # -- imports and bases ---------------------------------------------------

    def _resolve_imports(self) -> None:
        for imp in self.imports:
            scope = self.by_id[imp.scope_id]
            dotted = f"{imp.module}.{imp.name}" if imp.name and imp.module else imp.name
            target = self._resolve_dotted(dotted or imp.module, scope.file_id)
            if not isinstance(target, SymbolRow) and imp.name:
                # `from pkg.mod import SOME_CONSTANT`: still a dependency on the module
                module = self._resolve_dotted(imp.module, scope.file_id) if imp.module else None
                target = module if isinstance(module, SymbolRow) else target
            if isinstance(target, SymbolRow):
                self._add("imports", scope.id, target.id, imp.line, "high")
                self._outcomes["imports.resolved"] += 1
            elif target is EXTERNAL:
                self._outcomes["imports.external"] += 1
            else:
                self._outcomes["imports.unresolved"] += 1

    def _resolve_base(self, ref: RefRow) -> None:
        cls = self.by_id[ref.scope_id]
        # the base expression is evaluated where the class statement sits
        outside = self.by_id.get(cls.parent_id)
        target = self._resolve_expr(outside, ref.expr) if outside else None
        if isinstance(target, SymbolRow) and target.kind == "class":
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
        elif isinstance(target, SymbolRow):
            is_module = target.kind == "module"
            targets, outcome = ([], "unresolved") if is_module else ([target], confidence)
        elif confidence != _BLOCKED and "." in ref.expr:
            # receiver unknown: all that is left is the method name
            targets, outcome = self._by_method_name(ref.expr.rsplit(".", 1)[-1])
        else:
            targets, outcome = [], "unresolved"

        self._outcomes[f"calls.{outcome}"] += 1
        for found in targets:
            self._add("calls", ref.scope_id, found.id, ref.line, outcome)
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

    def _resolve_written(
        self, scope: SymbolRow, expr: str, receiver_type: str | None
    ) -> tuple[Target, str, list[SymbolRow]]:
        """Resolve a reference as it appears in the code.

        Gives back the target, how confident the resolution is, and every
        symbol the text names on the way there (the target included).
        """
        self._named = []
        self._inferred = False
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
        saved = self._named, self._inferred
        self._named, self._inferred = [], False
        try:
            target, _ = self._resolve_ref(scope, type_expr, None, hops + 1)
        finally:
            self._named, self._inferred = saved
        return self._as_instance(target, hops + 1)

    def _as_instance(self, target: Target, hops: int) -> Target:
        if not isinstance(target, SymbolRow):
            return target
        if target.kind == "class":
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

    def _by_method_name(self, name: str) -> tuple[list[SymbolRow], str]:
        if name.startswith("__") and name.endswith("__"):
            return [], "unresolved"
        if name in _BUILTIN_METHODS:
            return [], "ambiguous"
        candidates = self.methods.get(name, [])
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
            # same rule as Python: a class body is not an enclosing scope for
            # the functions defined in it
            if innermost or current.kind != "class":
                child = self.children.get((current.id, name))
                if child:
                    return child
                bound = self.bindings.get(current.id, {}).get(name)
                if bound is not None:
                    return self._resolve_dotted(bound, current.file_id)
                for module in self.stars.get(current.id, ()):
                    target = self._resolve_dotted(f"{module}.{name}", current.file_id)
                    if isinstance(target, SymbolRow):
                        return target
            innermost = False
            current = self.by_id.get(current.parent_id)
        return EXTERNAL if name in _BUILTINS else None

    def _resolve_dotted(self, dotted: str, from_file: int, hops: int = 0) -> Target:
        """Resolve an absolute dotted path like pkg.mod.Class.method."""
        if hops > _MAX_HOPS:
            return None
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
                        onward = ".".join([bound + ("()" if called else ""), *rest[i + 1 :]])
                        return self._resolve_dotted(onward, current.file_id, hops + 1)
                    child = self._module(f"{current.qualified_name}.{part}", from_file)
                if child is None:
                    for module in self.stars.get(current.id, ()):
                        onward = ".".join([module, *rest[i:]])
                        target = self._resolve_dotted(onward, current.file_id, hops + 1)
                        if isinstance(target, SymbolRow):
                            return target
                    return None
                current = child
            elif current.kind == "class":
                found = self._member(current, part)
                if found:
                    current = found[0]
                else:
                    holds = None if called else self._attribute_type(current, part, hops)
                    if isinstance(holds, SymbolRow):
                        # not a method: an attribute whose type we know
                        self._inferred = True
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

    def _module(self, name: str, from_file: int) -> SymbolRow | None:
        candidates = self.modules.get(name)
        if not candidates:
            return None
        here = self.directory.get(from_file)
        if "." not in name and name in _STDLIB:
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
            if current.kind == "class":
                return current
            current = self.by_id.get(current.parent_id)
        return None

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
        # a name defined more than once in a scope is one thing to whoever uses
        # it. `obj.value` depends on the property, getter and setter alike
        for definition in self.definitions.get((target.parent_id, target.name)) or [target]:
            if definition.id != src or definition.id == dst:
                self._edges.add(Edge(kind, src, definition.id, line, confidence))
