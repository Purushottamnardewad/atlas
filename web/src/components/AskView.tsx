import { useEffect, useReducer, useRef, useState, type FormEvent } from "react";
import { ApiError, ask, retrieverFor, type Limits, type Mode, type Place, type Repo, type Sym } from "../api";
import { idle, reduce } from "../askState";
import { examplesFor } from "../examples";
import { when } from "../format";
import { forget, keep, load, type Saved } from "../history";
import { linkTo, type Shared } from "../share";
import { personToken, TokenError } from "../turnstile";
import { AnswerView } from "./AnswerView";
import { History } from "./History";
import { Progress } from "./Progress";

interface Props {
  repo: Repo;
  onOpen: (place: Place) => void;
  // null when the server does not say. then nothing is limited
  limits?: Limits | null;
  // after each question, so the count of questions left can be read again
  onAsked?: () => void;
  // a link to one answer. shown if the server kept it, never asked anew
  shared?: Shared | null;
  // the link has been taken up
  onShared?: () => void;
}

export function AskView({ repo, onOpen, limits = null, onAsked, shared = null, onShared }: Props) {
  const [question, setQuestion] = useState("");
  const [mode, setMode] = useState<Mode>("auto");
  const [state, dispatch] = useReducer(reduce, idle);
  // what the answer on screen was asked as, for its link
  const [askedAs, setAskedAs] = useState<Mode>("auto");
  // a shared link to a question nobody has asked yet
  const [unasked, setUnasked] = useState(false);
  const running = useRef<AbortController | null>(null);
  const [history, setHistory] = useState<Saved[]>(load);
  const earlier = history.filter((entry) => entry.repo === repo.name);

  // a different repo makes the answer on screen about the wrong code. show
  // that repo's last answer instead, which is also what a reload comes back to
  useEffect(() => {
    running.current?.abort();
    const last = load().find((entry) => entry.repo === repo.name);
    dispatch(last ? { type: "restore", entry: last } : { type: "reset" });
    setAskedAs(last?.mode ?? "auto");
    setUnasked(false);
  }, [repo.name]);
  useEffect(() => () => running.current?.abort(), []);

  async function send(text: string, how: Mode, keptOnly = false) {
    const asked = text.trim();
    if (!asked) return;
    running.current?.abort();
    const stop = new AbortController();
    running.current = stop;
    setAskedAs(how);
    setUnasked(false);
    dispatch({ type: "start", question: asked });
    try {
      // with Turnstile on, each question carries a fresh token. a kept answer needs none
      const key = limits?.turnstile_site_key;
      const token = key && !keptOnly ? await personToken(key) : undefined;
      if (stop.signal.aborted) return;
      await ask(
        repo.name,
        asked,
        how,
        retrieverFor(repo),
        (event) => {
          dispatch(event);
          // kept the moment it arrives, since it has been paid for
          if (event.type === "answer") setHistory(keep(load(), repo.name, repo.commit, event.answer, Date.now(), how));
        },
        stop.signal,
        token,
        keptOnly,
      );
    } catch (error) {
      if (stop.signal.aborted) return;
      // a link to a question with no kept answer: it waits in the box for the reader
      if (keptOnly && error instanceof ApiError && error.status === 404) {
        dispatch({ type: "reset" });
        setUnasked(true);
        return;
      }
      const detail =
        error instanceof ApiError || error instanceof TokenError ? error.message : "something went wrong in the page";
      dispatch({ type: "failed", detail });
    } finally {
      onAsked?.();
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

  // a shared link: its answer if one was kept, never a new question.
  // after the effect above, so it wins over the last answer on show
  useEffect(() => {
    if (!shared) return;
    onShared?.();
    setQuestion(shared.question);
    setMode(shared.mode);
    void send(shared.question, shared.mode, true);
  }, [shared]);

  function reopen(entry: Saved) {
    running.current?.abort();
    dispatch({ type: "restore", entry });
    setAskedAs(entry.mode ?? "auto");
    setUnasked(false);
    // as after asking it: the box holds the question on screen, not another one
    setQuestion(entry.answer.question);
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
          maxLength={limits?.max_question ?? 2000}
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
          <span className="muted small">{note(limits)}</span>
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

      {unasked && <p className="unasked muted small">Nobody has asked this yet. Press Ask to ask it.</p>}

      <History
        entries={earlier}
        current={state.answer && !state.running ? state.question : null}
        onShow={reopen}
        onClear={() => setHistory(forget(load(), repo.name))}
      />

      {!state.question && (
        <div className="examples">
          <span className="muted">Try</span>
          {examplesFor(repo.name).map((example) => (
            <button key={example} type="button" className="quiet" onClick={() => setQuestion(example)}>
              {example}
            </button>
          ))}
        </div>
      )}

      {state.question && <h2 className="asked">{state.question}</h2>}
      {state.saved && (
        <p className="saved muted small">
          Saved {when(state.saved.at)}. Showing it again is free.
          {state.saved.commit &&
            repo.commit &&
            state.saved.commit !== repo.commit &&
            " The repository was indexed again since then. Cited lines may have moved."}
        </p>
      )}
      <Progress state={state} />
      {state.error && (
        <p className="error" role="alert">
          {state.error}
        </p>
      )}
      {state.answer && (
        <AnswerView
          answer={state.answer}
          onOpen={onOpen}
          onPick={pick}
          link={state.running ? undefined : linkTo(repo.name, state.answer.question, askedAs)}
        />
      )}
    </div>
  );
}

function note(limits: Limits | null): string {
  if (!limits?.demo) return "Each question calls the Claude API and costs a few cents.";
  if (limits.budget_reached) return "Today's budget for questions is used up. Questions asked before still work.";
  const left = limits.asks_left_hour ?? 0;
  if (!left) return "No questions left this hour. Questions asked before still work.";
  return `${left} ${left === 1 ? "question" : "questions"} left this hour. Questions asked before are free.`;
}
