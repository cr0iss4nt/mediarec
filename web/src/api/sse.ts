export interface RawSSE {
  event: string;
  data: string;
}

export async function* parseSSE(
  stream: ReadableStream<Uint8Array>,
): AsyncGenerator<RawSSE> {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  const flush = (block: string): RawSSE | null => {
    let event = "message";
    const data: string[] = [];
    for (const line of block.split("\n")) {
      if (line === "" || line.startsWith(":")) continue;
      const idx = line.indexOf(":");
      const field = idx === -1 ? line : line.slice(0, idx);
      let value = idx === -1 ? "" : line.slice(idx + 1);
      if (value.startsWith(" ")) value = value.slice(1);
      if (field === "event") event = value;
      else if (field === "data") data.push(value);
    }
    return data.length ? { event, data: data.join("\n") } : null;
  };

  try {
    for (;;) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value, { stream: !done }).replace(/\r\n?/g, "\n");
      let sep: number;
      while ((sep = buffer.indexOf("\n\n")) !== -1) {
        const parsed = flush(buffer.slice(0, sep));
        buffer = buffer.slice(sep + 2);
        if (parsed) yield parsed;
      }
      if (done) break;
    }
    const tail = flush(buffer);
    if (tail) yield tail;
  } finally {
    reader.releaseLock();
  }
}
