"""What a parser hands back for one file.

Nothing in here is resolved across files. Symbols point at each other by their
position in ParsedFile.symbols, and references are kept as the text that was
written. Turning those into edges happens later, once every file is known.
"""

from dataclasses import dataclass, field


@dataclass(slots=True)
class SymbolDef:
    kind: str  # module | class | function | method
    name: str
    qualified_name: str
    parent: int | None
    start_line: int  # 1-based, includes decorators
    end_line: int
    signature: str | None = None
    docstring: str | None = None


@dataclass(slots=True)
class ImportDef:
    scope: int
    module: str  # absolute, relative imports are already worked out
    name: str | None  # None for a plain `import x`
    alias: str | None
    line: int
    is_star: bool = False

    @property
    def bound_name(self) -> str | None:
        """The local name this import creates."""
        if self.is_star:
            return None
        if self.alias:
            return self.alias
        if self.name:
            return self.name
        return self.module.split(".")[0]

    @property
    def target(self) -> str:
        """Dotted path the local name stands for."""
        if self.name:
            return f"{self.module}.{self.name}" if self.module else self.name
        # `import a.b.c` only binds `a`, the rest is reached by attribute access
        return self.module if self.alias else self.module.split(".")[0]


@dataclass(slots=True)
class RefDef:
    kind: str  # call | decorator | inherit | use | attr | returns | either
    scope: int
    expr: str
    line: int
    receiver_type: str | None = None


@dataclass(slots=True)
class ParsedFile:
    module: str
    symbols: list[SymbolDef] = field(default_factory=list)
    imports: list[ImportDef] = field(default_factory=list)
    refs: list[RefDef] = field(default_factory=list)
    line_count: int = 0
    has_errors: bool = False
