import { describe, expect, it } from "vitest";
import { ERROR_CODES, STATUS_CODES, errorText, statusText } from "../i18n";
import { parseSSE } from "./sse";

function streamOf(chunks: string[]): ReadableStream<Uint8Array> {
  const enc = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const c of chunks) controller.enqueue(enc.encode(c));
      controller.close();
    },
  });
}

async function collect(chunks: string[]) {
  const out = [];
  for await (const ev of parseSSE(streamOf(chunks))) out.push(ev);
  return out;
}

describe("parseSSE", () => {
  it("parses events split across chunks", async () => {
    const out = await collect(['event: status\nda', 'ta: {"a":1}\n\nevent: result\ndata: {"b":', "2}\n\n"]);
    expect(out).toEqual([
      { event: "status", data: '{"a":1}' },
      { event: "result", data: '{"b":2}' },
    ]);
  });

  it("handles CRLF, comments and keepalives", async () => {
    const out = await collect([": keepalive\r\n\r\nevent: status\r\ndata: x\r\n\r\n"]);
    expect(out).toEqual([{ event: "status", data: "x" }]);
  });

  it("joins multi-line data and flushes a trailing event", async () => {
    const out = await collect(["data: a\ndata: b\n\nevent: result\ndata: z"]);
    expect(out).toEqual([
      { event: "message", data: "a\nb" },
      { event: "result", data: "z" },
    ]);
  });

  it("keeps multi-byte characters split across chunks intact", async () => {
    const bytes = new TextEncoder().encode('event: status\ndata: "Дюна"\n\n');
    const stream = new ReadableStream<Uint8Array>({
      start(c) {
        c.enqueue(bytes.slice(0, 25));
        c.enqueue(bytes.slice(25));
        c.close();
      },
    });
    const out = [];
    for await (const ev of parseSSE(stream)) out.push(ev);
    expect(out[0].data).toBe('"Дюна"');
  });
});

describe("i18n", () => {
  it("has a text for every status and error code in both languages", () => {
    for (const code of STATUS_CODES) {
      for (const lang of ["en", "ru"] as const) {
        const text = statusText(lang, { stage: "x", code, params: { source: "wikidata", title: "T", sources: ["wikidata"], medium: "book" } });
        expect(text).not.toBe(code);
      }
    }
    for (const code of ERROR_CODES) {
      expect(errorText("en", code)).toBeTruthy();
      expect(errorText("ru", code)).toBeTruthy();
    }
  });

  it("falls back to the code for unknown status codes", () => {
    expect(statusText("en", { stage: "x", code: "unknown.code" })).toBe("unknown.code");
  });

  it("covers every status code the backend emits", () => {
    const backend = [
      "parsing.extracting", "parsing.escalated", "resolving.titles", "lookup.searching",
      "lookup.found", "lookup.not_found", "retrieving.medium", "ranking.diversified",
      "ranking.llm_fallback", "writing.explaining",
    ];
    for (const c of backend) expect(STATUS_CODES).toContain(c);
  });
});
