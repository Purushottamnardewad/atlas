import { useState } from "react";
import type { Dependent, Place } from "../api";
import { count } from "../format";
import { PlaceLink } from "./PlaceLink";
import { QualifiedName } from "./QualifiedName";

// long lists are cut here until somebody asks for the rest
const FIRST = 60;

interface Props {
  dependents: Dependent[];
  onOpen: (place: Place) => void;
}

export function Dependents({ dependents, onOpen }: Props) {
  const [withTests, setWithTests] = useState(true);
  const [all, setAll] = useState(false);

  const tests = dependents.filter((d) => d.in_tests).length;
  const shown = withTests ? dependents : dependents.filter((d) => !d.in_tests);
  const direct = shown.filter((d) => d.distance === 1);
  const further = shown.filter((d) => d.distance > 1);
  let room = all ? Infinity : FIRST;

  const group = (title: string, items: Dependent[]) => {
    const visible = items.slice(0, room);
    room -= visible.length;
    if (!visible.length) return null;
    return (
      <section className="dependents-group">
        <h4>
          {title} <span className="muted">({items.length})</span>
        </h4>
        <ul className="rows">
          {visible.map((d, i) => (
            <li key={`${d.symbol.qualified_name}:${d.path}:${d.line}:${i}`}>
              <div className="row-main">
                <span className="kind">{d.relation}</span>
                <QualifiedName name={d.symbol.qualified_name} />
                {d.in_tests && <span className="tag">test</span>}
                {d.confidence !== "high" && (
                  <span className="tag warn" title="The graph is less sure about this edge">
                    {d.confidence} confidence
                  </span>
                )}
              </div>
              <div className="row-sub">
                <PlaceLink place={{ path: d.path, start: d.line, end: d.line }} onOpen={onOpen} />
                {d.distance > 1 && (
                  <span className="muted">
                    {" "}
                    through <code>{d.via}</code>
                  </span>
                )}
              </div>
            </li>
          ))}
        </ul>
      </section>
    );
  };

  if (!dependents.length) return <p className="muted">Nothing in the graph depends on this.</p>;

  return (
    <div className="dependents">
      {tests > 0 && (
        <label className="check">
          <input type="checkbox" checked={withTests} onChange={(e) => setWithTests(e.target.checked)} />
          include {count(tests, "dependent")} in tests
        </label>
      )}
      {group("Uses it directly", direct)}
      {group("One step removed", further)}
      {!all && shown.length > FIRST && (
        <button type="button" className="quiet" onClick={() => setAll(true)}>
          Show all {shown.length}
        </button>
      )}
    </div>
  );
}
