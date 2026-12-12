import type { Answer, Place, Statement, Sym } from "../api";
import { answerText, count, dollars, pieces } from "../format";
import { CopyButton } from "./CopyButton";
import { Dependents } from "./Dependents";
import { PlaceLink } from "./PlaceLink";
import { QualifiedName } from "./QualifiedName";

// why there is no answer, in the order the pipeline can give up
const REASONS: Record<string, string> = {
  no_match: "Nothing in this repository matches the question. No model was asked.",
  not_in_excerpts: "The model read the code that was found. It said the answer is not there.",
  unverifiable: "The model answered but none of it passed the citation check.",
  declined: "The model declined to answer this.",
  ambiguous: "That name fits more than one symbol. Pick the one you mean:",
};

interface Props {
  answer: Answer;
  onOpen: (place: Place) => void;
  // ask again about one of the symbols an ambiguous name could have meant
  onPick: (symbol: Sym) => void;
  // a link that opens this answer again, for anyone
  link?: string;
}

export function AnswerView({ answer, onOpen, onPick, link }: Props) {
  const answered = answer.status === "answered";
  return (
    <div className="answer">
      {answer.target && (
        <p className="target">
          Dependents of <QualifiedName name={answer.target.qualified_name} />{" "}
          <PlaceLink
            place={{
              path: answer.target.path,
              start: answer.target.start_line,
              end: answer.target.end_line,
            }}
            onOpen={onOpen}
          />
        </p>
      )}

      {answered ? (
        <>
          <ol className="statements">
            {answer.statements.map((statement, i) => (
              <StatementView key={i} statement={statement} onOpen={onOpen} />
            ))}
          </ol>
          {answer.detail && (
            <p className="note">
              <strong>Not covered:</strong> {answer.detail}
            </p>
          )}
        </>
      ) : (
        <div className="abstained">
          <h3>No answer</h3>
          <p>{(answer.reason && REASONS[answer.reason]) ?? "The question could not be answered."}</p>
          {/* for no_match the server's detail only repeats the line above */}
          {answer.detail && answer.reason !== "no_match" && <p className="muted">{answer.detail}</p>}
          {answer.candidates.length > 0 && (
            <ul className="rows">
              {answer.candidates.map((c, i) => (
                <li key={`${c.qualified_name}:${c.path}:${i}`}>
                  <button type="button" className="pick" onClick={() => onPick(c)}>
                    <span className="kind">{c.kind}</span>
                    <QualifiedName name={c.qualified_name} />
                    <span className="muted"> {c.path}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {(answer.repaired || answer.dropped > 0) && (
        <p className="muted small">
          {answer.repaired && "The first draft failed the check and was written again. "}
          {answer.dropped > 0 &&
            `${count(answer.dropped, "statement")} left out because ${
              answer.dropped === 1 ? "its citations" : "their citations"
            } did not hold.`}
        </p>
      )}

      {answer.dependents.length > 0 && (
        <details open={!answered}>
          <summary>From the graph: {count(answer.dependents.length, "dependent")}</summary>
          <Dependents dependents={answer.dependents} onOpen={onOpen} />
        </details>
      )}

      {answer.excerpts.length > 0 && (
        <details>
          <summary>Code the model was given ({answer.excerpts.length})</summary>
          <ul className="rows">
            {answer.excerpts.map((e, i) => (
              <li key={`${e.path}:${e.start_line}:${i}`}>
                <div className="row-main">
                  <span className="kind">{e.kind}</span>
                  <QualifiedName name={e.qualified_name} />
                </div>
                <div className="row-sub">
                  <PlaceLink place={{ path: e.path, start: e.start_line, end: e.end_line }} onOpen={onOpen} />
                </div>
              </li>
            ))}
          </ul>
        </details>
      )}

      <div className="usage muted small">
        <span>{usage(answer)}</span>
        <span className="copies">
          {link && <CopyButton text={link} label="Copy link" />}
          {answered && <CopyButton text={answerText(answer)} label="Copy answer" />}
        </span>
      </div>
    </div>
  );
}

function StatementView({ statement, onOpen }: { statement: Statement; onOpen: (place: Place) => void }) {
  const flagged = statement.unsupported;
  return (
    <li className={flagged.length ? "flagged" : undefined}>
      <p>
        {pieces(statement.text).map((piece, i) =>
          piece.code ? (
            <code key={i} className={flagged.some((name) => piece.text.includes(name)) ? "unbacked" : undefined}>
              {piece.text}
            </code>
          ) : (
            <span key={i}>{piece.text}</span>
          ),
        )}
      </p>
      <div className="citations">
        {statement.citations.map((c, i) => (
          <PlaceLink
            key={i}
            className="citation"
            place={{ path: c.path, start: c.start_line, end: c.end_line }}
            onOpen={onOpen}
          />
        ))}
      </div>
      {flagged.length > 0 && (
        <p className="flag small">
          Check this one: {flagged.map((name) => `\`${name}\``).join(", ")}{" "}
          {flagged.length === 1 ? "is" : "are"} named here but not in the cited lines.
        </p>
      )}
    </li>
  );
}

function usage(answer: Answer): string {
  const { usage } = answer;
  if (answer.saved) return "Asked before, so this answer was kept. No model call was made.";
  if (!usage.calls) return "No model call was made.";
  const parts = [
    usage.model ?? "model",
    count(usage.calls, "call"),
    `${usage.input_tokens.toLocaleString("en-US")} tokens in, ${usage.output_tokens.toLocaleString("en-US")} out`,
  ];
  if (usage.cost_usd !== null) parts.push(dollars(usage.cost_usd));
  return parts.join(" · ");
}
