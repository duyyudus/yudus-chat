import { describe, expect, it } from "vitest";
import { parseSse } from "./sse";

function streamOf(chunks: string[]): ReadableStream<Uint8Array> {
  const enc = new TextEncoder();
  return new ReadableStream({
    start(c) {
      for (const ch of chunks) c.enqueue(enc.encode(ch));
      c.close();
    },
  });
}

async function collect(chunks: string[]) {
  const out = [];
  for await (const ev of parseSse(streamOf(chunks))) out.push(ev);
  return out;
}

describe("parseSse", () => {
  it("parses named events", async () => {
    expect(await collect(['event: a\ndata: {"x":1}\n\nevent: b\ndata: 2\n\n'])).toEqual([
      { event: "a", data: '{"x":1}' },
      { event: "b", data: "2" },
    ]);
  });

  it("handles events split at every byte", async () => {
    const text = 'event: content_delta\ndata: {"text":"héllo"}\n\nevent: done\ndata: {}\n\n';
    const bytes = new TextEncoder().encode(text);
    const stream = new ReadableStream<Uint8Array>({
      start(c) {
        for (const b of bytes) c.enqueue(new Uint8Array([b]));
        c.close();
      },
    });
    const out = [];
    for await (const ev of parseSse(stream)) out.push(ev);
    expect(out).toEqual([
      { event: "content_delta", data: '{"text":"héllo"}' },
      { event: "done", data: "{}" },
    ]);
  });

  it("joins multi-line data, skips comments, defaults to 'message', flushes the tail", async () => {
    expect(await collect([": ping\n\ndata: a\ndata: b\n\nevent: last\ndata: z"])).toEqual([
      { event: "message", data: "a\nb" },
      { event: "last", data: "z" },
    ]);
  });

  it("accepts CRLF line endings", async () => {
    expect(await collect(["event: a\r\ndata: 1\r\n\r\n"])).toEqual([{ event: "a", data: "1" }]);
  });
});
