import { expect, test } from "vitest";
import { count, dollars, lines, pieces, when } from "./format";

test("a statement splits into prose and backticked names", () => {
  expect(pieces("`save` calls `save_base` first.")).toEqual([
    { text: "save", code: true },
    { text: " calls ", code: false },
    { text: "save_base", code: true },
    { text: " first.", code: false },
  ]);
});

test("a lone backtick stays as it is", () => {
  expect(pieces("a ` b")).toEqual([{ text: "a ` b", code: false }]);
});

test("small things read right", () => {
  expect(lines(12, 12)).toBe("12");
  expect(lines(12, 20)).toBe("12-20");
  expect(count(1, "file")).toBe("1 file");
  expect(count(2846, "file")).toBe("2,846 files");
  expect(dollars(0.0462)).toBe("$0.046");
  expect(dollars(2.06)).toBe("$2.06");
});

test("times say today, and the date before that", () => {
  const now = new Date(2026, 11, 7, 15, 0).getTime();
  expect(when(new Date(2026, 11, 7, 9, 5).getTime(), now)).toBe("today, 9:05 AM");
  expect(when(new Date(2026, 11, 6, 21, 30).getTime(), now)).toBe("Dec 6, 9:30 PM");
});
