// What the ask view knows about a question at any moment. Kept apart from the
// component so the order of events can be tested without rendering anything.

import type { Answer, AskEvent, Checked, Excerpt, Sym } from "./api";

export interface Attempt {
  attempt: number;
  model: string | null;
  // missing while the model is still writing, and for a draft that was
  // replaced before it was checked
  checked?: Checked;
  // code this draft said was missing, fetched before the next attempt
  fetched?: string[];
}

export interface AskState {
  question: string;
  running: boolean;
  routed?: { mode: string; target: Sym | null };
  retrieved?: { excerpts: Excerpt[]; similarity: number | null; dependents: number };
  attempts: Attempt[];
  answer?: Answer;
  error?: string;
  // the person pressed stop before the answer came
  stopped?: boolean;
}

export type AskAction =
  | AskEvent
  | { type: "start"; question: string }
  | { type: "reset" }
  | { type: "stopped" }
  // the request itself failed, before or outside the stream
  | { type: "failed"; detail: string };

export const idle: AskState = { question: "", running: false, attempts: [] };

export function reduce(state: AskState, action: AskAction): AskState {
  switch (action.type) {
    case "start":
      return { question: action.question, running: true, attempts: [] };
    case "reset":
      return idle;
    case "stopped":
      return state.running ? { ...state, running: false, stopped: true } : state;
    case "routed":
      return { ...state, routed: { mode: action.mode, target: action.target } };
    case "retrieved":
      return {
        ...state,
        retrieved: {
          excerpts: action.excerpts,
          similarity: action.similarity,
          dependents: action.dependents,
        },
      };
    case "writing":
      return {
        ...state,
        attempts: [...state.attempts, { attempt: action.attempt, model: action.model }],
      };
    case "fetched":
      return {
        ...state,
        attempts: state.attempts.map((a, i) =>
          i === state.attempts.length - 1 ? { ...a, fetched: action.symbols } : a,
        ),
      };
    case "checked": {
      const { type: _, ...checked } = action;
      return {
        ...state,
        attempts: state.attempts.map((a) => (a.attempt === checked.attempt ? { ...a, checked } : a)),
      };
    }
    case "answer":
      return { ...state, running: false, answer: action.answer };
    case "error":
    case "failed":
      return { ...state, running: false, error: action.detail };
  }
}
