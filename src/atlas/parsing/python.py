"""Pull symbols, imports and call sites out of a Python file with tree-sitter.

The interesting part is deciding what to record for a call. `foo()` and
`pkg.mod.foo()` are kept as written and resolved later through imports. For
`x.foo()` it depends on what `x` is:

  - self / cls / super()   kept, the resolver looks at the enclosing class
  - a local we know the type of (annotation, or `x = Thing()`)
                           kept, with the type next to it
  - any other local        becomes `?.foo`, only the method name is usable
  - a call to a local      dropped, there is nothing to resolve
"""

import inspect
import re
from dataclasses import dataclass, field

import tree_sitter_python
from tree_sitter import Language, Node, Parser

from atlas.parsing.model import ImportDef, ParsedFile, RefDef, SymbolDef

_LANGUAGE = Language(tree_sitter_python.language())
_PARSER = Parser(_LANGUAGE)

_DEFINITIONS = {"function_definition", "class_definition", "decorated_definition"}

# annotations that wrap the type we actually care about
_TYPE_WRAPPERS = {"Optional", "Annotated", "Final", "ClassVar", "Required", "NotRequired"}

_LITERALS = {
    "string",
    "concatenated_string",
    "integer",
    "float",
    "list",
    "dictionary",
    "set",
    "tuple",
    "list_comprehension",
    "dictionary_comprehension",
    "set_comprehension",
    "generator_expression",
}

_DOTTED = re.compile(r"^[A-Za-z_]\w*(\.[A-Za-z_]\w*)*$")

_SELF_NAMES = {"self", "cls"}


@dataclass(slots=True)
class _Scope:
    index: int
    kind: str
    qualified_name: str
    parent: "_Scope | None"
    # plain variables: params and assigned names, with a type when we could tell
    variables: dict[str, str | None] = field(default_factory=dict)
    # names bound by def, class or import. the resolver knows about these
    bound: set[str] = field(default_factory=set)


def parse_python(source: bytes, module: str, is_package: bool = False) -> ParsedFile:
    tree = _PARSER.parse(source)
    return _Extractor(source, module, is_package).run(tree.root_node)


class _Extractor:
    def __init__(self, source: bytes, module: str, is_package: bool) -> None:
        self.source = source
        self.module = module
        self.is_package = is_package
        self.out = ParsedFile(module=module)

    def run(self, root: Node) -> ParsedFile:
        src = self.source
        lines = src.count(b"\n") + (1 if src and not src.endswith(b"\n") else 0)
        self.out.line_count = lines
        self.out.has_errors = root.has_error
        self.out.symbols.append(
            SymbolDef(
                kind="module",
                name=self.module.rsplit(".", 1)[-1],
                qualified_name=self.module,
                parent=None,
                start_line=1,
                end_line=max(lines, 1),
                docstring=self._docstring(root),
            )
        )
        self._body(root, _Scope(0, "module", self.module, None))
        return self.out

    # -- scopes ------------------------------------------------------------

    def _body(self, body: Node, scope: _Scope) -> None:
        """Walk one scope without going into nested defs, then handle those."""
        calls: list[Node] = []
        nested: list[Node] = []
        not_local: set[str] = set()

        stack = list(reversed(body.children))
        while stack:
            node = stack.pop()
            kind = node.type
            if kind in _DEFINITIONS:
                nested.append(node)
                continue
            if kind == "comment" or kind == "future_import_statement":
                continue
            if kind == "import_statement":
                self._import(node, scope)
                continue
            if kind == "import_from_statement":
                self._import_from(node, scope)
                continue

            if kind == "call":
                calls.append(node)
            elif kind == "assignment":
                self._assignment(node, scope)
            elif kind in ("augmented_assignment", "for_statement", "for_in_clause"):
                self._bind_targets(node.child_by_field_name("left"), scope)
            elif kind == "as_pattern":
                self._as_pattern(node, scope)
            elif kind == "named_expression":
                self._bind_targets(node.child_by_field_name("name"), scope)
            elif kind == "lambda_parameters":
                self._bind_params(node, scope)
            elif kind in ("global_statement", "nonlocal_statement"):
                not_local.update(self._text(c) for c in node.named_children)

            stack.extend(reversed(node.children))

        for node in nested:
            scope.bound.add(self._text(_definition_of(node).child_by_field_name("name")))
        for name in not_local | scope.bound:
            scope.variables.pop(name, None)

        # only now do we know every variable in this scope, including ones
        # assigned after the call that uses them
        for call in calls:
            self._call(call, scope.index, scope)
        for node in nested:
            self._definition(node, scope)

    def _definition(self, outer: Node, parent: _Scope) -> None:
        node = _definition_of(outer)
        name = self._text(node.child_by_field_name("name"))
        body = node.child_by_field_name("body")
        is_class = node.type == "class_definition"
        kind = "class" if is_class else ("method" if parent.kind == "class" else "function")

        index = len(self.out.symbols)
        qualified_name = f"{parent.qualified_name}.{name}"
        self.out.symbols.append(
            SymbolDef(
                kind=kind,
                name=name,
                qualified_name=qualified_name,
                parent=parent.index,
                start_line=outer.start_point[0] + 1,
                end_line=outer.end_point[0] + 1,
                signature=self._signature(node, body),
                docstring=self._docstring(body),
            )
        )
        scope = _Scope(index, kind, qualified_name, parent)

        # decorators, base classes and defaults run in the enclosing scope, but
        # the dependency belongs to the thing being defined
        if outer is not node:
            for decorator in outer.children:
                if decorator.type == "decorator":
                    self._decorator(decorator, index, parent)

        if is_class:
            bases = node.child_by_field_name("superclasses")
            if bases is not None:
                self._bases(bases, index, parent)
        else:
            params = node.child_by_field_name("parameters")
            if params is not None:
                self._bind_params(params, scope)
                self._calls_within(params, index, parent)

        if body is not None:
            self._body(body, scope)

    def _decorator(self, decorator: Node, owner: int, lookup: _Scope) -> None:
        if not decorator.named_children:
            return
        expr = decorator.named_children[0]
        # `@retry(times=3)`: the thing being applied is the callee
        target = expr.child_by_field_name("function") if expr.type == "call" else expr
        dotted = self._dotted(target) if target is not None else None
        if dotted:
            ref = self._classify(dotted, lookup)
            if ref:
                self.out.refs.append(
                    RefDef("decorator", owner, ref[0], target.start_point[0] + 1, ref[1])
                )
        if expr.type == "call":
            args = expr.child_by_field_name("arguments")
            if args is not None:
                self._calls_within(args, owner, lookup)

    def _bases(self, bases: Node, owner: int, lookup: _Scope) -> None:
        for arg in bases.named_children:
            if arg.type == "keyword_argument":
                self._calls_within(arg, owner, lookup)
                continue
            # Generic[T] and friends: the base is the thing being subscripted
            base = arg.child_by_field_name("value") if arg.type == "subscript" else arg
            dotted = self._dotted(base) if base is not None else None
            if dotted:
                self.out.refs.append(RefDef("inherit", owner, dotted, arg.start_point[0] + 1))
            else:
                self._calls_within(arg, owner, lookup)

    def _calls_within(self, node: Node, owner: int, lookup: _Scope) -> None:
        stack = [node]
        while stack:
            current = stack.pop()
            if current.type == "call":
                self._call(current, owner, lookup)
            stack.extend(reversed(current.children))

    # -- variables ---------------------------------------------------------

    def _bind(self, name: str, scope: _Scope, type_: str | None = None) -> None:
        if name in _SELF_NAMES:
            return
        if name in scope.variables and scope.variables[name] != type_:
            # assigned more than once with different things, stop guessing
            scope.variables[name] = None
        else:
            scope.variables[name] = type_

    def _bind_targets(self, node: Node | None, scope: _Scope) -> None:
        if node is None:
            return
        if node.type == "identifier":
            self._bind(self._text(node), scope)
        elif node.type not in ("attribute", "subscript"):
            # tuple / list patterns, starred names, parenthesised targets
            for child in node.named_children:
                self._bind_targets(child, scope)

    def _bind_params(self, params: Node, scope: _Scope) -> None:
        for param in params.named_children:
            kind = param.type
            if kind == "identifier":
                self._bind(self._text(param), scope)
            elif kind in ("default_parameter", "typed_default_parameter"):
                name = param.child_by_field_name("name")
                if name is not None and name.type == "identifier":
                    type_ = self._annotation(param.child_by_field_name("type"))
                    self._bind(self._text(name), scope, type_)
            elif kind == "typed_parameter":
                first = param.named_children[0] if param.named_children else None
                if first is not None and first.type == "identifier":
                    type_ = self._annotation(param.child_by_field_name("type"))
                    self._bind(self._text(first), scope, type_)
                else:
                    # *args: int is a tuple of ints, not an int
                    self._bind_targets(first, scope)
            elif kind in ("list_splat_pattern", "dictionary_splat_pattern"):
                self._bind_targets(param, scope)

    def _as_pattern(self, node: Node, scope: _Scope) -> None:
        alias = node.child_by_field_name("alias")
        if alias is None:
            return
        target = alias.named_children[0] if alias.named_child_count == 1 else None
        if target is None or target.type != "identifier":
            self._bind_targets(alias, scope)
            return

        value = node.named_children[0]
        parent = node.parent.type if node.parent is not None else ""
        type_ = None
        if parent == "with_item":
            # with Client() as c: nearly always hands back the object itself
            type_ = self._constructed_type(value)
        elif parent.startswith("except") and value.type in ("identifier", "attribute"):
            type_ = self._dotted(value)
        self._bind(self._text(target), scope, type_)

    def _constructed_type(self, value: Node | None) -> str | None:
        """For `Thing(...)`, the name that was called.

        Whether Thing is really a class gets checked at resolve time, here we
        just remember it.
        """
        if value is None or value.type != "call":
            return None
        callee = value.child_by_field_name("function")
        dotted = self._dotted(callee) if callee is not None else None
        if dotted and dotted.split(".")[0] not in _SELF_NAMES | {"super()"}:
            return dotted
        return None

    def _assignment(self, node: Node, scope: _Scope) -> None:
        left = node.child_by_field_name("left")
        if left is None:
            return
        if left.type != "identifier":
            self._bind_targets(left, scope)
            return

        type_ = None
        annotation = node.child_by_field_name("type")
        right = node.child_by_field_name("right")
        if annotation is not None:
            type_ = self._annotation(annotation)
        else:
            type_ = self._constructed_type(right)
        self._bind(self._text(left), scope, type_)

    def _annotation(self, node: Node | None) -> str | None:
        if node is None:
            return None
        if node.type == "type":
            return self._annotation(node.named_children[0]) if node.named_children else None
        if node.type in ("identifier", "attribute"):
            return self._dotted(node)
        if node.type == "string":
            # forward reference: x: "Client"
            text = "".join(self._text(c) for c in node.children if c.type == "string_content")
            return text if _DOTTED.match(text) else None
        if node.type in ("binary_operator", "union_type"):
            # X | None
            options = [c for c in node.named_children if c.type != "none"]
            return self._annotation(options[0]) if len(options) == 1 else None
        if node.type in ("generic_type", "subscript"):
            children = node.named_children
            if not children:
                return None
            base = self._dotted(children[0])
            if base and base.rsplit(".", 1)[-1] in _TYPE_WRAPPERS and len(children) > 1:
                inner = children[1]
                if inner.type == "type_parameter" and inner.named_children:
                    inner = inner.named_children[0]
                return self._annotation(inner)
            return base
        return None

    def _lookup_variable(self, name: str, scope: _Scope) -> tuple[bool, str | None]:
        current: _Scope | None = scope
        innermost = True
        while current is not None:
            # names in a class body aren't visible from inside its methods
            if innermost or current.kind != "class":
                if name in current.bound:
                    return False, None
                if name in current.variables:
                    return True, current.variables[name]
            innermost = False
            current = current.parent
        return False, None

    # -- references --------------------------------------------------------

    def _call(self, call: Node, owner: int, lookup: _Scope) -> None:
        callee = call.child_by_field_name("function")
        if callee is None:
            return
        if callee.type == "identifier":
            expr = self._text(callee)
            if expr == "super":
                # super().method() is recorded through the outer call
                return
            line = callee.start_point[0] + 1
        elif callee.type == "attribute":
            attr = callee.child_by_field_name("attribute")
            receiver = callee.child_by_field_name("object")
            if attr is None or receiver is None or receiver.type in _LITERALS:
                # ", ".join(...) and the like are builtin methods
                return
            # receivers like foo().bar() or items[0].bar() can't be named
            expr = self._dotted(callee) or f"?.{self._text(attr)}"
            line = attr.start_point[0] + 1
        else:
            return

        ref = self._classify(expr, lookup)
        if ref:
            self.out.refs.append(RefDef("call", owner, ref[0], line, ref[1]))

    def _classify(self, expr: str, lookup: _Scope) -> tuple[str, str | None] | None:
        root, _, rest = expr.partition(".")
        if root in _SELF_NAMES or root in ("?", "super()"):
            return expr, None
        is_variable, type_ = self._lookup_variable(root, lookup)
        if not is_variable:
            return expr, None
        if not rest:
            return None
        if type_:
            return expr, type_
        return f"?.{expr.rsplit('.', 1)[-1]}", None

    def _dotted(self, node: Node) -> str | None:
        if node.type == "identifier":
            return self._text(node)
        if node.type == "attribute":
            obj = node.child_by_field_name("object")
            attr = node.child_by_field_name("attribute")
            if obj is None or attr is None:
                return None
            left = self._dotted(obj)
            return f"{left}.{self._text(attr)}" if left else None
        if node.type == "call":
            callee = node.child_by_field_name("function")
            if callee is not None and callee.type == "identifier" and callee.text == b"super":
                return "super()"
        return None

    # -- imports -----------------------------------------------------------

    def _import(self, node: Node, scope: _Scope) -> None:
        line = node.start_point[0] + 1
        for item in node.children_by_field_name("name"):
            module, alias = self._name_and_alias(item)
            imp = ImportDef(scope.index, module, None, alias, line)
            self.out.imports.append(imp)
            scope.bound.add(imp.bound_name)

    def _import_from(self, node: Node, scope: _Scope) -> None:
        line = node.start_point[0] + 1
        source = node.child_by_field_name("module_name")
        if source is None:
            return
        if source.type == "relative_import":
            level, rest = 0, ""
            for child in source.children:
                if child.type == "import_prefix":
                    level = len(self._text(child))
                elif child.type == "dotted_name":
                    rest = self._text(child)
            base = self._relative_base(level)
            if base is None:
                return
            module = ".".join(part for part in (base, rest) if part)
        else:
            module = self._text(source)

        if any(child.type == "wildcard_import" for child in node.children):
            self.out.imports.append(ImportDef(scope.index, module, None, None, line, is_star=True))
            return
        for item in node.children_by_field_name("name"):
            name, alias = self._name_and_alias(item)
            imp = ImportDef(scope.index, module, name, alias, line)
            self.out.imports.append(imp)
            scope.bound.add(imp.bound_name)

    def _name_and_alias(self, item: Node) -> tuple[str, str | None]:
        if item.type == "aliased_import":
            name = item.child_by_field_name("name")
            alias = item.child_by_field_name("alias")
            return self._text(name), self._text(alias)
        return self._text(item), None

    def _relative_base(self, level: int) -> str | None:
        """Package that `from .` (or `..`, `...`) points at from this module."""
        package = self.module if self.is_package else self.module.rpartition(".")[0]
        parts = package.split(".") if package else []
        up = level - 1
        if up > len(parts):
            return None
        return ".".join(parts[: len(parts) - up])

    # -- text --------------------------------------------------------------

    def _text(self, node: Node) -> str:
        return self.source[node.start_byte : node.end_byte].decode("utf-8", "replace")

    def _signature(self, node: Node, body: Node | None) -> str:
        end = node.end_byte
        if body is not None:
            end = body.start_byte
            # cut at the colon so a trailing comment doesn't end up in the signature
            for child in node.children:
                if child.type == ":" and child.start_byte < body.start_byte:
                    end = child.start_byte
        text = self.source[node.start_byte : end].decode("utf-8", "replace")
        return " ".join(text.split())

    def _docstring(self, body: Node | None) -> str | None:
        if body is None:
            return None
        first = next((c for c in body.named_children if c.type != "comment"), None)
        if first is None or first.type != "expression_statement" or not first.named_children:
            return None
        string = first.named_children[0]
        if string.type != "string":
            return None
        if any(c.type == "interpolation" for c in string.children):
            return None
        text = "".join(self._text(c) for c in string.children if c.type == "string_content")
        return inspect.cleandoc(text) or None


def _definition_of(node: Node) -> Node:
    if node.type == "decorated_definition":
        return node.child_by_field_name("definition")
    return node
