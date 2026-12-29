// Server-sent events read from a `fetch` response, for streams `EventSource` can't open: it only sends GET, and curator
// and darkroom stream from POST.

export interface SseFrame {
  /** The frame's `event:` name, or `message` when it has none. */
  event: string;
  /** The frame's `data:` lines, parsed as JSON. */
  data: unknown;
}

/**
 * Read a stream to its end, calling `onFrame` for each frame as it arrives.
 *
 * - Lines may end in LF, CRLF or a lone CR, split across chunks anywhere.
 * - A frame whose data isn't JSON (a keep-alive, a proxy's note) is skipped. An `error` frame's text is kept instead, as
 *   `{ detail: text }`, so the failure is still reported.
 * - A last frame with no blank line after it is delivered. One cut off mid-JSON is skipped like any other non-JSON.
 * - `onFrame` may throw to stop early. The stream is cancelled and its lock released however reading ends, so a failed
 *   one doesn't hold its connection.
 */
export async function readSse(body: ReadableStream<Uint8Array>, onFrame: (frame: SseFrame) => void): Promise<void> {
  let event = "";
  let data: string[] = [];

  const endFrame = () => {
    const frame = { event: event || "message", text: data.join("\n"), empty: data.length === 0 };
    event = "";
    data = [];
    if (frame.empty) return;
    let parsed: unknown;
    try {
      parsed = JSON.parse(frame.text);
    } catch {
      if (frame.event !== "error") return;
      parsed = { detail: frame.text };
    }
    onFrame({ event: frame.event, data: parsed });
  };

  const endLine = (line: string) => {
    if (line === "") return endFrame();
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    const value = colon === -1 ? "" : line.slice(colon + 1).replace(/^ /, "");
    if (field === "event") event = value.trim();
    else if (field === "data") data.push(value);
    // `id`, `retry` and comments (an empty field name) are not used.
  };

  let partial = "";
  // A CR ends its line at once. If the next chunk starts with an LF, that LF is the rest of a CRLF, not another line end.
  let afterCr = false;
  const feed = (chunk: string) => {
    if (chunk === "") return;
    const lines = (afterCr && chunk.startsWith("\n") ? chunk.slice(1) : chunk).split(/\r\n|\r|\n/);
    afterCr = chunk.endsWith("\r");
    const last = lines.pop() ?? "";
    for (const line of lines) {
      const whole = partial + line;
      partial = "";
      endLine(whole);
    }
    partial += last;
  };

  const reader = body.getReader();
  const decoder = new TextDecoder();
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      feed(decoder.decode(value, { stream: true }));
    }
    feed(decoder.decode());
    if (partial) endLine(partial);
    endFrame();
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
