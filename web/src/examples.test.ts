import { expect, test } from "vitest";
import { examplesFor } from "./examples";

test("each demo repo has its own examples", () => {
  expect(examplesFor("django")[0]).toBe("Where is the session cookie set?");
  expect(examplesFor("hono")).toContain("What depends on HTTPException?");
  expect(examplesFor("httpx")).toContain("How does the client follow redirects?");
});

test("any other repo gets questions that fit most codebases", () => {
  expect(examplesFor("someones-app")).toEqual([
    "Where does the program start?",
    "How are errors handled?",
    "How is configuration loaded?",
  ]);
});
