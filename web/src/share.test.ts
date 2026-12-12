import { afterEach, expect, test } from "vitest";
import { forgetShared, linkTo, readShared } from "./share";

afterEach(() => window.history.replaceState(null, "", "/"));

test("a link names a repo and a question, and asks as auto unless it says otherwise", () => {
  expect(readShared("?repo=django&q=Where+is+the+session+cookie+set%3F")).toEqual({
    repo: "django",
    question: "Where is the session cookie set?",
    mode: "auto",
  });
  expect(readShared("?repo=httpx&q=What+depends+on+Timeout%3F&mode=impact")?.mode).toBe("impact");
});

test("a link without both, or with a mode nobody knows, is read safely", () => {
  expect(readShared("")).toBeNull();
  expect(readShared("?repo=django")).toBeNull();
  expect(readShared("?repo=django&q=++")).toBeNull();
  expect(readShared("?repo=django&q=x&mode=delete")?.mode).toBe("auto");
  expect(readShared(`?repo=django&q=${"a".repeat(3000)}`)?.question).toHaveLength(2000);
});

test("a link made for an answer reads back as the same question", () => {
  window.history.replaceState(null, "", "/atlas/");
  const link = new URL(linkTo("django", "What depends on get_user_model?", "impact"));
  expect(link.pathname).toBe("/atlas/");
  expect(readShared(link.search)).toEqual({ repo: "django", question: "What depends on get_user_model?", mode: "impact" });
  expect(new URL(linkTo("django", "a", "auto")).searchParams.has("mode")).toBe(false);
});

test("once read, the question leaves the address and anything else stays", () => {
  window.history.replaceState(null, "", "/atlas/?repo=django&q=x&mode=search&utm_source=cv#top");
  forgetShared();
  expect(window.location.pathname + window.location.search + window.location.hash).toBe("/atlas/?utm_source=cv#top");
});
