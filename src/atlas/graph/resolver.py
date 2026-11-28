"""Turn the references the parser recorded into edges between symbols.

This runs over the whole repo at once, because what a name means in one file
depends on what other files define and re-export.

Python can't be resolved exactly without running it, so every call edge says
how it was found:

  high    followed a name through scopes and imports to a definition, or found
          the method on the class that `self` belongs to
  medium  needed inheritance, or a type we inferred for the receiver
  low     only the method name matched (receiver unknown), and few enough
          methods in the repo share that name to be worth listing

Calls into the standard library or third-party packages produce no edge.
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


Target = SymbolRow | _External | None


class Resolver:
    def __init__(
        self,
        files: list[FileRow],
        symbols: list[SymbolRow],
        imports: list[ImportRow],
        refs: list[RefRow],
    ) -> None:
        self.imports = imports
        self.refs = refs
        self.by_id = {s.id: s for s in symbols}
        self.directory = {f.id: posixpath.dirname(f.path) for f in files}

        # (parent id, name) -> symbol. a later definition of the same name wins,
        # which is what happens at runtime too
        self.children: dict[tuple[int, str], SymbolRow] = {}
        self.modules: dict[str, list[SymbolRow]] = defaultdict(list)
        self.methods: dict[str, list[SymbolRow]] = defaultdict(list)
        for s in symbols:
            if s.kind == "module":
                self.modules[s.qualified_name].append(s)
            else:
                self.children[(s.parent_id, s.name)] = s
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

    # -- calls ---------------------------------------------------------------

    def _resolve_call(self, ref: RefRow) -> None:
        targets, outcome = self._call_targets(ref)
        self._outcomes[f"calls.{outcome}"] += 1
        for target in targets:
            self._add("calls", ref.scope_id, target.id, ref.line, outcome)

    def _call_targets(self, ref: RefRow) -> tuple[list[SymbolRow], str]:
        scope = self.by_id[ref.scope_id]
        if ref.kind == "decorator":
            # decorators are looked up from outside the thing they decorate
            scope = self.by_id.get(scope.parent_id, scope)

        parts = ref.expr.split(".")
        root, name = parts[0], parts[-1]

        if root == "?":
            return self._by_method_name(name)

        if root in ("self", "cls"):
            cls = self._enclosing_class(scope)
            if cls is None or len(parts) > 2:
                return self._by_method_name(name)
            if len(parts) == 1:
                # cls(...) builds an instance of the class we're in
                return ([cls], "medium") if root == "cls" else ([], "unresolved")
            found = self._member(cls, name)
            if found:
                return [found[0]], "medium" if found[1] else "high"
            if self._inherits_from_outside(cls):
                # self.assertEqual() in a TestCase: it lives in the parent we
                # can't see, so don't go guessing by name
                return [], "external"
            # not on the class or any base: probably a hook that subclasses
            # provide, or an attribute holding a callable
            return self._by_method_name(name)

        if root == "super()":
            cls = self._enclosing_class(scope)
            if cls is None or len(parts) != 2:
                return [], "unresolved"
            for base in self._mro(cls)[1:]:
                method = self.children.get((base.id, name))
                if method:
                    return [method], "high"
            # the parent that defines it isn't in this repo
            return [], "external"

        if ref.receiver_type:
            receiver = self._resolve_expr(scope, ref.receiver_type)
            if receiver is EXTERNAL:
                return [], "external"
            if isinstance(receiver, SymbolRow) and receiver.kind == "class":
                target = self._walk(receiver, parts[1:], receiver.file_id, 0)
                if isinstance(target, SymbolRow):
                    return [target], "medium"
                outside = self._inherits_from_outside(receiver)
                return [], "external" if outside else "unresolved"
            # a factory function or something we couldn't place, so all that's
            # left is the method name
            return self._by_method_name(name)

        target = self._resolve_expr(scope, ref.expr)
        if target is EXTERNAL:
            return [], "external"
        if isinstance(target, SymbolRow):
            if target.kind == "module":
                return [], "unresolved"
            return [target], "high"
        if len(parts) == 1:
            return [], "unresolved"
        return self._by_method_name(name)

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
        parts = expr.split(".")
        root = self._lookup(scope, parts[0])
        if not isinstance(root, SymbolRow):
            return root
        return self._walk(root, parts[1:], scope.file_id, 0)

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
        current = start
        for i, part in enumerate(rest):
            if current.kind == "module":
                child = self.children.get((current.id, part))
                if child:
                    current = child
                    continue
                # re-export: the module imported this name from somewhere else
                bound = self.bindings.get(current.id, {}).get(part)
                if bound is not None:
                    onward = ".".join([bound, *rest[i + 1 :]])
                    return self._resolve_dotted(onward, current.file_id, hops + 1)
                submodule = self._module(f"{current.qualified_name}.{part}", from_file)
                if submodule:
                    current = submodule
                    continue
                for module in self.stars.get(current.id, ()):
                    onward = ".".join([module, *rest[i:]])
                    target = self._resolve_dotted(onward, current.file_id, hops + 1)
                    if isinstance(target, SymbolRow):
                        return target
                return None
            if current.kind == "class":
                found = self._member(current, part)
                if not found:
                    return None
                current = found[0]
                continue
            # attribute of a function
            return None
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
        self._edges.add(Edge(kind, src, dst, line, confidence))
