import { useEffect, useReducer, useRef, useState, type FormEvent } from "react";
import { ApiError, ask, retrieverFor, type Mode, type Place, type Repo, type Sym } from "../api";
import { idle, reduce } from "../askState";
import { AnswerView } from "./AnswerView";
import { Progress } from "./Progress";

const EXAMPLES = [
  "Where is the session cookie set?",
  "How does the ORM decide between INSERT and UPDATE on save?",
  "What depends on get_user_model?",
];

interface Props {
  repo: Repo;
  onOpen: (place: Place) => void;
}

export function AskView({ repo, onOpen }: Props) {
  const [question, setQuestion] = useState("");
  const [mode, setMode] = useState<Mode>("auto");
  const [state, dispatch] = useReducer(reduce, idle);
  const running = useRef<AbortController | null>(null);

  // a different repo makes the answer on screen about the wrong code
  useEffect(() => {
    running.current?.abort();
    dispatch({ type: "reset" });
  }, [repo.name]);
  useEffect(() => () => running.current?.abort(), []);

  async function send(text: string, how: Mode) {
    const asked = text.trim();
    if (!asked) return;
    running.current?.abort();
    const stop = new AbortController();
    running.current = stop;
    dispatch({ type: "start", question: asked });
    try {
      await ask(repo.name, asked, how, retrieverFor(repo), dispatch, stop.signal);
    } catch (error) {
      if (stop.signal.aborted) return;
      const detail = error instanceof ApiError ? error.message : "something went wrong in the page";
      dispatch({ type: "failed", detail });
    }
  }

  // closing the connection is what tells the server to make no further model call
  function stop() {
    running.current?.abort();
    dispatch({ type: "stopped" });
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void send(question, mode);
  }

  function pick(symbol: Sym) {
    const again = `What depends on ${symbol.qualified_name}?`;
    setQuestion(again);
    setMode("impact");
    void send(again, "impact");
  }

  return (
    <div>
      <form className="ask" onSubmit={submit}>
        <textarea
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) submit(e);
          }}
          placeholder={`Ask about ${repo.name}`}
          aria-label="Question"
          rows={2}
          maxLength={2000}
        />
        <div className="ask-controls">
          <label>
            Treat as{" "}
            <select value={mode} onChange={(e) => setMode(e.target.value as Mode)}>
              <option value="auto">let Atlas decide</option>
              <option value="search">how or where something is done</option>
              <option value="impact">what depends on something</option>
            </select>
          </label>
          <span className="muted small">Each question calls the Claude API and costs a few cents.</span>
          {/* keyed apart: were one button reused for both, the click that stops would go on to submit */}
          {state.running ? (
            <button key="stop" type="button" className="stop" onClick={stop}>
              Stop
            </button>
          ) : (
            <button key="ask" type="submit" disabled={!question.trim()}>
              Ask
            </button>
          )}
        </div>
      </form>

      {!state.question && (
        <div className="examples">
          <span className="muted">Try</span>
          {EXAMPLES.map((example) => (
            <button key={example} type="button" className="quiet" onClick={() => setQuestion(example)}>
              {example}
            </button>
          ))}
        </div>
      )}

      {state.question && <h2 className="asked">{state.question}</h2>}
      <Progress state={state} />
      {state.error && (
        <p className="error" role="alert">
          {state.error}
        </p>
      )}
      {state.answer && <AnswerView answer={state.answer} onOpen={onOpen} onPick={pick} />}
    </div>
  );
}
