import type { Answer, Place } from "./api";

export const lines = (start: number, end: number) => (start === end ? `${start}` : `${start}-${end}`);

export const where = (place: Place) => `${place.path}:${lines(place.start, place.end)}`;

export const count = (n: number, one: string, many = `${one}s`) =>
  `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;

export function dollars(amount: number): string {
  // answers cost cents, so two decimals would round most of them to nothing
  return `$${amount.toFixed(amount < 1 ? 3 : 2)}`;
}

// an answer as plain text, each statement with the lines it cites under it
export function answerText(answer: Answer): string {
  const statements = answer.statements.map((statement, i) => {
    const cited = statement.citations
      .map((c) => where({ path: c.path, start: c.start_line, end: c.end_line }))
      .join(", ");
    return `${i + 1}. ${statement.text}${cited ? `\n   ${cited}` : ""}`;
  });
  const parts = [answer.question, "", ...statements];
  if (answer.detail) parts.push("", `Not covered: ${answer.detail}`);
  return parts.join("\n");
}

// when something happened: the time for today, the date and time before that
export function when(at: number, now = Date.now()): string {
  const then = new Date(at);
  const time: Intl.DateTimeFormatOptions = { hour: "numeric", minute: "2-digit" };
  if (then.toDateString() === new Date(now).toDateString())
    return `today, ${then.toLocaleTimeString("en-US", time)}`;
  return then.toLocaleString("en-US", { month: "short", day: "numeric", ...time });
}

export type Piece = { text: string; code: boolean };

// split a statement into prose and the names it put in backticks
export function pieces(text: string): Piece[] {
  return text
    .split(/(`[^`]+`)/)
    .filter(Boolean)
    .map((part) =>
      part.length > 2 && part.startsWith("`") && part.endsWith("`")
        ? { text: part.slice(1, -1), code: true }
        : { text: part, code: false },
    );
}
