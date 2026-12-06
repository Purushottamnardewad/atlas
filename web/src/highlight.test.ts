import { expect, test } from "vitest";
import { highlight, languageOf, type Kind, type Token } from "./highlight";

// each line as [text, kind] pairs, plain text marked "-"
const show = (lines: Token[][]) => lines.map((line) => line.map((t) => [t.text, t.kind ?? "-"]));
const kinds = (lines: Token[][], kind: Kind) => lines.flat().filter((t) => t.kind === kind).map((t) => t.text);

test("the language comes from the file's suffix", () => {
  expect(languageOf("django/db/models/base.py")).toBe("python");
  expect(languageOf("src/app.tsx")).toBe("typescript");
  expect(languageOf("README.md")).toBeNull();
  expect(languageOf("Makefile")).toBeNull();
});

test("python: keywords, names being defined, strings, numbers and comments", () => {
  const lines = highlight(
    [
      "@cached_property",
      "def save(self, force=False):  # writes the row",
      "    if len(self.name) > 0x10:",
      '        raise ValueError("too long")',
    ],
    "python",
    true,
  );
  expect(show(lines)[0]).toEqual([["@cached_property", "attr"]]);
  expect(show(lines)[1]).toEqual([
    ["def", "keyword"],
    [" ", "-"],
    ["save", "decl"],
    ["(", "-"],
    ["self", "keyword"],
    [", force=", "-"],
    ["False", "keyword"],
    ["):  ", "-"],
    ["# writes the row", "comment"],
  ]);
  expect(kinds(lines, "builtin")).toEqual(["len"]);
  expect(kinds(lines, "number")).toEqual(["0x10"]);
  expect(kinds(lines, "type")).toEqual(["ValueError"]);
  expect(kinds(lines, "string")).toEqual(['"too long"']);
});

test("python: a name after a dot is a name, and a builtin only when called", () => {
  const lines = highlight(["field.type = type", "x = list(field.set)"], "python", true);
  expect(kinds(lines, "keyword")).toEqual([]);
  expect(kinds(lines, "builtin")).toEqual(["list"]);
});

test("python: a docstring is coloured on every line it covers", () => {
  const lines = highlight(["class Model:", '    """', "    The base class.", '    """', "    x = 1"], "python", true);
  expect(kinds(lines, "typedecl")).toEqual(["Model"]);
  expect(show(lines).slice(1, 4)).toEqual([
    [["    ", "-"], ['"""', "doc"]],
    [["    The base class.", "doc"]],
    [['    """', "doc"]],
  ]);
  expect(kinds(lines, "number")).toEqual(["1"]);
});

test("python: lines that start inside a docstring", () => {
  const lines = highlight(["    the rest of the docstring.", '    """', "    return x"], "python", false);
  expect(show(lines)[0]).toEqual([["    the rest of the docstring.", "doc"]]);
  expect(kinds(lines, "keyword")).toEqual(["return"]);

  // and ones that start on the code before one
  const opening = highlight(["def f():", '    """Say what f does."""', "    return 1"], "python", false);
  expect(kinds(opening, "doc")).toEqual(['"""Say what f does."""']);
  expect(kinds(opening, "decl")).toEqual(["f"]);
});

test("typescript: types, declarations, templates across lines and comments", () => {
  const lines = highlight(
    [
      "export function where(place: Place): string {",
      "  const label = `${place.path}",
      "  more` // the label",
      "  return map.set(label, 2n);",
      "}",
      "interface Place {}",
    ],
    "typescript",
    true,
  );
  expect(kinds(lines, "decl")).toEqual(["where"]);
  expect(kinds(lines, "type")).toEqual(["Place", "string"]);
  expect(kinds(lines, "string")).toEqual(["`${place.path}", "  more`"]);
  expect(kinds(lines, "comment")).toEqual(["// the label"]);
  expect(kinds(lines, "number")).toEqual(["2n"]);
  expect(kinds(lines, "typedecl")).toEqual(["Place"]);
  // set after a dot is a method, not the keyword
  expect(kinds(lines, "keyword")).toEqual(["export", "function", "const", "return", "interface"]);
});

test("typescript: lines that start inside a block comment", () => {
  const lines = highlight([" * the rest of a doc comment", " */", "const x = 1;"], "typescript", false);
  expect(kinds(lines, "comment")).toEqual([" * the rest of a doc comment", " */"]);
  expect(kinds(lines, "keyword")).toEqual(["const"]);
});

test("other files are plain, and every line is kept", () => {
  expect(highlight(["# Title", "", "text"], null, true)).toEqual([[{ text: "# Title" }], [], [{ text: "text" }]]);
  expect(highlight(["x = 1", ""], "python", true)).toHaveLength(2);
});
