// Incremental Server-Sent Events parser. Network chunks can split an event anywhere, even inside a
// multi-byte UTF-8 character, so we decode with `stream: true` and only emit complete events.

export interface RawSSE {
  event: string;
  data: string;
  id?: string;
}

export class SSEParser {
  private decoder = new TextDecoder("utf-8");
  private buffer = "";
  private eventName = "";
  private dataLines: string[] = [];
  private lastId: string | undefined;

  /** Feed a chunk (bytes or text); returns every event completed by it. */
  feed(chunk: Uint8Array | string): RawSSE[] {
    const text = typeof chunk === "string" ? chunk : this.decoder.decode(chunk, { stream: true });
    this.buffer += text.replace(/\r\n?/g, "\n");
    const out: RawSSE[] = [];
    let nl = this.buffer.indexOf("\n");
    while (nl !== -1) {
      const line = this.buffer.slice(0, nl);
      this.buffer = this.buffer.slice(nl + 1);
      const ev = this.line(line);
      if (ev) out.push(ev);
      nl = this.buffer.indexOf("\n");
    }
    return out;
  }

  /** Flush at end of stream (handles a missing trailing blank line). */
  flush(): RawSSE[] {
    this.buffer += this.decoder.decode();
    const out: RawSSE[] = [];
    if (this.buffer) {
      const ev = this.line(this.buffer);
      this.buffer = "";
      if (ev) out.push(ev);
    }
    const last = this.line("");
    if (last) out.push(last);
    return out;
  }

  private line(line: string): RawSSE | null {
    if (line === "") return this.dispatch();
    if (line.startsWith(":")) return null; // comment / keep-alive
    const idx = line.indexOf(":");
    const field = idx === -1 ? line : line.slice(0, idx);
    let value = idx === -1 ? "" : line.slice(idx + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") this.eventName = value;
    else if (field === "data") this.dataLines.push(value);
    else if (field === "id") this.lastId = value;
    return null;
  }

  private dispatch(): RawSSE | null {
    if (!this.dataLines.length && !this.eventName) return null;
    const ev: RawSSE = { event: this.eventName || "message", data: this.dataLines.join("\n") };
    if (this.lastId !== undefined) ev.id = this.lastId;
    this.eventName = "";
    this.dataLines = [];
    return ev;
  }
}

/** Parse the JSON payload of an event; returns the raw string if it is not JSON. */
export function parseData(raw: RawSSE): unknown {
  if (!raw.data) return {};
  try {
    return JSON.parse(raw.data);
  } catch {
    return raw.data;
  }
}

/** Read a fetch body stream and yield parsed events until it ends or the signal aborts. */
export async function* readSSE(body: ReadableStream<Uint8Array>): AsyncGenerator<RawSSE> {
  const parser = new SSEParser();
  const reader = body.getReader();
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      if (value) yield* parser.feed(value);
    }
    yield* parser.flush();
  } finally {
    reader.releaseLock();
  }
}
