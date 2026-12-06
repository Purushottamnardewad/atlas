// Colours for the source panel. Atlas indexes Python and TypeScript, so those
// two get a small tokenizer each; any other file is shown plain. This is not a
// parser: it knows strings, comments, numbers, keywords and the names that
// follow def, class and the like, which is what an editor's colours show.

export type Kind =
  | "keyword"
  | "string"
  | "doc"
  | "comment"
  | "number"
  | "type"
  | "typedecl"
  | "decl"
  | "builtin"
  | "attr";

export interface Token {
  text: string;
  kind?: Kind;
}

export type Language = "python" | "typescript";

const TYPESCRIPT = [".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"];

export function languageOf(path: string): Language | null {
  const dot = path.lastIndexOf(".");
  if (dot === -1) return null;
  const suffix = path.slice(dot).toLowerCase();
  if (suffix === ".py" || suffix === ".pyi") return "python";
  return TYPESCRIPT.includes(suffix) ? "typescript" : null;
}

/**
 * One list of tokens for each line. fromTop says the lines start at the top of
 * the file; when they do not, the first line may be in the middle of a
 * docstring or a block comment, and that is guessed from what comes after.
 */
export function highlight(lines: string[], language: Language | null, fromTop: boolean): Token[][] {
  if (!language) return lines.map((text) => (text ? [{ text }] : []));
  const text = lines.join("\n");
  const tokens =
    language === "python"
      ? python(text, fromTop ? null : pythonOpening(lines))
      : typescript(text, !fromTop && startsInComment(text));
  return split(tokens, lines.length);
}

// ---------- python ----------

const PY_KEYWORDS = new Set(
  (
    "and as assert async await break class continue def del elif else except finally for from " +
    "global if import in is lambda nonlocal not or pass raise return try while with yield " +
    "None True False self cls"
  ).split(" "),
);

// coloured only when called, since names like id, type and list are often variables
const PY_BUILTINS = new Set(
  (
    "abs all any bool bytes callable chr classmethod dict dir divmod enumerate filter float " +
    "format frozenset getattr hasattr hash id int isinstance issubclass iter len list map max " +
    "min next object open ord print property range repr reversed round set setattr slice " +
    "sorted staticmethod str sum super tuple type vars zip"
  ).split(" "),
);

type Triple = '"""' | "'''";

function python(text: string, inside: Triple | null): Token[] {
  const out = new Tokens();
  let i = 0;
  if (inside) {
    i = closeTriple(text, 0, inside);
    out.add(text.slice(0, i), "doc");
  }
  // the keyword whose name comes next
  let naming: "def" | "class" | null = null;
  while (i < text.length) {
    const c = text[i]!;
    if (c === " " || c === "\t" || c === "\n") {
      out.add(c);
      i++;
      continue;
    }
    const wordBefore = i > 0 && /\w/.test(text[i - 1]!);
    const next = naming;
    naming = null;
    let m: string | null;

    if ((m = match(/#[^\n]*/y, text, i))) {
      out.add(m, "comment");
      i += m.length;
    } else if (!wordBefore && (m = match(/[rRbBuUfF]{0,2}("""|'''|"|')/y, text, i))) {
      const quote = m.replace(/^[a-zA-Z]+/, "");
      const end =
        quote.length === 3
          ? closeTriple(text, i + m.length, quote as Triple)
          : closeSingle(text, i + m.length, quote);
      // a triple-quoted string that is a statement of its own is a docstring
      const doc = quote.length === 3 && blankBefore(text, i);
      out.add(text.slice(i, end), doc ? "doc" : "string");
      i = end;
    } else if (
      !wordBefore &&
      (m = match(/(?:0[xXoObB][\da-fA-F_]+|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?[jJ]?)/y, text, i))
    ) {
      out.add(m, "number");
      i += m.length;
    } else if (c === "@" && blankBefore(text, i) && (m = match(/@[\w.]+/y, text, i))) {
      out.add(m, "attr");
      i += m.length;
    } else if ((m = match(/[A-Za-z_]\w*/y, text, i))) {
      out.add(m, wordKind(m, next, text, i, PY_KEYWORDS, PY_BUILTINS));
      if (m === "def" || m === "class") naming = m;
      i += m.length;
    } else {
      out.add(c);
      i++;
    }
  }
  return out.list;
}

function closeTriple(text: string, from: number, quote: Triple): number {
  for (let j = from; j < text.length; j++) {
    if (text[j] === "\\") j++;
    else if (text.startsWith(quote, j)) return j + 3;
  }
  return text.length;
}

// Whether the lines start inside a triple-quoted string, from how the first
// triple quote in them looks. "text."""  closes one; x = """ and """Text open one.
function pythonOpening(lines: string[]): Triple | null {
  for (let n = 0; n < lines.length; n++) {
    const line = lines[n]!;
    const found = /"""|'''/.exec(line);
    if (!found) continue;
    const hash = line.indexOf("#");
    if (hash !== -1 && hash < found.index) continue;
    const before = line.slice(0, found.index).trim();
    const after = line.slice(found.index + 3).trim();
    let closes: boolean;
    if (before) closes = !/(?:[=([{,:+]|\breturn|\byield|(?:^|\W)[rRbBuUfF]{1,2})$/.test(before);
    else if (after) closes = /^[),\].]/.test(after);
    else {
      // alone on its line: an opener follows a line that leads into it
      const prev = lines
        .slice(0, n)
        .reverse()
        .find((l) => l.trim());
      closes = prev !== undefined && !/[:=([,]\s*$/.test(prev);
    }
    return closes ? (found[0] as Triple) : null;
  }
  return null;
}

// ---------- typescript ----------

const TS_KEYWORDS = new Set(
  (
    "abstract as async await break case catch class const constructor continue debugger declare " +
    "default delete do else enum export extends false finally for from function get if implements " +
    "import in infer instanceof interface is keyof let module namespace new null of override " +
    "private protected public readonly return satisfies set static super switch this throw true " +
    "try type typeof undefined unique var void while with yield"
  ).split(" "),
);

const TS_TYPES = new Set("any bigint boolean never number object string symbol unknown".split(" "));

function typescript(text: string, inComment: boolean): Token[] {
  const out = new Tokens();
  let i = 0;
  if (inComment) {
    i = text.indexOf("*/") + 2;
    out.add(text.slice(0, i), "comment");
  }
  let naming: string | null = null;
  while (i < text.length) {
    const c = text[i]!;
    if (c === " " || c === "\t" || c === "\n") {
      out.add(c);
      i++;
      continue;
    }
    const wordBefore = i > 0 && /[\w$]/.test(text[i - 1]!);
    const next = naming;
    naming = null;
    let m: string | null;

    if ((m = match(/\/\/[^\n]*/y, text, i))) {
      out.add(m, "comment");
      i += m.length;
    } else if (text.startsWith("/*", i)) {
      const close = text.indexOf("*/", i + 2);
      const end = close === -1 ? text.length : close + 2;
      out.add(text.slice(i, end), "comment");
      i = end;
    } else if (c === '"' || c === "'") {
      const end = closeSingle(text, i + 1, c);
      out.add(text.slice(i, end), "string");
      i = end;
    } else if (c === "`") {
      // the whole template, ${} and all, is coloured as a string
      let j = i + 1;
      while (j < text.length && text[j] !== "`") j += text[j] === "\\" ? 2 : 1;
      const end = Math.min(j + 1, text.length);
      out.add(text.slice(i, end), "string");
      i = end;
    } else if (
      !wordBefore &&
      (m = match(/(?:0[xXoObB][\da-fA-F_]+n?|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?n?)/y, text, i))
    ) {
      out.add(m, "number");
      i += m.length;
    } else if (c === "@" && (m = match(/@[\w$.]+/y, text, i))) {
      out.add(m, "attr");
      i += m.length;
    } else if ((m = match(/[A-Za-z_$][\w$]*/y, text, i))) {
      const kind =
        next === "function"
          ? "decl"
          : next
            ? "typedecl"
            : !afterDot(text, i) && TS_TYPES.has(m)
              ? "type"
              : wordKind(m, null, text, i, TS_KEYWORDS, null);
      out.add(m, kind);
      if (/^(function|class|interface|type|enum|namespace)$/.test(m) && kind === "keyword") naming = m;
      i += m.length;
    } else {
      out.add(c);
      i++;
    }
  }
  return out.list;
}

// a */ before any /* means the lines start inside a block comment
function startsInComment(text: string): boolean {
  const close = text.indexOf("*/");
  if (close === -1) return false;
  const open = text.indexOf("/*");
  return open === -1 || close < open;
}

// ---------- shared ----------

function wordKind(
  word: string,
  naming: string | null,
  text: string,
  at: number,
  keywords: Set<string>,
  builtins: Set<string> | null,
): Kind | undefined {
  if (naming === "def") return "decl";
  if (naming === "class") return "typedecl";
  // obj.type and map.set are names, not keywords
  if (afterDot(text, at)) return /^_*[A-Z][a-z0-9]/.test(word) ? "type" : undefined;
  if (keywords.has(word)) return "keyword";
  if (builtins?.has(word) && /^\s*\(/.test(text.slice(at + word.length, at + word.length + 8))) return "builtin";
  // CamelCase is a class by convention. ALL_CAPS is a constant, and stays plain
  if (/^_*[A-Z][a-z0-9]/.test(word)) return "type";
  return undefined;
}

function afterDot(text: string, at: number): boolean {
  let j = at - 1;
  while (j >= 0 && (text[j] === " " || text[j] === "\t")) j--;
  return text[j] === "." && text[j - 1] !== ".";
}

function closeSingle(text: string, from: number, quote: string): number {
  let j = from;
  while (j < text.length && text[j] !== quote && text[j] !== "\n") j += text[j] === "\\" ? 2 : 1;
  return text[j] === quote ? j + 1 : Math.min(j, text.length);
}

function blankBefore(text: string, at: number): boolean {
  const start = text.lastIndexOf("\n", at - 1) + 1;
  return text.slice(start, at).trim() === "";
}

function match(pattern: RegExp, text: string, at: number): string | null {
  pattern.lastIndex = at;
  return pattern.exec(text)?.[0] ?? null;
}

class Tokens {
  list: Token[] = [];

  add(text: string, kind?: Kind) {
    const last = this.list[this.list.length - 1];
    if (last && last.kind === kind) last.text += text;
    else this.list.push(kind ? { text, kind } : { text });
  }
}

function split(tokens: Token[], count: number): Token[][] {
  let current: Token[] = [];
  const lines = [current];
  for (const token of tokens) {
    token.text.split("\n").forEach((part, k) => {
      if (k > 0) lines.push((current = []));
      if (part) current.push(token.kind ? { text: part, kind: token.kind } : { text: part });
    });
  }
  while (lines.length < count) lines.push([]);
  return lines;
}
