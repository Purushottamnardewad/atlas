import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Answer } from "./api";
import { forget, keep, load } from "./history";

const answer = (question: string): Answer => ({
  question,
  mode: "search",
  status: "answered",
  reason: null,
  detail: "",
  statements: [],
  dropped: 0,
  repaired: false,
  excerpts: [],
  fetched: [],
  similarity: 0.8,
  target: null,
  dependents: [],
  candidates: [],
  usage: { model: "m", calls: 1, input_tokens: 1, output_tokens: 1, cost_usd: 0.05 },
});

beforeEach(() => localStorage.clear());
afterEach(() => vi.restoreAllMocks());

test("an answer kept is there after a reload, newest first", () => {
  keep(load(), "django", "abc", answer("one"), 1);
  keep(load(), "django", "abc", answer("two"), 2);
  const list = load();
  expect(list.map((e) => e.answer.question)).toEqual(["two", "one"]);
  expect(list[0]).toMatchObject({ repo: "django", commit: "abc", at: 2 });
});

test("the same question asked again replaces the old answer, in that repo only", () => {
  keep(load(), "django", "abc", answer("same"), 1);
  keep(load(), "httpx", "def", answer("same"), 2);
  keep(load(), "django", "abc", answer("same"), 3);
  expect(load().map((e) => [e.repo, e.at])).toEqual([
    ["django", 3],
    ["httpx", 2],
  ]);
});

test("only the newest hundred are kept", () => {
  let list = load();
  for (let i = 0; i < 105; i++) list = keep(list, "django", null, answer(`q${i}`), i);
  expect(load()).toHaveLength(100);
  expect(load()[0]?.answer.question).toBe("q104");
});

test("clearing one repo leaves the others", () => {
  keep(load(), "django", null, answer("a"), 1);
  keep(load(), "httpx", null, answer("b"), 2);
  forget(load(), "django");
  expect(load().map((e) => e.repo)).toEqual(["httpx"]);
});

test("unreadable storage starts again instead of breaking the page", () => {
  localStorage.setItem("atlas.history", "{not json");
  expect(load()).toEqual([]);
  localStorage.setItem("atlas.history", JSON.stringify([{ repo: "django" }, null, 5]));
  expect(load()).toEqual([]);
});

test("when storage is full the oldest answers are dropped to make room", () => {
  const real = Storage.prototype.setItem;
  // pretend the browser holds two answers at most
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
    if (key === "atlas.history" && JSON.parse(value).length > 2) throw new DOMException("full", "QuotaExceededError");
    real.call(this, key, value);
  });
  let list = load();
  for (const q of ["a", "b", "c"]) list = keep(list, "django", null, answer(q));
  expect(load().map((e) => e.answer.question)).toEqual(["c", "b"]);
  // the page still has all three until it is reloaded
  expect(list).toHaveLength(3);
});
