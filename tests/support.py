"""Helpers shared by the parser, resolver and indexer tests."""

import ast
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from textwrap import dedent

from atlas.graph.resolver import FileRow, ImportRow, Options, RefRow, Resolver, SymbolRow
from atlas.indexing.discover import module_name
from atlas.parsing import ParsedFile, parse_python, parse_typescript
from atlas.parsing.typescript import module_for_path


def parse(source: str, module: str = "pkg.mod", is_package: bool = False) -> ParsedFile:
    return parse_python(dedent(source).encode(), module, is_package)


def parse_ts(
    source: str, module: str = "src.app", is_package: bool = False, tsx: bool = False
) -> ParsedFile:
    return parse_typescript(dedent(source).encode(), module, is_package, tsx=tsx)


def write_repo(root: Path, files: dict[str, str]) -> Path:
    """Write files under root and make it a git repo. Nothing is committed."""
    for path, source in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(dedent(source))
    if not (root / ".git").exists():
        subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def commit_all(root: Path, message: str) -> str:
    """Commit everything in the repo and return the new commit's hash."""
    git = ["git", "-C", str(root), "-c", "user.name=test", "-c", "user.email=test@example.com"]
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", message], check=True)
    out = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True)
    return out.stdout.strip()


@dataclass
class Graph:
    edges: set[tuple[str, str, str, str]]  # kind, source, target, confidence
    outcomes: dict[str, int]

    def calls(self, source: str) -> set[tuple[str, str]]:
        return {
            (dst, conf) for kind, src, dst, conf in self.edges if kind == "calls" and src == source
        }

    def targets(self, kind: str, source: str) -> set[str]:
        return {dst for k, src, dst, _ in self.edges if k == kind and src == source}


def build_graph(files: dict[str, str], options: Options | None = None) -> Graph:
    """Parse some in-memory files and resolve them, no database involved."""
    package_dirs = {
        str(PurePosixPath(p).parent) for p in files if PurePosixPath(p).name == "__init__.py"
    }
    file_rows, symbols, imports, refs = [], [], [], []
    next_id = 1
    for file_id, (path, source) in enumerate(files.items(), start=1):
        if path.endswith(".py"):
            module, is_package = module_name(path, package_dirs)
            parsed = parse(source, module, is_package)
            file_rows.append(FileRow(file_id, path, module))
        else:
            module, is_package = module_for_path(path)
            parsed = parse_ts(source, module, is_package, tsx=path.endswith("x"))
            file_rows.append(FileRow(file_id, path, module, "typescript"))
        ids = list(range(next_id, next_id + len(parsed.symbols)))
        next_id += len(parsed.symbols)
        for symbol_id, s in zip(ids, parsed.symbols, strict=True):
            parent = ids[s.parent] if s.parent is not None else None
            symbols.append(
                SymbolRow(
                    symbol_id, file_id, parent, s.kind, s.name, s.qualified_name, s.start_line
                )
            )
        for i in parsed.imports:
            imports.append(ImportRow(ids[i.scope], i.module, i.name, i.alias, i.is_star, i.line))
        for r in parsed.refs:
            refs.append(RefRow(ids[r.scope], r.kind, r.expr, r.receiver_type, r.line))

    result = Resolver(file_rows, symbols, imports, refs, options).run()
    names = {s.id: s.qualified_name for s in symbols}
    return Graph(
        edges={(e.kind, names[e.src_id], names[e.dst_id], e.confidence) for e in result.edges},
        outcomes=dict(result.outcomes),
    )


def ast_symbols(source: str, module: str) -> dict[tuple[str, str, int], int]:
    """What CPython's own parser says is defined in a file.

    Maps (kind, qualified name, first line) to the last line, for every def and
    class, with decorators counted as part of the definition.
    """
    found = {}

    def visit(node: ast.AST, prefix: str, in_class: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                is_class = isinstance(child, ast.ClassDef)
                kind = "class" if is_class else ("method" if in_class else "function")
                name = f"{prefix}.{child.name}"
                first = min([child.lineno, *(d.lineno for d in child.decorator_list)])
                found[(kind, name, first)] = child.end_lineno
                visit(child, name, is_class)
            else:
                # defs can hide inside if / try / with blocks
                visit(child, prefix, in_class)

    visit(ast.parse(source), module, False)
    return found


def symbol_mismatches(source: bytes, module: str = "m") -> list[str]:
    """Compare our symbols for a file with what `ast` finds. Empty means they agree.

    One difference is allowed: `ast` ends a body at its last statement, while
    tree-sitter also counts comments that trail it at the same indentation. So
    our end line may be later, as long as everything in between is a comment
    or blank.
    """
    expected = ast_symbols(source.decode(), module)
    parsed = parse_python(source, module)
    ours = {
        (s.kind, s.qualified_name, s.start_line): s.end_line
        for s in parsed.symbols
        if s.kind != "module"
    }
    problems = [f"only in ast: {key}" for key in expected.keys() - ours.keys()]
    problems += [f"only in ours: {key}" for key in ours.keys() - expected.keys()]

    lines = source.decode().splitlines()
    for key in expected.keys() & ours.keys():
        ast_end, our_end = expected[key], ours[key]
        between = [line.strip() for line in lines[ast_end:our_end]]
        if our_end < ast_end or any(line and not line.startswith("#") for line in between):
            problems.append(f"{key}: ends at {our_end}, ast says {ast_end}")
    return problems
