// Runs against dist/, the code that is published.
import assert from "node:assert/strict";
import { test } from "node:test";

import { readSse, type SseFrame } from "../dist/sse.js";

const bytes = (text: string) => new TextEncoder().encode(text);

function stream(chunks: Uint8Array[]): ReadableStream<Uint8Array> {
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(chunk);
      controller.close();
    },
  });
}

async function read(...chunks: (string | Uint8Array)[]): Promise<SseFrame[]> {
  const seen: SseFrame[] = [];
  await readSse(stream(chunks.map((c) => (typeof c === "string" ? bytes(c) : c))), (frame) => seen.push(frame));
  return seen;
}

const A = { event: "a", data: { n: 1 } };
const B = { event: "b", data: { n: 2 } };

const CASES: [name: string, text: string, want: SseFrame[]][] = [
  ["LF", 'event: a\ndata: {"n":1}\n\nevent: b\ndata: {"n":2}\n\n', [A, B]],
  ["CRLF", 'event: a\r\ndata: {"n":1}\r\n\r\nevent: b\r\ndata: {"n":2}\r\n\r\n', [A, B]],
  ["a lone CR", 'event: a\rdata: {"n":1}\r\revent: b\rdata: {"n":2}\r\r', [A, B]],
  ["mixed line endings", 'event: a\r\ndata: {"n":1}\r\n\nevent: b\rdata: {"n":2}\n\n', [A, B]],
  ["no event name", 'data: {"n":1}\n\n', [{ event: "message", data: { n: 1 } }]],
  ["no space after the colon", 'event:a\ndata:{"n":1}\n\n', [A]],
  ["data over several lines", 'event: a\ndata: {"n":\ndata: 1}\n\n', [A]],
  ["an event name that doesn't carry over", 'event: a\n\ndata: {"n":1}\n\n', [{ event: "message", data: { n: 1 } }]],
  ["comments, id and retry", ': hi\n\nid: 7\nretry: 10\nevent: a\n: hi\ndata: {"n":1}\n\n', [A]],
  ["a frame that isn't JSON", 'event: a\ndata: {"n":1}\n\ndata: [DONE]\n\ndata:\n\nevent: b\ndata: {"n":2}\n\n', [A, B]],
  ["an error that isn't JSON", "event: error\ndata: upstream\ndata: timed out\n\n", [{ event: "error", data: { detail: "upstream\ntimed out" } }]],
  ["a last frame with no blank line", 'event: a\ndata: {"n":1}\n\nevent: b\ndata: {"n":2}', [A, B]],
  ["a last frame cut off mid-JSON", 'event: a\ndata: {"n":1}\n\nevent: b\ndata: {"n"', [A]],
  ["a multi-byte character", 'event: a\ndata: {"caption":"café 🐉"}\n\n', [{ event: "a", data: { caption: "café 🐉" } }]],
  ["nothing", "", []],
];

for (const [name, text, want] of CASES) {
  test(`reads ${name}, wherever the chunks split`, async () => {
    assert.deepEqual(await read(text), want);
    const all = bytes(text);
    assert.deepEqual(await read(...Array.from(all, (_, i) => all.slice(i, i + 1))), want, "one byte a chunk");
    for (let i = 1; i < all.length; i++) assert.deepEqual(await read(all.slice(0, i), all.slice(i)), want, `split at ${i}`);
  });
}

/** Fail instead of hanging when a frame never arrives. */
function arrived(frame: Promise<SseFrame>, label: string): Promise<SseFrame> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`${label}: no frame`)), 1000);
    frame.then(
      (value) => {
        clearTimeout(timer);
        resolve(value);
      },
      (err: unknown) => {
        clearTimeout(timer);
        reject(err);
      },
    );
  });
}

test("delivers a frame as soon as it ends, before the stream does", async () => {
  // A CR at the end of the buffer is ambiguous: the next byte may be LF, and "\r\n" is one line ending.
  // Only an unambiguous terminator can be required to dispatch before more bytes arrive.
  for (const end of ["\n\n", "\r\n\r\n"]) {
    let controller!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({ start: (c) => void (controller = c) });
    let arrivedFrame!: (frame: SseFrame) => void;
    const first = new Promise<SseFrame>((resolve) => (arrivedFrame = resolve));
    const done = readSse(body, arrivedFrame);
    controller.enqueue(bytes(`event: a${end.slice(0, end.length / 2)}data: {"n":1}${end}`));
    assert.deepEqual(await arrived(first, JSON.stringify(end)), A);
    controller.close();
    await done;
  }
});

test("delivers a CR-terminated frame once a following non-LF byte ends the ambiguity", async () => {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({ start: (c) => void (controller = c) });
  let arrivedFrame!: (frame: SseFrame) => void;
  const first = new Promise<SseFrame>((resolve) => (arrivedFrame = resolve));
  const done = readSse(body, arrivedFrame);
  controller.enqueue(bytes('event: a\rdata: {"n":1}\r\r'));
  controller.enqueue(bytes("x"));
  assert.deepEqual(await arrived(first, "bare CR"), A);
  controller.close();
  await done;
});

test("a handler that throws stops the read, cancels the stream and frees it", async () => {
  let cancelled = false;
  const body = new ReadableStream<Uint8Array>({
    start: (controller) => controller.enqueue(bytes('data: {"n":1}\n\ndata: {"n":2}\n\n')),
    cancel: () => void (cancelled = true),
  });
  let calls = 0;
  const run = readSse(body, () => {
    calls++;
    throw new Error("stop");
  });
  await assert.rejects(run, /stop/);
  assert.deepEqual([calls, cancelled, body.locked], [1, true, false]);
});

test("a stream that fails rejects with its error, after the frames before it", async () => {
  let pulls = 0;
  const body = new ReadableStream<Uint8Array>({
    pull(controller) {
      if (pulls++ === 0) controller.enqueue(bytes('event: a\ndata: {"n":1}\n\n'));
      else controller.error(new Error("connection lost"));
    },
  });
  const seen: SseFrame[] = [];
  await assert.rejects(readSse(body, (frame) => seen.push(frame)), /connection lost/);
  assert.deepEqual(seen, [A]);
  assert.equal(body.locked, false);
});
