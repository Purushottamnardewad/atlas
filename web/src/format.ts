import type { Place } from "./api";

export const lines = (start: number, end: number) => (start === end ? `${start}` : `${start}-${end}`);

export const where = (place: Place) => `${place.path}:${lines(place.start, place.end)}`;

export const count = (n: number, one: string, many = `${one}s`) =>
  `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;

export function dollars(amount: number): string {
  // answers cost cents, so two decimals would round most of them to nothing
  return `$${amount.toFixed(amount < 1 ? 3 : 2)}`;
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
