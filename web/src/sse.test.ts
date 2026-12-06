import { expect, test } from "vitest";
import { EventParser, type ServerEvent } from "./sse";

function parse(...chunks: string[]): ServerEvent[] {
  const seen: ServerEvent[] = [];
  const parser = new EventParser((event) => seen.push(event));
  for (const chunk of chunks) parser.feed(chunk);
  return seen;
}

test("reads events one after another", () => {
  expect(parse('event: routed\ndata: {"mode":"search"}\n\nevent: answer\ndata: {}\n\n')).toEqual([
    { event: "routed", data: '{"mode":"search"}' },
    { event: "answer", data: "{}" },
  ]);
});

test("waits for the rest of an event that arrives in pieces", () => {
  const seen = parse("event: wri", 'ting\ndata: {"att', 'empt":1}\n', "\nevent: checked\ndata: {}");
  // the second event has no blank line yet, so it is not finished
  expect(seen).toEqual([{ event: "writing", data: '{"attempt":1}' }]);
});

test("handles windows line endings, comments and data over several lines", () => {
  expect(parse(": keep-alive\r\n\r\nevent: x\r\ndata: one\r\ndata: two\r\n\r\n")).toEqual([
    { event: "x", data: "one\ntwo" },
  ]);
});

test("an event with no name is a message", () => {
  expect(parse("data:hello\n\n")).toEqual([{ event: "message", data: "hello" }]);
});
