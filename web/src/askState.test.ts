import { expect, test } from "vitest";
import type { Answer, AskEvent } from "./api";
import { idle, reduce, type AskAction } from "./askState";

const run = (...actions: AskAction[]) => actions.reduce(reduce, idle);

const checked = (attempt: number, passed: boolean): AskEvent => ({
  type: "checked",
  attempt,
  statements: 3,
  citations: 4,
  failed_citations: passed ? 0 : 1,
  flagged_statements: 0,
  passed,
});

test("a draft that fails the check is followed by a second attempt", () => {
  const state = run(
    { type: "start", question: "where?" },
    { type: "routed", mode: "search", target: null },
    { type: "retrieved", excerpts: [], similarity: 0.8, dependents: 0 },
    { type: "writing", attempt: 1, model: "m" },
    checked(1, false),
    { type: "writing", attempt: 2, model: "m" },
  );
  expect(state.running).toBe(true);
  expect(state.attempts.map((a) => a.checked?.passed)).toEqual([false, undefined]);

  const done = reduce(reduce(state, checked(2, true)), { type: "answer", answer: {} as Answer });
  expect(done.running).toBe(false);
  expect(done.attempts[1]?.checked?.passed).toBe(true);
});

test("a draft that asks for more code is replaced by the next attempt", () => {
  const state = run(
    { type: "start", question: "where?" },
    { type: "writing", attempt: 1, model: "m" },
    { type: "fetched", symbols: ["shop.pricing.tax"] },
    { type: "writing", attempt: 2, model: "m" },
    checked(2, true),
  );
  expect(state.attempts.map((a) => a.fetched)).toEqual([["shop.pricing.tax"], undefined]);
  // the first draft was never checked. the verdict belongs to the second
  expect(state.attempts.map((a) => a.checked?.passed)).toEqual([undefined, true]);
});

test("a new question forgets the last one", () => {
  const state = run(
    { type: "start", question: "one" },
    { type: "error", detail: "the model is down" },
    { type: "start", question: "two" },
  );
  expect(state).toEqual({ question: "two", running: true, attempts: [] });
});

test("an error stops the run and keeps what was already known", () => {
  const state = run(
    { type: "start", question: "one" },
    { type: "routed", mode: "impact", target: null },
    { type: "failed", detail: "could not reach the server" },
  );
  expect(state.running).toBe(false);
  expect(state.error).toBe("could not reach the server");
  expect(state.routed?.mode).toBe("impact");
});

test("stopping ends the run without calling it an error", () => {
  const state = run(
    { type: "start", question: "one" },
    { type: "writing", attempt: 1, model: "m" },
    { type: "stopped" },
  );
  expect(state.running).toBe(false);
  expect(state.stopped).toBe(true);
  expect(state.error).toBeUndefined();
  expect(state.attempts).toHaveLength(1);
});

test("stop does nothing once the answer is in", () => {
  const state = run({ type: "start", question: "one" }, { type: "error", detail: "down" }, { type: "stopped" });
  expect(state.stopped).toBeUndefined();
});

test("an answer from history shows with no stages and says when it was saved", () => {
  const answer = { question: "where?" } as Answer;
  const state = run(
    { type: "start", question: "other" },
    { type: "writing", attempt: 1, model: "m" },
    { type: "restore", entry: { id: "1", repo: "django", commit: "abc", at: 5, answer } },
  );
  expect(state).toEqual({ question: "where?", running: false, attempts: [], answer, saved: { at: 5, commit: "abc" } });
});
