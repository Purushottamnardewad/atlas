"""Pull symbols, imports and references out of a Python file with tree-sitter.

Three kinds of reference are recorded, all as the text that was written:

  call       `foo()`, `pkg.mod.foo()`, `self.bar()`
  use        a name that is read without being called: a type annotation, a
             callback passed along, a property being read
  inherit    a base class

plus two kinds of fact the resolver uses to work out what type a value has:

  attr       `self.session = Session()` in a method, or `session: Session` in
             the class body: the attribute `session` holds a Session
  returns    a function's return annotation, or what all of its return
             statements construct when there is no annotation

What gets kept for `x.foo` depends on what `x` is:

  - self / cls / super()   kept, the resolver looks at the enclosing class
  - a variable whose type is visible (annotation, or `x = Thing()`)
                           kept, with the type next to it
  - any other variable     a call becomes `?.foo`, where only the method name
                           is usable. a use is dropped
  - a call to a variable   dropped, there is nothing to resolve

A call in the middle of a chain is written with `()`: `self.pool().get` is the
attribute `get` of whatever `self.pool()` returns.
"""

import builtins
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

_BUILTIN_NAMES = frozenset(dir(builtins))

# assignment-like nodes whose `left` side is written to, not read
_STORES = {"assignment", "augmented_assignment", "for_statement", "for_in_clause"}

# what is inside one of these may not run
_CONDITIONAL = {
    "if_statement",
    "try_statement",
    "match_statement",
    "for_statement",
    "while_statement",
}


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
    # the last import of each name: its line, and whether it may not run
    imported: dict[str, tuple[int, bool]] = field(default_factory=dict)
    declares_return: bool = False


@dataclass(slots=True)
class _Scan:
    """What one pass over some code found, before any of it is interpreted."""

    calls: list[Node] = field(default_factory=list)
    uses: list[tuple[str, int]] = field(default_factory=list)  # dotted text, line
    nested: list[Node] = field(default_factory=list)
    attribute_stores: list[Node] = field(default_factory=list)
    returns: list[Node] = field(default_factory=list)
    not_local: set[str] = field(default_factory=set)


def _may_not_run(node: Node) -> bool:
    """Whether a statement sits in an `if`, a `try` or a loop of its own scope."""
    parent = node.parent
    while parent is not None and parent.type not in _DEFINITIONS:
        if parent.type in _CONDITIONAL:
            return True
        parent = parent.parent
    return False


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
        found = self._scan(body.children, scope)

        for node in found.nested:
            scope.bound.add(self._text(_definition_of(node).child_by_field_name("name")))
        for name in found.not_local | scope.bound:
            scope.variables.pop(name, None)

        # only now do we know every variable in this scope, including ones
        # assigned after the line that uses them
        self._emit(found, scope.index, scope)
        for node in found.attribute_stores:
            self._attribute_store(node, scope)
        if scope.kind == "class":
            line = self.out.symbols[scope.index].start_line
            for name, type_ in scope.variables.items():
                if type_:
                    self.out.refs.append(RefDef("attr", scope.index, name, line, type_))
        elif scope.kind != "module" and not scope.declares_return:
            self._infer_return(found.returns, scope)
        self._import_or_definition(found.nested, scope)

        for node in found.nested:
            self._definition(node, scope)

    def _scan(self, roots: list[Node], scope: _Scope | None) -> _Scan:
        """Collect calls, uses and nested definitions under some nodes.

        With a scope, names that get assigned are recorded on it as variables.
        Without one (decorators, defaults, base classes: code that runs in a
        scope that has already been walked) nothing is bound.
        """
        found = _Scan()
        stack = list(reversed(roots))
        while stack:
            node = stack.pop()
            kind = node.type
            if kind in _DEFINITIONS:
                found.nested.append(node)
                continue
            if kind == "comment" or kind == "future_import_statement":
                continue
            if kind == "import_statement":
                if scope is not None:
                    self._import(node, scope)
                continue
            if kind == "import_from_statement":
                if scope is not None:
                    self._import_from(node, scope)
                continue

            if kind == "identifier":
                found.uses.append((self._text(node), node.start_point[0] + 1))
                continue
            if kind == "attribute":
                dotted = self._dotted(node)
                if dotted:
                    attr = node.child_by_field_name("attribute")
                    found.uses.append((dotted, attr.start_point[0] + 1))
                self._push_chain_base(node, stack)
                continue
            if kind == "call":
                found.calls.append(node)
                args = node.child_by_field_name("arguments")
                if args is not None:
                    stack.append(args)
                callee = node.child_by_field_name("function")
                if callee is not None:
                    self._push_chain_base(callee, stack)
                continue
            if kind == "keyword_argument":
                value = node.child_by_field_name("value")
                if value is not None:
                    stack.append(value)
                continue
            if kind in ("parameters", "lambda_parameters"):
                if scope is not None and kind == "lambda_parameters":
                    self._bind_params(node, scope)
                self._push_param_reads(node, stack)
                continue
            if kind in ("global_statement", "nonlocal_statement"):
                found.not_local.update(self._text(c) for c in node.named_children)
                continue
            if kind == "type":
                # x: "Client" is a use of Client even though it is written as a string
                inner = node.named_children[0] if node.named_children else None
                if inner is not None and inner.type == "string":
                    text = self._annotation(inner)
                    if text:
                        found.uses.append((text, inner.start_point[0] + 1))
                    continue

            if kind in _STORES:
                left = node.child_by_field_name("left")
                if kind == "assignment":
                    if scope is not None:
                        self._assignment(node, scope)
                    if left is not None and left.type == "attribute":
                        found.attribute_stores.append(node)
                elif scope is not None:
                    self._bind_targets(left, scope)
                if left is not None and left.type == "attribute":
                    # assigning to obj.value runs the property's setter if there is
                    # one, so it depends on that name as much as reading it does
                    dotted = self._dotted(left)
                    if dotted:
                        found.uses.append((dotted, left.start_point[0] + 1))
                for child in reversed(node.children):
                    if left is not None and _same(child, left):
                        self._push_target_reads(child, stack)
                    else:
                        stack.append(child)
                continue
            if kind == "named_expression":
                if scope is not None:
                    self._bind_targets(node.child_by_field_name("name"), scope)
                value = node.child_by_field_name("value")
                if value is not None:
                    stack.append(value)
                continue
            if kind == "as_pattern":
                if scope is not None:
                    self._as_pattern(node, scope)
                alias = node.child_by_field_name("alias")
                for child in reversed(node.children):
                    if alias is None or not _same(child, alias):
                        stack.append(child)
                continue
            if kind == "return_statement":
                found.returns.append(node)

            stack.extend(reversed(node.children))
        return found

    def _push_chain_base(self, node: Node, stack: list[Node]) -> None:
        """Queue whatever an attribute chain hangs off, unless it is a plain name.

        For `make(arg).config.load` that is the call `make(arg)`, which still has
        to be recorded and have its arguments walked.
        """
        while node.type == "attribute":
            obj = node.child_by_field_name("object")
            if obj is None:
                return
            node = obj
        if node.type != "identifier":
            stack.append(node)

    def _push_target_reads(self, target: Node, stack: list[Node]) -> None:
        """The parts of an assignment target that are read: `a.b` in `a.b.c = 1`."""
        if target.type == "identifier":
            return
        if target.type == "attribute":
            obj = target.child_by_field_name("object")
            if obj is not None:
                stack.append(obj)
        elif target.type == "subscript":
            stack.extend(reversed(target.children))
        else:
            for child in reversed(target.named_children):
                self._push_target_reads(child, stack)

    def _push_param_reads(self, params: Node, stack: list[Node]) -> None:
        """Annotations and default values. The parameter names are not reads."""
        for param in reversed(params.named_children):
            for name in ("value", "type"):
                part = param.child_by_field_name(name)
                if part is not None:
                    stack.append(part)

    def _emit(self, found: _Scan, owner: int, lookup: _Scope) -> None:
        for call in found.calls:
            self._call(call, owner, lookup)
        seen: set[tuple[str, str | None]] = set()
        for expr, line in found.uses:
            ref = self._classify_use(expr, lookup)
            # one reference per name per symbol is enough to know it depends on it
            if ref and ref not in seen:
                seen.add(ref)
                self.out.refs.append(RefDef("use", owner, ref[0], line, ref[1]))

    def _refs_within(self, node: Node, owner: int, lookup: _Scope) -> None:
        self._emit(self._scan([node], None), owner, lookup)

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

        # decorators, base classes, defaults and annotations run in the enclosing
        # scope, but the dependency belongs to the thing being defined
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
                self._refs_within(params, index, parent)
            returns = node.child_by_field_name("return_type")
            if returns is not None:
                self._refs_within(returns, index, parent)
                type_ = self._annotation(returns)
                # an annotation we can't use still means: don't guess from the body
                scope.declares_return = True
                if type_:
                    line = returns.start_point[0] + 1
                    self.out.refs.append(RefDef("returns", index, type_, line))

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
                self._refs_within(args, owner, lookup)

    def _bases(self, bases: Node, owner: int, lookup: _Scope) -> None:
        for arg in bases.named_children:
            if arg.type == "keyword_argument":
                self._refs_within(arg, owner, lookup)
                continue
            # Generic[T] and friends: the base is the thing being subscripted
            base = arg.child_by_field_name("value") if arg.type == "subscript" else arg
            dotted = self._dotted(base) if base is not None else None
            if dotted:
                self.out.refs.append(RefDef("inherit", owner, dotted, arg.start_point[0] + 1))
                for index in arg.children_by_field_name("subscript"):
                    self._refs_within(index, owner, lookup)
            else:
                self._refs_within(arg, owner, lookup)

    def _attribute_store(self, node: Node, scope: _Scope) -> None:
        """`self.x = ...` tells us what type the attribute x holds, sometimes."""
        left = node.child_by_field_name("left")
        parts = (self._dotted(left) or "").split(".")
        if len(parts) != 2 or parts[0] != "self":
            return
        annotation = node.child_by_field_name("type")
        right = node.child_by_field_name("right")
        if annotation is not None:
            type_ = self._annotation(annotation)
        elif right is not None and right.type == "identifier":
            # self.client = client, where the parameter says what it is
            _, type_ = self._lookup_variable(self._text(right), scope)
        else:
            type_ = self._constructed_type(right)
        if type_:
            self.out.refs.append(
                RefDef("attr", scope.index, parts[1], left.start_point[0] + 1, type_)
            )

    def _infer_return(self, returns: list[Node], scope: _Scope) -> None:
        """No annotation: if every `return` builds the same thing, that is the type."""
        types: set[str] = set()
        for node in returns:
            value = node.named_children[0] if node.named_children else None
            if value is None or value.type == "none":
                # "nothing found" on one path doesn't change what the others return
                continue
            if value.type == "identifier":
                name = self._text(value)
                # `return self` is the builder pattern, and common enough to matter
                type_ = name if name == "self" else self._lookup_variable(name, scope)[1]
            else:
                type_ = self._constructed_type(value)
            if not type_:
                return
            types.add(type_)
        if len(types) == 1:
            line = returns[0].start_point[0] + 1
            self.out.refs.append(RefDef("returns", scope.index, types.pop(), line))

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

        Whether Thing is a class, or a function whose return type is known,
        gets worked out at resolve time. Here we just remember it.
        """
        if value is None or value.type != "call":
            return None
        callee = value.child_by_field_name("function")
        return self._dotted(callee) if callee is not None else None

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
        is_variable, type_ = self._lookup_variable(root.removesuffix("()"), lookup)
        if not is_variable:
            return expr, None
        if not rest:
            return None
        if type_ and not root.endswith("()"):
            return expr, type_
        return f"?.{expr.rsplit('.', 1)[-1]}", None

    def _classify_use(self, expr: str, lookup: _Scope) -> tuple[str, str | None] | None:
        root, _, rest = expr.partition(".")
        if root in _SELF_NAMES or root == "super()":
            return (expr, None) if rest else None
        name = root.removesuffix("()")
        is_variable, type_ = self._lookup_variable(name, lookup)
        if is_variable:
            if rest and type_ and root == name:
                return expr, type_
            # nothing can be said about an attribute of an untyped variable
            return None
        if not rest and name in _BUILTIN_NAMES and not self._is_bound(name, lookup):
            # str, len, ValueError: by far the most common names and never ours
            return None
        return expr, None

    def _is_bound(self, name: str, scope: _Scope) -> bool:
        current: _Scope | None = scope
        innermost = True
        while current is not None:
            if (innermost or current.kind != "class") and name in current.bound:
                return True
            innermost = False
            current = current.parent
        return False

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
            if callee is None:
                return None
            if callee.type == "identifier" and callee.text == b"super":
                return "super()"
            inner = self._dotted(callee)
            return f"{inner}()" if inner else None
        return None

    # -- imports -----------------------------------------------------------

    def _import_or_definition(self, definitions: list[Node], scope: _Scope) -> None:
        """Note the names that can be either an import or a definition made here.

        `try: from ._fast import parse`, then `except ImportError: def parse()`.
        It depends on the later of the two. One that always runs replaces the
        other for good, as in an import followed by a plain class of that name.
        """
        last: dict[str, tuple[int, bool]] = {}
        for node in definitions:
            name = self._text(_definition_of(node).child_by_field_name("name"))
            if name in scope.imported:
                last[name] = (node.start_point[0] + 1, _may_not_run(node))
        for name, defined in last.items():
            line, conditional = max(defined, scope.imported[name])
            if conditional:
                self.out.refs.append(RefDef("either", scope.index, name, line))

    def _import(self, node: Node, scope: _Scope) -> None:
        line = node.start_point[0] + 1
        for item in node.children_by_field_name("name"):
            module, alias = self._name_and_alias(item)
            imp = ImportDef(scope.index, module, None, alias, line)
            self.out.imports.append(imp)
            scope.bound.add(imp.bound_name)
            scope.imported[imp.bound_name] = (line, _may_not_run(node))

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
            scope.imported[imp.bound_name] = (line, _may_not_run(node))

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


def _same(a: Node, b: Node) -> bool:
    return a.start_byte == b.start_byte and a.end_byte == b.end_byte and a.type == b.type


def _definition_of(node: Node) -> Node:
    if node.type == "decorated_definition":
        return node.child_by_field_name("definition")
    return node
