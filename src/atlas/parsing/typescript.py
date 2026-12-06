"""Pull symbols, imports and references out of TypeScript and TSX with tree-sitter.

What comes out is written the way the Python parser writes it, so the same
resolver works on both:

  this.save()           self.save
  super.save()          super().save
  new Client()          a call to Client
  <Button />            a call to Button
  extends, implements   inherit
  x: Client             the variable x holds a Client

Symbols are functions, classes and their methods, interfaces and theirs,
type aliases and enums. A `const` counts as a function when what it is
assigned is one: an arrow function, a function expression, or one of those
wrapped in memo(), forwardRef() and the like.

Scoping is simpler than the language's. A variable belongs to the nearest
named function, not to its block, and a callback written inline is part of
the function it sits in. That is enough to tell a local variable from a name
the rest of the repository can see, which is all the scoping is used for.

Modules are named after their path: `src/store/index.ts` is `src.store`, and
`src/store/cache.test.ts` is `src.store.cache_test`. A relative import is
worked out to the same kind of name here. Anything else (`react`, `@/lib/x`)
is kept as written behind EXTERNAL_PREFIX, and the indexer swaps in a module
name for the ones a tsconfig or a workspace maps into the repository.
"""

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

import tree_sitter_typescript
from tree_sitter import Language, Node, Parser

from atlas.parsing.model import ImportDef, ParsedFile, RefDef, SymbolDef
from atlas.parsing.names import JS_GLOBALS

_TS = Parser(Language(tree_sitter_typescript.language_typescript()))
_TSX = Parser(Language(tree_sitter_typescript.language_tsx()))

# how an import that does not start with a dot is stored
EXTERNAL_PREFIX = "npm:"

SUFFIXES = (".ts", ".tsx", ".mts", ".cts")
# `./client.js` in a TypeScript file means client.ts
_CODE_SUFFIXES = (".d.ts", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
_ASSET = re.compile(
    r"\.(css|scss|sass|less|json|svg|png|jpe?g|gif|webp|ico|woff2?|ttf|md|mdx|html|txt|"
    r"graphql|gql|wasm|vue|svelte|ya?ml)(\?.*)?$"
)

_FUNCTIONS = {"function_declaration", "generator_function_declaration", "function_signature"}
_CLASSES = {"class_declaration", "abstract_class_declaration", "class"}
_DECLARATIONS = _FUNCTIONS | {
    "class_declaration",
    "abstract_class_declaration",
    "interface_declaration",
    "type_alias_declaration",
    "enum_declaration",
}
_FUNCTION_VALUES = {"arrow_function", "function_expression", "generator_function"}
_METHODS = {"method_definition", "method_signature", "abstract_method_signature"}
# function-shaped things that are not symbols when met in the middle of other code
_INLINE = (
    _FUNCTION_VALUES
    | _METHODS
    | {"function_type", "constructor_type", "call_signature", "construct_signature"}
)

# const Button = memo((props) => ...) defines Button just as much as a plain
# arrow function would
_WRAPPERS = {"memo", "forwardRef", "useCallback", "observer", "debounce", "throttle"}

# Promise<User> is a User by the time anybody calls a method on it
_TYPE_WRAPPERS = {"Promise", "PromiseLike", "Awaited", "Readonly", "Required", "NonNullable"}

_LITERALS = {"string", "template_string", "number", "regex", "array", "object", "true", "false"}
_NOTHING = {"null", "undefined"}
_UNWRAP = {"non_null_expression", "parenthesized_expression"}

_SKIP = {
    "comment",
    "string",
    "number",
    "regex",
    "predefined_type",
    "literal_type",
    "property_identifier",
    "private_property_identifier",
    "statement_identifier",
    "jsx_closing_element",
    "jsx_text",
    "jsx_namespace_name",
    "this_type",
    "accessibility_modifier",
    "override_modifier",
    "this",
    "super",
}

_DOTTED = re.compile(r"^[A-Za-z_$][\w$]*(\.[A-Za-z_$#][\w$]*)*$")
_MAX_SIGNATURE = 300


def module_part(segment: str) -> str:
    """One path segment as one part of a module name. Dots would split it."""
    return segment.replace(".", "_")


def module_for_path(path: str) -> tuple[str, bool]:
    """Module name for a file, and whether it is the index of its folder."""
    parts = list(PurePosixPath(path).parts)
    parts[-1] = _without_suffix(parts[-1])
    parts = [module_part(p) for p in parts]
    if parts[-1] == "index" and len(parts) > 1:
        return ".".join(parts[:-1]), True
    return ".".join(parts), False


def module_for_segments(segments: list[str]) -> str:
    """Module name for a path with no extension, given as its parts."""
    parts = [module_part(p) for p in segments]
    if len(parts) > 1 and parts[-1] == "index":
        parts.pop()
    return ".".join(parts) or "index"


def _without_suffix(filename: str) -> str:
    for suffix in _CODE_SUFFIXES:
        if filename.endswith(suffix) and len(filename) > len(suffix):
            return filename[: -len(suffix)]
    return filename


def path_segments(path: str) -> list[str]:
    """A path as written in an import, as clean parts with the extension gone."""
    parts = [p for p in path.split("/") if p and p != "."]
    if parts:
        parts[-1] = _without_suffix(parts[-1])
    return parts


@dataclass(slots=True)
class _Scope:
    index: int
    kind: str  # module | class | function. an interface is a class here
    qualified_name: str
    parent: "_Scope | None"
    # params, declared variables and type parameters, with a type when known
    variables: dict[str, str | None] = field(default_factory=dict)
    # names bound by a declaration or an import. the resolver knows about these
    bound: set[str] = field(default_factory=set)
    declares_return: bool = False


@dataclass(slots=True)
class _Def:
    """Something that becomes a symbol, found while scanning a scope."""

    outer: Node  # the whole statement, `export` included
    node: Node  # the declaration, or the declarator for `const f = ...`
    name: str
    # what holds the parameters and body, when that is not `node` itself
    value: Node | None = None
    # memo(...) around the function, for `const X = memo(() => ...)`
    wrapper: Node | None = None


@dataclass(slots=True)
class _Scan:
    """What one pass over some code found, before any of it is interpreted."""

    calls: list[Node] = field(default_factory=list)
    uses: list[tuple[str, int]] = field(default_factory=list)  # dotted text, line
    nested: list[_Def] = field(default_factory=list)
    attribute_stores: list[Node] = field(default_factory=list)
    returns: list[Node | None] = field(default_factory=list)
    # what `export default <expression>` hands out
    defaults: list[Node] = field(default_factory=list)


def parse_typescript(
    source: bytes, module: str, is_package: bool = False, tsx: bool = False
) -> ParsedFile:
    parser = _TSX if tsx else _TS
    tree = parser.parse(source)
    if tree.root_node.has_error:
        repaired = _repair(source, tsx)
        if repaired != source:
            second = parser.parse(repaired)
            if _error_count(second.root_node) < _error_count(tree.root_node):
                source, tree = repaired, second
    return _Extractor(source, module, is_package).run(tree.root_node)


# a line that opens with `<T>(`, or with a lone `<`
_GENERIC_SIGNATURE = re.compile(rb"(?m)^([ \t]*)[ \t](<(?:[A-Za-z_$]|[ \t]*$))")


def _repair(source: bytes, tsx: bool) -> bytes:
    """Rewrite two things the grammar cannot read, without moving a single byte.

    The grammar (0.23) loses its place at a generic call signature that follows
    a member with no semicolon after it:

        interface Get {
          (key: string): string
          <K extends keyof Vars>(key: K): Vars[K]
        }

    and one such interface takes the rest of the file down with it. Putting a
    semicolon in the space before the `<` is enough. It also does not know
    `export type * from`, which for our purposes is `export * from`.

    Only tried on a file that failed to parse, and only kept if it parses better.
    """
    fixed = source.replace(b"export type * ", b"export      * ")
    if not tsx:
        # in a .tsx file a line starting with < is far more likely to be JSX
        fixed = _GENERIC_SIGNATURE.sub(rb"\1;\2", fixed)
    return fixed


def _error_count(root: Node) -> int:
    count = 0
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "ERROR" or node.is_missing:
            count += 1
        elif node.has_error:
            stack.extend(node.children)
    return count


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
            )
        )
        self._body(root.children, _Scope(0, "module", self.module, None))
        return self.out

    # -- scopes ------------------------------------------------------------

    def _body(self, nodes: list[Node], scope: _Scope, implicit_return: bool = False) -> None:
        """Walk one scope without going into nested definitions, then handle those."""
        found = self._scan(nodes, scope)
        if implicit_return and len(nodes) == 1:
            # (x) => new Thing(x) returns what its body is
            found.returns.append(nodes[0])

        for definition in found.nested:
            scope.bound.add(definition.name)
        for name in scope.bound:
            scope.variables.pop(name, None)

        # only now is every variable of this scope known, including the ones
        # declared after the line that uses them
        self._emit(found, scope.index, scope)
        for node in found.attribute_stores:
            self._attribute_store(node, scope)
        for value in found.defaults:
            self._default_export(value, scope)
        if scope.kind == "function" and not scope.declares_return:
            self._infer_return(found.returns, scope)

        for definition in found.nested:
            self._definition(definition, scope)

    def _scan(self, roots: list[Node], scope: _Scope | None) -> _Scan:
        """Collect calls, uses and nested definitions under some nodes.

        With a scope, declared names are recorded on it as variables. Without
        one (decorators, base classes, parameter types: code that belongs to a
        scope that has already been walked) nothing is bound.
        """
        found = _Scan()
        stack = list(reversed(roots))
        while stack:
            node = stack.pop()
            kind = node.type
            if kind in _SKIP:
                continue
            if kind in _DECLARATIONS:
                found.nested.append(_Def(node, node, self._name(node)))
                continue
            if kind == "import_statement":
                if scope is not None:
                    self._import(node, scope)
                continue
            if kind == "export_statement":
                self._export(node, scope, found, stack)
                continue
            if kind in ("lexical_declaration", "variable_declaration"):
                self._declaration(node, node, scope, found, stack)
                continue

            if kind in ("identifier", "shorthand_property_identifier", "type_identifier"):
                found.uses.append((self._text(node), node.start_point[0] + 1))
                continue
            if kind in ("member_expression", "nested_type_identifier"):
                dotted = self._dotted(node)
                if dotted:
                    found.uses.append((dotted, node.end_point[0] + 1))
                self._push_chain_base(node, stack)
                continue
            if kind in ("call_expression", "new_expression"):
                callee = node.child_by_field_name(
                    "function" if kind == "call_expression" else "constructor"
                )
                if callee is not None and callee.type == "import":
                    # import("./page") is an import that happens to be late
                    if scope is not None:
                        self._dynamic_import(node, scope)
                    continue
                found.calls.append(node)
                for name in ("arguments", "type_arguments"):
                    part = node.child_by_field_name(name)
                    if part is not None:
                        stack.append(part)
                if callee is not None:
                    self._push_chain_base(callee, stack)
                continue
            if kind in ("jsx_opening_element", "jsx_self_closing_element"):
                name = node.child_by_field_name("name")
                if name is not None and self._is_component(name):
                    found.calls.append(node)
                stack.extend(reversed(node.children_by_field_name("attribute")))
                continue

            if kind in _INLINE:
                # a callback, a method on an object literal, a function type. it
                # has no name anybody could ask about, so it is read as part of
                # this scope
                self._inline_function(node, scope, found, stack)
                continue
            if kind in ("internal_module", "module"):
                # namespace X { ... }: what is inside is read as if it were not wrapped
                body = node.child_by_field_name("body")
                if body is not None:
                    stack.append(body)
                continue
            if kind == "index_signature":
                # [key: string]: Value. the key is a name for the reader only
                stack.extend(c for c in reversed(node.named_children) if c.type != "identifier")
                continue
            if kind == "class":
                # an anonymous class expression. too rare to model
                continue
            if kind == "assignment_expression":
                left = node.child_by_field_name("left")
                right = node.child_by_field_name("right")
                if left is not None and left.type == "member_expression":
                    found.attribute_stores.append(node)
                    # assigning to obj.value runs a setter if there is one
                    dotted = self._dotted(left)
                    if dotted:
                        found.uses.append((dotted, left.end_point[0] + 1))
                    self._push_chain_base(left, stack)
                elif left is not None and left.type != "identifier":
                    stack.append(left)
                if right is not None:
                    stack.append(right)
                continue
            if kind == "for_in_statement":
                left = node.child_by_field_name("left")
                declares = node.child_by_field_name("kind") is not None
                if left is not None and declares and scope is not None:
                    self._bind_pattern(left, scope)
                for child in reversed(node.children):
                    if left is None or not (declares and _same(child, left)):
                        stack.append(child)
                continue
            if kind == "catch_clause":
                parameter = node.child_by_field_name("parameter")
                if parameter is not None and scope is not None:
                    self._bind_pattern(parameter, scope)
                body = node.child_by_field_name("body")
                if body is not None:
                    stack.append(body)
                continue
            if kind == "type_parameters":
                self._type_parameters(node, scope, stack)
                continue
            if kind == "pair":
                # the key of { key: value } is not a read, unless it is computed
                key = node.child_by_field_name("key")
                value = node.child_by_field_name("value")
                if key is not None and key.type == "computed_property_name":
                    stack.append(key)
                if value is not None:
                    stack.append(value)
                continue
            if kind == "return_statement":
                found.returns.append(node.named_children[0] if node.named_children else None)

            stack.extend(reversed(node.children))
        return found

    def _export(self, node: Node, scope: _Scope | None, found: _Scan, stack: list[Node]) -> None:
        if node.child_by_field_name("source") is not None:
            if scope is not None:
                self._reexport(node, scope)
            return
        declaration = node.child_by_field_name("declaration")
        value = node.child_by_field_name("value")
        if declaration is not None:
            if declaration.type in _DECLARATIONS or declaration.type == "class":
                name = self._name(declaration)
                found.nested.append(_Def(node, declaration, name))
                if _is_default(node) and name != "default" and scope is not None:
                    self._export_as(name, "default", node, scope)
            elif declaration.type in ("lexical_declaration", "variable_declaration"):
                self._declaration(declaration, node, scope, found, stack)
            else:
                stack.append(declaration)
        elif value is not None:
            if value.type in _FUNCTION_VALUES or value.type == "class":
                # export default () => ... has no name of its own
                found.nested.append(_Def(node, value, "default"))
            else:
                found.defaults.append(value)
                stack.append(value)
        else:
            # export { a, b as c }
            for clause in node.named_children:
                if clause.type != "export_clause":
                    continue
                for item in clause.named_children:
                    name = item.child_by_field_name("name")
                    alias = item.child_by_field_name("alias")
                    if name is None:
                        continue
                    found.uses.append((self._text(name), name.start_point[0] + 1))
                    if alias is not None and scope is not None:
                        self._export_as(self._text(name), _unquote(self._text(alias)), item, scope)

    def _declaration(
        self, node: Node, outer: Node, scope: _Scope | None, found: _Scan, stack: list[Node]
    ) -> None:
        """`const a = ..., b = ...`: some of these are functions, the rest variables."""
        declarators = [c for c in node.named_children if c.type == "variable_declarator"]
        for declarator in declarators:
            name = declarator.child_by_field_name("name")
            value = declarator.child_by_field_name("value")
            annotation = declarator.child_by_field_name("type")
            if name is None:
                continue
            if name.type == "identifier" and value is not None:
                function, wrapper = self._function_value(value)
                if function is not None:
                    # a lone declarator takes the whole statement, so `export const`
                    # and the comment above it belong to the symbol
                    whole = outer if len(declarators) == 1 else declarator
                    found.nested.append(
                        _Def(whole, declarator, self._text(name), function, wrapper)
                    )
                    continue
            if scope is not None:
                if name.type == "identifier":
                    type_ = self._annotation(annotation) or self._constructed_type(value)
                    self._bind(self._text(name), scope, type_)
                else:
                    self._bind_pattern(name, scope)
            if annotation is not None:
                stack.append(annotation)
            if value is not None:
                stack.append(value)

    def _function_value(self, value: Node) -> tuple[Node | None, Node | None]:
        """The function a `const` is being given, and the call wrapped around it."""
        if value.type in _FUNCTION_VALUES or value.type == "class":
            return value, None
        if value.type != "call_expression":
            return None, None
        callee = value.child_by_field_name("function")
        arguments = value.child_by_field_name("arguments")
        if callee is None or arguments is None or not arguments.named_children:
            return None, None
        name = self._text(callee).rsplit(".", 1)[-1]
        first = arguments.named_children[0]
        if name in _WRAPPERS and first.type in _FUNCTION_VALUES:
            return first, value
        return None, None

    def _inline_function(
        self, node: Node, scope: _Scope | None, found: _Scan, stack: list[Node]
    ) -> None:
        params = node.child_by_field_name("parameters") or node.child_by_field_name("parameter")
        if params is not None:
            if scope is not None:
                self._bind_params(params, scope)
            self._push_param_reads(params, stack)
        for name in ("type_parameters", "return_type"):
            part = node.child_by_field_name(name)
            if part is not None:
                stack.append(part)
        if node.type in _METHODS:
            name = node.child_by_field_name("name")
            if name is not None and name.type == "computed_property_name":
                stack.append(name)
        body = node.child_by_field_name("body")
        if body is not None:
            stack.append(body)

    def _type_parameters(self, node: Node, scope: _Scope | None, stack: list[Node]) -> None:
        """<T extends Base = Other>: T is a local name, Base and Other are read."""
        for parameter in node.named_children:
            name = parameter.child_by_field_name("name")
            if name is not None and scope is not None:
                self._bind(self._text(name), scope)
            for part in ("constraint", "value"):
                child = parameter.child_by_field_name(part)
                if child is not None:
                    stack.append(child)

    def _push_chain_base(self, node: Node, stack: list[Node]) -> None:
        """Queue whatever a member chain hangs off, unless it is a plain name.

        For `make(arg).config.load` that is the call `make(arg)`, which still has
        to be recorded and have its arguments walked.
        """
        while node.type in ("member_expression", "nested_type_identifier") or node.type in _UNWRAP:
            if node.type in _UNWRAP:
                inner = node.named_children[0] if node.named_children else None
            else:
                inner = node.child_by_field_name("object") or node.child_by_field_name("module")
            if inner is None:
                return
            node = inner
        if node.type not in ("identifier", "this", "super"):
            stack.append(node)

    def _push_param_reads(self, params: Node, stack: list[Node]) -> None:
        """Types, default values and decorators. The parameter names are not reads."""
        for param in reversed(params.named_children):
            for name in ("value", "type"):
                part = param.child_by_field_name(name)
                if part is not None:
                    stack.append(part)
            stack.extend(c for c in param.children if c.type == "decorator")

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

    def _refs_within(self, nodes: list[Node | None], owner: int, lookup: _Scope) -> None:
        self._emit(self._scan([n for n in nodes if n is not None], None), owner, lookup)

    # -- definitions -------------------------------------------------------

    def _definition(self, definition: _Def, parent: _Scope) -> None:
        node = definition.value or definition.node
        if node.type in _CLASSES:
            self._class(definition, node, parent)
        elif node.type == "interface_declaration":
            self._interface(definition, parent)
        elif node.type == "type_alias_declaration":
            self._type_alias(definition, parent)
        elif node.type == "enum_declaration":
            self._enum(definition, parent)
        else:
            kind = "method" if parent.kind == "class" else "function"
            self._function(definition, node, kind, parent, definition.outer)

    def _symbol(
        self,
        kind: str,
        name: str,
        parent: _Scope,
        outer: Node,
        signature: str | None,
        first: Node | None = None,
    ) -> tuple[int, _Scope]:
        """Add a symbol. `first` is where it starts when that is not `outer`: a decorator."""
        start = outer
        if first is not None and first.start_byte < outer.start_byte:
            # decorators written above a class member are its siblings
            start = first
        comment = self._doc_comment(start)
        index = len(self.out.symbols)
        qualified_name = f"{parent.qualified_name}.{name}"
        self.out.symbols.append(
            SymbolDef(
                kind=kind,
                name=name,
                qualified_name=qualified_name,
                parent=parent.index,
                # the comment above is part of it: that is where the explanation is
                start_line=(comment or start).start_point[0] + 1,
                end_line=outer.end_point[0] + 1,
                signature=signature,
                docstring=_clean_comment(self._text(comment)) if comment else None,
            )
        )
        inner = "function" if kind in ("function", "method") else "class"
        return index, _Scope(index, inner, qualified_name, parent)

    def _function(
        self,
        definition: _Def,
        node: Node,
        kind: str,
        parent: _Scope,
        outer: Node,
        decorators: list[Node] | None = None,
    ) -> None:
        body = node.child_by_field_name("body")
        signature = self._signature(outer, body, decorators)
        first = decorators[0] if decorators else None
        index, scope = self._symbol(kind, definition.name, parent, outer, signature, first)

        for decorator in decorators or ():
            self._decorator(decorator, index, parent)
        if definition.wrapper is not None:
            # memo(...) itself, and anything else it was handed
            self.out.refs.extend(self._call_ref(definition.wrapper, index, parent))
            arguments = definition.wrapper.child_by_field_name("arguments")
            others = [c for c in arguments.named_children if not _same(c, node)]
            self._refs_within(others, index, parent)
        annotation = definition.node.child_by_field_name("type")
        if definition.value is not None and annotation is not None and node.type != "function_type":
            # const App: FC<Props> = ...
            self._refs_within([annotation], index, parent)

        type_parameters = node.child_by_field_name("type_parameters")
        if type_parameters is not None:
            pending: list[Node] = []
            self._type_parameters(type_parameters, scope, pending)
            self._refs_within(pending, index, scope)
        params = node.child_by_field_name("parameters") or node.child_by_field_name("parameter")
        if params is not None:
            self._bind_params(params, scope)
            reads: list[Node] = []
            self._push_param_reads(params, reads)
            self._refs_within(reads, index, scope)
            if definition.name == "constructor":
                self._parameter_properties(params, index)
        returns = node.child_by_field_name("return_type")
        if returns is not None:
            self._refs_within([returns], index, scope)
            # an annotation we can't use still means: don't guess from the body
            scope.declares_return = True
            type_ = self._annotation(returns)
            if type_:
                self.out.refs.append(RefDef("returns", index, type_, returns.start_point[0] + 1))

        if body is not None:
            if body.type == "statement_block":
                self._body(body.children, scope)
            else:
                self._body([body], scope, implicit_return=True)

    def _class(self, definition: _Def, node: Node, parent: _Scope) -> None:
        body = node.child_by_field_name("body")
        decorators = [c for c in definition.outer.children if c.type == "decorator"]
        if definition.outer is not node:
            decorators += [c for c in node.children if c.type == "decorator"]
        first = decorators[0] if decorators else None
        signature = self._signature(definition.outer, body, decorators)
        index, scope = self._symbol(
            "class", definition.name, parent, definition.outer, signature, first
        )
        for decorator in decorators:
            self._decorator(decorator, index, parent)

        type_parameters = node.child_by_field_name("type_parameters")
        if type_parameters is not None:
            pending: list[Node] = []
            self._type_parameters(type_parameters, scope, pending)
            self._refs_within(pending, index, scope)
        for heritage in node.children:
            if heritage.type != "class_heritage":
                continue
            for clause in heritage.named_children:
                if clause.type == "extends_clause":
                    base = clause.child_by_field_name("value")
                    self._inherit(base, index, scope)
                    self._refs_within(clause.children_by_field_name("type_arguments"), index, scope)
                elif clause.type == "implements_clause":
                    for base in clause.named_children:
                        self._inherit(base, index, scope)
        if body is not None:
            self._members(body, index, scope)

    def _inherit(self, base: Node | None, owner: int, lookup: _Scope) -> None:
        if base is None:
            return
        if base.type == "generic_type":
            # Base<T>: the base is Base, and T is read
            self._refs_within(base.children_by_field_name("type_arguments"), owner, lookup)
            base = base.child_by_field_name("name") or base
        dotted = self._dotted(base)
        named = dotted is not None and _DOTTED.match(dotted) is not None
        if named and not self._lookup_variable(dotted.split(".")[0], lookup)[0]:
            self.out.refs.append(RefDef("inherit", owner, dotted, base.start_point[0] + 1))
        else:
            # a mixin call or some other expression. nothing to name as the base
            self.out.refs.append(RefDef("inherit", owner, "?", base.start_point[0] + 1))
            self._refs_within([base], owner, lookup)

    def _members(self, body: Node, owner: int, scope: _Scope) -> None:
        """The inside of a class, an interface or an object type."""
        decorators: list[Node] = []
        for member in body.named_children:
            kind = member.type
            if kind == "decorator":
                decorators.append(member)
                continue
            # some grammars hang a member's decorators on the member itself
            pending = decorators + [c for c in member.children if c.type == "decorator"]
            decorators = []
            name_node = member.child_by_field_name("name")
            named = name_node is not None and name_node.type in (
                "property_identifier",
                "private_property_identifier",
            )
            if kind in _METHODS and named:
                definition = _Def(member, member, self._text(name_node))
                self._function(definition, member, "method", scope, member, pending)
            elif kind in ("public_field_definition", "property_signature") and named:
                self._field(member, self._text(name_node), owner, scope, pending)
            else:
                # index signatures, static blocks, computed names: read what is
                # in them on the class's account
                self._refs_within([member], owner, scope)

    def _field(
        self, member: Node, name: str, owner: int, scope: _Scope, decorators: list[Node]
    ) -> None:
        value = member.child_by_field_name("value")
        annotation = member.child_by_field_name("type")
        function, wrapper = self._function_value(value) if value is not None else (None, None)
        if function is not None and function.type != "class":
            # handle = () => { ... } is a method in everything but spelling
            definition = _Def(member, member, name, function, wrapper)
            self._function(definition, function, "method", scope, member, decorators)
            return
        declared = None
        if annotation is not None and annotation.named_children:
            declared = annotation.named_children[0]
        if declared is not None and declared.type == "function_type" and value is None:
            # run: (job: Job) => void, the other way to declare a method
            definition = _Def(member, member, name, declared)
            self._function(definition, declared, "method", scope, member, decorators)
            return

        for decorator in decorators:
            self._decorator(decorator, owner, scope)
        type_ = self._annotation(annotation) or self._constructed_type(value)
        if type_:
            self.out.refs.append(RefDef("attr", owner, name, member.start_point[0] + 1, type_))
        self._refs_within([annotation, value], owner, scope)

    def _parameter_properties(self, params: Node, owner: int) -> None:
        """constructor(private client: Client) declares the attribute as well."""
        for param in params.named_children:
            declares = any(
                c.type in ("accessibility_modifier", "override_modifier", "readonly")
                for c in param.children
            )
            pattern = param.child_by_field_name("pattern")
            type_ = self._annotation(param.child_by_field_name("type"))
            if declares and type_ and pattern is not None and pattern.type == "identifier":
                line = param.start_point[0] + 1
                self.out.refs.append(RefDef("attr", owner, self._text(pattern), line, type_))

    def _interface(self, definition: _Def, parent: _Scope) -> None:
        node = definition.node
        body = node.child_by_field_name("body")
        signature = self._signature(definition.outer, body)
        index, scope = self._symbol(
            "interface", definition.name, parent, definition.outer, signature
        )
        type_parameters = node.child_by_field_name("type_parameters")
        if type_parameters is not None:
            pending: list[Node] = []
            self._type_parameters(type_parameters, scope, pending)
            self._refs_within(pending, index, scope)
        for clause in node.children:
            if clause.type == "extends_type_clause":
                for base in clause.children_by_field_name("type"):
                    self._inherit(base, index, scope)
        if body is not None:
            self._members(body, index, scope)

    def _type_alias(self, definition: _Def, parent: _Scope) -> None:
        node = definition.node
        value = node.child_by_field_name("value")
        text = " ".join(self._text(definition.outer).split())
        signature = text if len(text) <= _MAX_SIGNATURE else text.split("=", 1)[0].strip()
        index, scope = self._symbol("type", definition.name, parent, definition.outer, signature)
        type_parameters = node.child_by_field_name("type_parameters")
        if type_parameters is not None:
            pending: list[Node] = []
            self._type_parameters(type_parameters, scope, pending)
            self._refs_within(pending, index, scope)
        if value is not None:
            self._alias_of(value, index, scope)

    def _alias_of(self, value: Node, owner: int, scope: _Scope) -> None:
        """What a type alias stands for, as far as looking up members goes.

        An object type has members of its own. A name, or several joined with
        &, lends its members, which is inheritance in all but name. Anything
        else (a union, a function type, a mapped type) is marked as a base
        nobody can see into, so the resolver does not guess.
        """
        kind = value.type
        if kind == "object_type":
            self._members(value, owner, scope)
        elif kind in ("type_identifier", "nested_type_identifier", "generic_type"):
            self._inherit(value, owner, scope)
        elif kind == "intersection_type":
            for part in value.named_children:
                self._alias_of(part, owner, scope)
        elif kind == "parenthesized_type" and value.named_children:
            self._alias_of(value.named_children[0], owner, scope)
        else:
            self.out.refs.append(RefDef("inherit", owner, "?", value.start_point[0] + 1))
            self._refs_within([value], owner, scope)

    def _enum(self, definition: _Def, parent: _Scope) -> None:
        body = definition.node.child_by_field_name("body")
        signature = self._signature(definition.outer, body)
        index, scope = self._symbol("enum", definition.name, parent, definition.outer, signature)
        if body is not None:
            values = [c.child_by_field_name("value") for c in body.named_children]
            self._refs_within(values, index, scope)

    def _decorator(self, decorator: Node, owner: int, lookup: _Scope) -> None:
        if not decorator.named_children:
            return
        expr = decorator.named_children[0]
        # @Injectable(): the thing being applied is the callee
        target = expr.child_by_field_name("function") if expr.type == "call_expression" else expr
        dotted = self._dotted(target) if target is not None else None
        if dotted:
            ref = self._classify(dotted, lookup)
            if ref:
                line = target.start_point[0] + 1
                self.out.refs.append(RefDef("decorator", owner, ref[0], line, ref[1]))
        if expr.type == "call_expression":
            self._refs_within([expr.child_by_field_name("arguments")], owner, lookup)

    def _attribute_store(self, node: Node, scope: _Scope) -> None:
        """`this.x = ...` tells us what type the attribute x holds, sometimes."""
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        parts = (self._dotted(left) or "").split(".")
        if len(parts) != 2 or parts[0] != "self" or right is None:
            return
        if right.type == "identifier":
            # this.client = client, where the parameter says what it is
            _, type_ = self._lookup_variable(self._text(right), scope)
        else:
            type_ = self._constructed_type(right)
        if type_:
            line = left.start_point[0] + 1
            self.out.refs.append(RefDef("attr", scope.index, parts[1], line, type_))

    def _infer_return(self, returns: list[Node | None], scope: _Scope) -> None:
        """No annotation: if every `return` builds the same thing, that is the type."""
        types: set[str] = set()
        line = 0
        for value in returns:
            if value is None or value.type in _NOTHING:
                # "nothing found" on one path doesn't change what the others return
                continue
            if value.type == "this":
                type_ = "self"
            elif value.type == "identifier":
                type_ = self._lookup_variable(self._text(value), scope)[1]
            else:
                type_ = self._constructed_type(value)
            if not type_:
                return
            types.add(type_)
            line = line or value.start_point[0] + 1
        if len(types) == 1:
            self.out.refs.append(RefDef("returns", scope.index, types.pop(), line))

    def _default_export(self, value: Node, scope: _Scope) -> None:
        """`export default Thing`, or `export default memo(Thing)`."""
        if value.type == "call_expression":
            arguments = value.child_by_field_name("arguments")
            named = arguments.named_children if arguments is not None else []
            value = named[0] if len(named) == 1 else value
        if value.type == "identifier" and self._text(value) in scope.bound:
            self._export_as(self._text(value), "default", value, scope)

    def _export_as(self, name: str, alias: str, node: Node, scope: _Scope) -> None:
        """Make `alias` reachable from other files as another name for `name`.

        Written as an import of this module from itself, which is what the
        resolver already follows for re-exports.
        """
        if alias != name and scope.kind == "module":
            line = node.start_point[0] + 1
            self.out.imports.append(ImportDef(scope.index, self.module, name, alias, line))

    # -- variables ---------------------------------------------------------

    def _bind(self, name: str, scope: _Scope, type_: str | None = None) -> None:
        if name in scope.variables and scope.variables[name] != type_:
            # declared more than once with different things, stop guessing
            scope.variables[name] = None
        else:
            scope.variables[name] = type_

    def _bind_pattern(self, node: Node | None, scope: _Scope) -> None:
        """Every name a destructuring pattern declares."""
        if node is None:
            return
        kind = node.type
        if kind in ("identifier", "shorthand_property_identifier_pattern"):
            self._bind(self._text(node), scope)
        elif kind == "pair_pattern":
            self._bind_pattern(node.child_by_field_name("value"), scope)
        elif kind in ("assignment_pattern", "object_assignment_pattern"):
            self._bind_pattern(node.child_by_field_name("left"), scope)
        elif kind in ("object_pattern", "array_pattern", "rest_pattern"):
            for child in node.named_children:
                self._bind_pattern(child, scope)

    def _bind_params(self, params: Node, scope: _Scope) -> None:
        if params.type == "identifier":
            # x => x + 1
            self._bind(self._text(params), scope)
            return
        for param in params.named_children:
            pattern = param.child_by_field_name("pattern")
            if pattern is None:
                continue
            if pattern.type == "identifier":
                type_ = self._annotation(param.child_by_field_name("type"))
                self._bind(self._text(pattern), scope, type_)
            else:
                self._bind_pattern(pattern, scope)

    def _constructed_type(self, value: Node | None) -> str | None:
        """For `new Thing()` or `make()`, the name that was called.

        Whether that is a class, or a function whose return type is known,
        gets worked out at resolve time. Here we just remember it.
        """
        if value is None:
            return None
        kind = value.type
        if kind in _UNWRAP or kind == "await_expression":
            inner = value.named_children[0] if value.named_children else None
            return self._constructed_type(inner)
        if kind in ("as_expression", "satisfies_expression") and len(value.named_children) == 2:
            return self._annotation(value.named_children[1])
        if kind == "new_expression":
            callee = value.child_by_field_name("constructor")
        elif kind == "call_expression":
            callee = value.child_by_field_name("function")
        else:
            return None
        dotted = self._dotted(callee) if callee is not None else None
        return dotted if dotted and _DOTTED.match(dotted) else None

    def _annotation(self, node: Node | None) -> str | None:
        """The one class a type stands for, if there is one."""
        if node is None:
            return None
        kind = node.type
        if kind in ("type_annotation", "parenthesized_type", "readonly_type"):
            return self._annotation(node.named_children[0]) if node.named_children else None
        if kind in ("type_identifier", "nested_type_identifier", "identifier"):
            return self._dotted(node)
        if kind == "generic_type":
            name = node.child_by_field_name("name")
            base = self._dotted(name) if name is not None else None
            arguments = node.child_by_field_name("type_arguments")
            if base in _TYPE_WRAPPERS and arguments is not None and arguments.named_children:
                return self._annotation(arguments.named_children[0])
            return base
        if kind == "union_type":
            # Thing | null | undefined
            options = [o for o in self._union(node) if not _is_nothing(o)]
            return self._annotation(options[0]) if len(options) == 1 else None
        return None

    def _union(self, node: Node) -> list[Node]:
        if node.type != "union_type":
            return [node]
        return [option for child in node.named_children for option in self._union(child)]

    def _lookup_variable(self, name: str, scope: _Scope) -> tuple[bool, str | None]:
        current: _Scope | None = scope
        innermost = True
        while current is not None:
            # a class's type parameters are visible in its methods, and nothing
            # else in a class scope is a variable
            if name in current.bound and (innermost or current.kind != "class"):
                return False, None
            if name in current.variables:
                return True, current.variables[name]
            innermost = False
            current = current.parent
        return False, None

    # -- references --------------------------------------------------------

    def _call(self, call: Node, owner: int, lookup: _Scope) -> None:
        self.out.refs.extend(self._call_ref(call, owner, lookup))

    def _call_ref(self, call: Node, owner: int, lookup: _Scope) -> list[RefDef]:
        kind = call.type
        if kind == "call_expression":
            callee = call.child_by_field_name("function")
        elif kind == "new_expression":
            callee = call.child_by_field_name("constructor")
        else:
            callee = call.child_by_field_name("name")
        while callee is not None and callee.type in _UNWRAP and callee.named_children:
            callee = callee.named_children[0]
        if callee is None:
            return []

        if callee.type == "identifier":
            expr = self._dotted(callee)
        elif callee.type == "member_expression":
            receiver = callee.child_by_field_name("object")
            prop = callee.child_by_field_name("property")
            if receiver is None or prop is None or receiver.type in _LITERALS:
                # ", ".split(...) and the like are builtin methods
                return []
            # receivers like items[0].run() or (a || b).run() can't be named
            expr = self._dotted(callee) or f"?.{self._text(prop)}"
        else:
            return []

        ref = self._classify(expr, lookup) if expr else None
        if not ref:
            return []
        return [RefDef("call", owner, ref[0], callee.end_point[0] + 1, ref[1])]

    def _classify(self, expr: str, lookup: _Scope) -> tuple[str, str | None] | None:
        root, _, rest = expr.partition(".")
        if root in ("self", "?", "super()"):
            return (expr, None) if rest else None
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
        if root == "?":
            return None
        if root in ("self", "super()"):
            return (expr, None) if rest else None
        name = root.removesuffix("()")
        is_variable, type_ = self._lookup_variable(name, lookup)
        if is_variable:
            if rest and type_ and root == name:
                return expr, type_
            # nothing can be said about a property of an untyped variable
            return None
        if name in JS_GLOBALS and not self._is_bound(name, lookup):
            # console.log, Promise, Math.max: everywhere, and never ours
            return None
        return expr, None

    def _is_bound(self, name: str, scope: _Scope) -> bool:
        current: _Scope | None = scope
        while current is not None:
            if name in current.bound:
                return True
            current = current.parent
        return False

    def _is_component(self, name: Node) -> bool:
        # <div> is the browser's, <Panel> and <ui.Panel> are somebody's code
        if name.type == "identifier":
            return self._text(name)[:1].isupper()
        return name.type == "member_expression"

    def _dotted(self, node: Node | None) -> str | None:
        if node is None:
            return None
        kind = node.type
        if kind in ("identifier", "type_identifier"):
            text = self._text(node)
            # a variable somebody called `self` is not what the resolver means by it
            return "?" if text in ("self", "cls") else text
        if kind == "this":
            return "self"
        if kind == "super":
            return "super()"
        if kind in _UNWRAP:
            return self._dotted(node.named_children[0]) if node.named_children else None
        if kind == "member_expression":
            prop = node.child_by_field_name("property")
            left = self._dotted(node.child_by_field_name("object"))
            if (
                prop is None
                or not left
                or prop.type
                not in (
                    "property_identifier",
                    "private_property_identifier",
                )
            ):
                return None
            return f"{left}.{self._text(prop)}"
        if kind == "nested_type_identifier":
            left = self._dotted(node.child_by_field_name("module"))
            name = node.child_by_field_name("name")
            return f"{left}.{self._text(name)}" if left and name is not None else None
        if kind == "call_expression":
            inner = self._dotted(node.child_by_field_name("function"))
            return f"{inner}()" if inner and inner != "super()" else None
        if kind == "new_expression":
            inner = self._dotted(node.child_by_field_name("constructor"))
            return f"{inner}()" if inner else None
        return None

    # -- imports -----------------------------------------------------------

    def _import(self, node: Node, scope: _Scope) -> None:
        line = node.start_point[0] + 1
        source = node.child_by_field_name("source")
        clause = next((c for c in node.named_children if c.type == "import_clause"), None)
        required = next((c for c in node.named_children if c.type == "import_require_clause"), None)
        if required is not None:
            # import fs = require("fs")
            source = required.child_by_field_name("source")
            name = next((c for c in required.named_children if c.type == "identifier"), None)
            if source is not None and name is not None:
                self._add_import(scope, self._module_for(source), None, self._text(name), line)
            return
        if source is None:
            return
        module = self._module_for(source)
        if clause is None:
            # import "./setup": run for its effects, binds nothing
            self.out.imports.append(ImportDef(scope.index, module, None, None, line))
            return
        for part in clause.named_children:
            if part.type == "identifier":
                self._add_import(scope, module, "default", self._text(part), line)
            elif part.type == "namespace_import":
                name = part.named_children[0] if part.named_children else None
                if name is not None:
                    self._add_import(scope, module, None, self._text(name), line)
            elif part.type == "named_imports":
                for item in part.named_children:
                    name = item.child_by_field_name("name")
                    alias = item.child_by_field_name("alias")
                    if name is None:
                        continue
                    self._add_import(
                        scope,
                        module,
                        _unquote(self._text(name)),
                        self._text(alias) if alias is not None else None,
                        line,
                    )

    def _add_import(
        self, scope: _Scope, module: str, name: str | None, alias: str | None, line: int
    ) -> None:
        if alias == name:
            alias = None
        self.out.imports.append(ImportDef(scope.index, module, name, alias, line))
        scope.bound.add(alias or name)

    def _reexport(self, node: Node, scope: _Scope) -> None:
        line = node.start_point[0] + 1
        module = self._module_for(node.child_by_field_name("source"))
        clause = next((c for c in node.named_children if c.type == "export_clause"), None)
        namespace = next((c for c in node.named_children if c.type == "namespace_export"), None)
        if clause is not None:
            for item in clause.named_children:
                name = item.child_by_field_name("name")
                alias = item.child_by_field_name("alias")
                if name is None:
                    continue
                exported = _unquote(self._text(alias)) if alias is not None else None
                original = _unquote(self._text(name))
                if exported == original:
                    exported = None
                # not bound here: a re-export gives this file no name to use
                self.out.imports.append(ImportDef(scope.index, module, original, exported, line))
        elif namespace is not None and namespace.named_children:
            # export * as tools from "./tools"
            alias = self._text(namespace.named_children[0])
            self.out.imports.append(ImportDef(scope.index, module, None, alias, line))
        else:
            self.out.imports.append(ImportDef(scope.index, module, None, None, line, is_star=True))

    def _dynamic_import(self, node: Node, scope: _Scope) -> None:
        arguments = node.child_by_field_name("arguments")
        first = arguments.named_children[0] if arguments and arguments.named_children else None
        if first is not None and first.type == "string":
            line = node.start_point[0] + 1
            module = self._module_for(first)
            self.out.imports.append(ImportDef(scope.index, module, None, None, line))

    def _module_for(self, source: Node) -> str:
        """The module an import names, from the string it was written as."""
        written = _unquote(self._text(source))
        if not written.startswith("."):
            return EXTERNAL_PREFIX + written
        if _ASSET.search(written):
            # a stylesheet or an image. real, but nothing we index
            return EXTERNAL_PREFIX + written
        here = self.module.split(".")
        if not self.is_package:
            here.pop()
        for segment in written.split("/"):
            if segment in ("", "."):
                continue
            if segment == "..":
                if not here:
                    # above the top of the repository
                    return EXTERNAL_PREFIX + written
                here.pop()
            else:
                here.append(segment)
        if here and not written.endswith(("/", "/.", "/..")) and written not in (".", ".."):
            here[-1] = _without_suffix(here[-1])
        return module_for_segments(here)

    # -- text --------------------------------------------------------------

    def _text(self, node: Node | None) -> str:
        if node is None:
            return ""
        return self.source[node.start_byte : node.end_byte].decode("utf-8", "replace")

    def _name(self, node: Node) -> str:
        name = node.child_by_field_name("name")
        # `export default function () {}` and `export default class {}`
        return self._text(name) if name is not None else "default"

    def _signature(
        self, outer: Node, body: Node | None, decorators: list[Node] | None = None
    ) -> str:
        """The declaration up to its body, on one line, without its decorators."""
        start = outer.start_byte
        end = body.start_byte if body is not None else outer.end_byte
        for decorator in decorators or ():
            if start <= decorator.start_byte and decorator.end_byte <= end:
                start = max(start, decorator.end_byte)
        text = " ".join(self.source[start:end].decode("utf-8", "replace").split())
        text = text.rstrip(";").rstrip()
        if len(text) > _MAX_SIGNATURE:
            text = text[:_MAX_SIGNATURE].rstrip() + " ..."
        return text

    def _doc_comment(self, node: Node) -> Node | None:
        """The /** ... */ block sitting directly on top of a declaration."""
        previous = node.prev_named_sibling
        if previous is None or previous.type != "comment":
            return None
        if not previous.text.startswith(b"/**"):
            return None
        if node.start_point[0] - previous.end_point[0] > 1:
            return None
        return previous


def _same(a: Node, b: Node) -> bool:
    return a.start_byte == b.start_byte and a.end_byte == b.end_byte and a.type == b.type


def _is_default(export: Node) -> bool:
    return any(child.type == "default" for child in export.children)


def _is_nothing(node: Node) -> bool:
    if node.type == "literal_type" and node.named_children:
        return node.named_children[0].type in _NOTHING
    return node.type == "predefined_type" and node.text in (b"undefined", b"void", b"never")


def _unquote(text: str) -> str:
    if len(text) >= 2 and text[0] in "\"'`" and text[-1] == text[0]:
        return text[1:-1]
    return text


def _clean_comment(text: str) -> str | None:
    body = text.removeprefix("/**").removesuffix("*/")
    lines = [line.strip().removeprefix("*").strip() for line in body.splitlines()]
    return "\n".join(lines).strip() or None
