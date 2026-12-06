"""What depends on a symbol.

Walks the graph backwards from a symbol: who calls it, who mentions it, who
inherits from it, who imports it, then who depends on those, up to a depth.

Every dependent carries the confidence of the weakest edge on its path. One
low-confidence guess anywhere along the way makes the whole chain a guess, and
the caller should be able to tell.
"""

from dataclasses import dataclass

import psycopg

from atlas.graph.queries import SymbolHit, symbols_by_id

LEVELS = ("high", "medium", "low")
_RANK = {level: i for i, level in enumerate(LEVELS)}


@dataclass(slots=True)
class Dependent:
    symbol: SymbolHit
    distance: int
    confidence: str
    # the edge that makes it a dependent: what kind, where it is written, and
    # which symbol one step closer to the target it points at
    kind: str
    path: str
    line: int
    via: str


def weakest(a: str, b: str) -> str:
    return a if _RANK[a] >= _RANK[b] else b


def seeds(conn: psycopg.Connection, symbol_id: int, include_members: bool = True) -> list[int]:
    """The symbols a change to this one should be traced from.

    A class stands for its methods too, and so does an interface. Nobody calls
    __init__ or a constructor by name: they call the class, so its callers are
    the constructor's dependents. And a
    name defined twice in one scope is traced as the single thing it is.
    """
    kind, name, parent_id = conn.execute(
        "select kind, name, parent_id from symbols where id = %s", (symbol_id,)
    ).fetchone()
    found = [symbol_id]
    if parent_id is not None:
        # other definitions of the same name in the same place: a property's
        # setter next to its getter
        found += [
            row[0]
            for row in conn.execute(
                "select id from symbols where parent_id = %s and name = %s and id <> %s",
                (parent_id, name, symbol_id),
            )
        ]
    if kind in ("class", "interface", "type") and include_members:
        found += [
            row[0]
            for row in conn.execute(
                "select id from symbols where parent_id = %s and kind = 'method'", (symbol_id,)
            )
        ]
    if name in ("__init__", "constructor") and parent_id is not None:
        parent_kind = conn.execute(
            "select kind from symbols where id = %s", (parent_id,)
        ).fetchone()[0]
        if parent_kind == "class":
            found.append(parent_id)
    return found


def dependents(
    conn: psycopg.Connection,
    symbol_id: int,
    depth: int = 1,
    min_confidence: str = "low",
    include_members: bool = True,
) -> list[Dependent]:
    allowed = list(LEVELS[: _RANK[min_confidence] + 1])
    start = seeds(conn, symbol_id, include_members)
    # symbol id -> (distance, confidence, edge kind, line, id of the next hop)
    best: dict[int, tuple[int, str, str, int, int]] = {}
    confidence_of = {s: "high" for s in start}
    frontier = start

    for distance in range(1, depth + 1):
        rows = conn.execute(
            """
            select e.src_id, e.dst_id, e.kind, e.confidence, e.line, s.kind
            from edges e join symbols s on s.id = e.src_id
            where e.dst_id = any(%s) and e.confidence = any(%s)
            order by e.src_id, e.line
            """,
            (frontier, allowed),
        ).fetchall()
        reached: dict[int, tuple[int, str, str, int, int]] = {}
        modules: set[int] = set()
        for src, dst, kind, confidence, line, src_kind in rows:
            if src in confidence_of:
                continue
            if src_kind == "module":
                modules.add(src)
            path_confidence = weakest(confidence, confidence_of[dst])
            current = reached.get(src)
            if current is None or _RANK[path_confidence] < _RANK[current[1]]:
                reached[src] = (distance, path_confidence, kind, line, dst)
        for src, found in reached.items():
            best[src] = found
            confidence_of[src] = found[1]
        # a module that imports something is where the trail stops. going on to
        # everything that imports that module would be most of the repo
        frontier = [src for src in reached if src not in modules]
        if not frontier:
            break

    info = symbols_by_id(conn, list(best) + [f[4] for f in best.values()])
    result = [
        Dependent(
            symbol=info[src],
            distance=distance,
            confidence=confidence,
            kind=kind,
            path=info[src].path,
            line=line,
            via=info[via].qualified_name,
        )
        for src, (distance, confidence, kind, line, via) in best.items()
    ]
    result.sort(key=lambda d: (d.distance, _RANK[d.confidence], d.path, d.line))
    return result
