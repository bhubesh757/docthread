import { describe, expect, it } from "vitest";
import { parseData, readSSE, SSEParser, type RawSSE } from "./sse";

const enc = new TextEncoder();
const STREAM = enc.encode(
  'event: meta\ndata: {"request_id":"req_1","session_id":"s_1"}\n\n' +
    'event: token\ndata: {"text":"Hello "}\n\n' +
    ": keep-alive\n\n" +
    'event: token\ndata: {"text":"wörld ✓"}\n\n' +
    'event: done\ndata: {"answer":"Hello wörld","citations":[]}\n\n',
);

function parseChunks(chunks: Uint8Array[]): RawSSE[] {
  const p = new SSEParser();
  const out = chunks.flatMap((c) => p.feed(c));
  return [...out, ...p.flush()];
}

describe("SSEParser", () => {
  it("parses a whole stream into events", () => {
    const events = parseChunks([STREAM]);
    expect(events.map((e) => e.event)).toEqual(["meta", "token", "token", "done"]);
    expect(parseData(events[2])).toEqual({ text: "wörld ✓" });
  });

  it("gives identical events for every two-way split, including inside multi-byte characters", () => {
    const whole = parseChunks([STREAM]);
    for (let i = 1; i < STREAM.length; i++) {
      expect(parseChunks([STREAM.slice(0, i), STREAM.slice(i)])).toEqual(whole);
    }
  });

  it("handles one-byte chunks", () => {
    const chunks = Array.from(STREAM, (b) => new Uint8Array([b]));
    expect(parseChunks(chunks)).toEqual(parseChunks([STREAM]));
  });

  it("supports CRLF, multi-line data, ids and a missing trailing blank line", () => {
    const events = parseChunks([enc.encode("id: 7\r\nevent: token\r\ndata: a\r\ndata: b\r\n\r\nevent: done\ndata: {}")]);
    expect(events[0]).toEqual({ event: "token", data: "a\nb", id: "7" });
    expect(events[1].event).toBe("done");
  });

  it("defaults the event name to message and keeps non-JSON data as text", () => {
    const [ev] = parseChunks([enc.encode("data: plain\n\n")]);
    expect(ev.event).toBe("message");
    expect(parseData(ev)).toBe("plain");
  });

  it("reads a ReadableStream", async () => {
    const body = new ReadableStream<Uint8Array>({
      start(c) {
        c.enqueue(STREAM.slice(0, 10));
        c.enqueue(STREAM.slice(10));
        c.close();
      },
    });
    const names: string[] = [];
    for await (const ev of readSSE(body)) names.push(ev.event);
    expect(names).toEqual(["meta", "token", "token", "done"]);
  });
});
