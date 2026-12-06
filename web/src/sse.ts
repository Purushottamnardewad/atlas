// A small reader for server-sent events.
//
// EventSource can only GET, and asking a question is a POST, so the stream is
// read with fetch and split into events here.

export interface ServerEvent {
  event: string;
  data: string;
}

export class EventParser {
  private buffer = "";

  constructor(private readonly onEvent: (event: ServerEvent) => void) {}

  // chunks can end anywhere, including in the middle of a line
  feed(chunk: string): void {
    this.buffer += chunk;
    const blocks = this.buffer.split(/\r?\n\r?\n/);
    // the last piece is not finished until its blank line arrives
    this.buffer = blocks.pop() ?? "";
    for (const block of blocks) this.emit(block);
  }

  private emit(block: string): void {
    let event = "message";
    const data: string[] = [];
    for (const line of block.split(/\r?\n/)) {
      if (!line || line.startsWith(":")) continue;
      const colon = line.indexOf(":");
      const field = colon === -1 ? line : line.slice(0, colon);
      let value = colon === -1 ? "" : line.slice(colon + 1);
      if (value.startsWith(" ")) value = value.slice(1);
      if (field === "event") event = value;
      else if (field === "data") data.push(value);
    }
    if (data.length) this.onEvent({ event, data: data.join("\n") });
  }
}
