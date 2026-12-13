import { describe, expect, it, vi } from "vitest";
import {
  SupportRunStream,
  parseSseBlock,
} from "../src/support-stream";

type StreamFailure = { code: string; message: string };

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((accept) => { resolve = accept; });
  return { promise, resolve };
}

function frame(seq: unknown, runId = "r-bounded", text = "已保存", id: unknown = seq) {
  return `id: ${String(id)}\nevent: message.delta\ndata: ${JSON.stringify({ run_id: runId, seq, type: "message.delta", payload: { text } })}\n\n`;
}

describe("SupportAgent SSE stream", () => {
  it("解析多行 data，并保留服务端事件游标", () => {
    const event = parseSseBlock(
      'id: 7\nevent: message.delta\ndata: {"text":"第一行"}\ndata: {"text":"第二行"}',
    );
    expect(event).toEqual({
      id: 7,
      type: "message.delta",
      data: '{"text":"第一行"}\n{"text":"第二行"}',
    });
  });

  it("断线后按 after_seq 重连，并过滤重复事件", async () => {
    const calls: string[] = [];
    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      calls.push(String(input));
      if (calls.length === 1) {
        return new Response(
          'id: 1\nevent: message.delta\ndata: {"text":"已保存"}\n\n',
          { status: 200 },
        );
      }
      return new Response(
        'id: 1\nevent: message.delta\ndata: {"text":"已保存"}\n\n' +
          'id: 2\nevent: message.finalized\ndata: {"text":"完整"}\n\n',
        { status: 200 },
      );
    });
    const events: number[] = [];
    let stream!: SupportRunStream;
    stream = new SupportRunStream("run/1", {
      fetcher,
      sleep: async () => undefined,
      onEvent: (event) => {
        events.push(event.seq);
        if (event.seq === 2) stream.stop();
      },
    });

    await stream.start();

    expect(events).toEqual([1, 2]);
    expect(calls[0]).toContain("after_seq=0");
    expect(calls[1]).toContain("after_seq=1");
  });

  it("401 和 409 直接停止，不能无限重连", async () => {
    const fetcher = vi.fn(async () => new Response("", { status: 401 }));
    const statuses: string[] = [];
    const stream = new SupportRunStream("r-auth", {
      fetcher,
      onStatus: (status) => statuses.push(status),
      sleep: async () => { throw new Error("不应进入重连等待"); },
    });
    await stream.start();
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(statuses).toEqual(["stopped"]);
  });

  it("游标冲突时先刷新持久化快照，再从新游标继续消费", async () => {
    const calls: string[] = [];
    let refreshed = 0;
    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      calls.push(String(input));
      if (calls.length === 1) return new Response("", { status: 409 });
      return new Response(
        'id: 4\nevent: message.finalized\ndata: {"run_id":"r-conflict","seq":4,"type":"message.finalized","payload":{"text":"恢复后的答案"}}\n\n',
        { status: 200 },
      );
    });
    const events: number[] = [];
    let stream!: SupportRunStream;
    stream = new SupportRunStream("r-conflict", {
      fetcher,
      afterSeq: 9,
      onCursorConflict: async () => {
        refreshed += 1;
        return 3;
      },
      sleep: async () => undefined,
      onEvent: (event) => {
        events.push(event.seq);
        stream.stop();
      },
    });

    await stream.start();

    expect(refreshed).toBe(1);
    expect(events).toEqual([4]);
    expect(calls[0]).toContain("after_seq=9");
    expect(calls[1]).toContain("after_seq=3");
  });
});

describe("B06-A network backoff", () => {
  it.each([
    { random: 0, waits: [800, 1600, 3200, 6400, 12000, 12000] },
    { random: 0.5, waits: [1000, 2000, 4000, 8000, 15000, 15000] },
    { random: 1, waits: [1200, 2400, 4800, 9600, 15000, 15000] },
  ])("uses bounded 1/2/4/8/15-second backoff with jitter random=$random", async ({ random, waits }) => {
    const randomness = vi.spyOn(Math, "random").mockReturnValue(random);
    let calls = 0;
    const observed: number[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher: async () => {
        if (++calls <= 6) throw new TypeError("scripted offline transport");
        return new Response("", { status: 401 });
      },
      sleep: async (milliseconds) => { observed.push(milliseconds); },
    });
    try {
      await stream.start();
      expect(observed).toHaveLength(waits.length);
      observed.forEach((value, index) => expect(value).toBeCloseTo(waits[index], 8));
      expect(observed.every((value) => value <= 15000)).toBe(true);
      expect(calls).toBe(7);
    } finally {
      stream.stop();
      randomness.mockRestore();
    }
  });

  it("resets network backoff after a newly applied event", async () => {
    const randomness = vi.spyOn(Math, "random").mockReturnValue(0.5);
    let calls = 0;
    const waits: number[] = [];
    const received: number[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher: async () => {
        calls++;
        if (calls === 1 || calls === 3) throw new TypeError("scripted offline transport");
        if (calls === 2) return new Response(frame(1));
        return new Response("", { status: 401 });
      },
      sleep: async (milliseconds) => { waits.push(milliseconds); },
      onEvent: (event) => received.push(event.seq),
    });
    try {
      await stream.start();
      expect(received).toEqual([1]);
      expect(waits).toEqual([1000, 1000, 2000]);
    } finally {
      stream.stop();
      randomness.mockRestore();
    }
  });

  it("does not reset backoff for connected, heartbeat, duplicate or foreign-run events", async () => {
    const randomness = vi.spyOn(Math, "random").mockReturnValue(0.5);
    let calls = 0;
    const waits: number[] = [];
    const received: number[] = [];
    const stream = new SupportRunStream("r-bounded", {
      afterSeq: 1,
      fetcher: async () => {
        calls++;
        if (calls === 2) return new Response(": heartbeat\n\n" + frame(1));
        if (calls === 4) return new Response(frame(8, "foreign-run"));
        if (calls < 6) throw new TypeError("scripted offline transport");
        return new Response("", { status: 401 });
      },
      sleep: async (milliseconds) => { waits.push(milliseconds); },
      onEvent: (event) => received.push(event.seq),
    });
    try {
      await stream.start();
      expect(received).toEqual([]);
      expect(waits).toEqual([1000, 2000, 4000, 8000, 15000]);
    } finally {
      stream.stop();
      randomness.mockRestore();
    }
  });

  it("cancels its default waiting timer on stop without issuing another request", async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn(async () => { throw new TypeError("scripted offline transport"); });
    const stream = new SupportRunStream("r-bounded", { fetcher });
    const running = stream.start();
    try {
      await vi.advanceTimersByTimeAsync(0);
      expect(fetcher).toHaveBeenCalledTimes(1);
      expect(vi.getTimerCount()).toBe(1);
      stream.stop();
      const remainingTimers = vi.getTimerCount();
      // Drain only fake timers so the pre-fix runner also exits finitely.
      await vi.runAllTimersAsync();
      await running;
      expect(remainingTimers).toBe(0);
      expect(fetcher).toHaveBeenCalledTimes(1);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      stream.stop();
      await vi.runOnlyPendingTimersAsync();
      await running;
      vi.useRealTimers();
    }
  });
});

describe("B06-A bounded recovery and stopped subscriptions", () => {
  it.each([401, 404])("%s permanently stops after one request and gives a safe recovery message", async (status) => {
    let calls = 0;
    const fetcher = vi.fn(async () => new Response("PRIVATE_RESPONSE", { status: ++calls === 1 ? status : 401 }));
    const sleep = vi.fn(async () => undefined);
    const errors: StreamFailure[] = [];
    const statuses: string[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, sleep, onError: (error: StreamFailure) => errors.push(error),
      onStatus: (value) => statuses.push(value),
    });
    await stream.start();
    await stream.start();
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(sleep).not.toHaveBeenCalled();
    expect(statuses).toEqual(["stopped"]);
    expect(errors).toHaveLength(1);
    expect(errors[0].code).toBe(status === 401 ? "unauthorized" : "not_found");
    expect(errors[0].message).not.toContain("PRIVATE");
    expect(errors[0].message).toMatch(status === 401 ? /登录/ : /运行|会话/);
  });

  it("allows two snapshot recoveries, then stops on the third consecutive 409", async () => {
    let calls = 0;
    // A fourth response is a finite safety boundary for the old unbounded loop.
    const fetcher = vi.fn(async () => new Response("", { status: ++calls <= 3 ? 409 : 401 }));
    const refresh = vi.fn(async () => 0);
    const errors: StreamFailure[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, sleep: async () => undefined, onCursorConflict: refresh,
      onError: (error: StreamFailure) => errors.push(error),
    });
    await stream.start();
    expect(fetcher).toHaveBeenCalledTimes(3);
    expect(refresh).toHaveBeenCalledTimes(2);
    expect(errors).toEqual([{ code: "cursor_conflict", message: expect.stringMatching(/刷新/) }]);
  });

  it.each([
    { name: "void", cursor: undefined },
    { name: "NaN", cursor: Number.NaN },
    { name: "negative", cursor: -1 },
    { name: "fractional", cursor: 0.5 },
    { name: "unsafe integer", cursor: Number.MAX_SAFE_INTEGER + 1 },
    { name: "infinity", cursor: Number.POSITIVE_INFINITY },
  ] as { name: string; cursor: unknown }[])("stops immediately for a $name snapshot cursor", async ({ cursor }) => {
    let calls = 0;
    const fetcher = vi.fn(async () => new Response("", { status: ++calls === 1 ? 409 : 401 }));
    const sleep = vi.fn(async () => undefined);
    const errors: StreamFailure[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, sleep, onCursorConflict: async () => cursor as number,
      onError: (error: StreamFailure) => errors.push(error),
    });
    await stream.start();
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(sleep).not.toHaveBeenCalled();
    expect(errors).toEqual([{ code: "cursor_invalid", message: expect.stringMatching(/刷新/) }]);
  });

  it("stops safely when snapshot recovery throws instead of retrying its private error", async () => {
    let calls = 0;
    const fetcher = vi.fn(async () => new Response("", { status: ++calls === 1 ? 409 : 401 }));
    const sleep = vi.fn(async () => undefined);
    const errors: StreamFailure[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, sleep,
      onCursorConflict: async () => { throw new Error("PRIVATE_DSN snapshot unavailable"); },
      onError: (error: StreamFailure) => errors.push(error),
    });
    await stream.start();
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(sleep).not.toHaveBeenCalled();
    expect(errors).toEqual([{ code: "cursor_recovery_failed", message: expect.stringMatching(/刷新/) }]);
    expect(JSON.stringify(errors)).not.toContain("PRIVATE");
  });

  it("permanently stops a conflict when no snapshot callback exists", async () => {
    const fetcher = vi.fn(async () => new Response("", { status: 409 }));
    const errors: StreamFailure[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, onError: (error: StreamFailure) => errors.push(error),
    });
    await stream.start();
    await stream.start();
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(errors).toEqual([{ code: "cursor_conflict", message: expect.stringMatching(/刷新/) }]);
  });

  it("resets the conflict allowance only after a newly applied target-run event", async () => {
    let calls = 0;
    const fetcher = vi.fn(async () => {
      calls++;
      if (calls === 3) return new Response(frame(1));
      return new Response("", { status: calls <= 6 ? 409 : 401 });
    });
    const refresh = vi.fn(async () => stream.lastSeq);
    const received: number[] = [];
    const errors: StreamFailure[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, onCursorConflict: refresh, sleep: async () => undefined,
      onEvent: (event) => received.push(event.seq),
      onError: (error: StreamFailure) => errors.push(error),
    });
    await stream.start();
    expect(received).toEqual([1]);
    expect(fetcher).toHaveBeenCalledTimes(6);
    expect(refresh).toHaveBeenCalledTimes(4);
    expect(errors).toEqual([{ code: "cursor_conflict", message: expect.stringMatching(/刷新/) }]);
  });

  it("does not reset the conflict allowance for connected, heartbeat or duplicate frames", async () => {
    let calls = 0;
    const fetcher = vi.fn(async () => {
      calls++;
      if (calls === 3) return new Response(": heartbeat\n\n" + frame(1));
      return new Response("", { status: calls <= 4 ? 409 : 401 });
    });
    const refresh = vi.fn(async () => 1);
    const events: number[] = [];
    const errors: StreamFailure[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, afterSeq: 1, sleep: async () => undefined,
      onCursorConflict: refresh, onEvent: (event) => events.push(event.seq),
      onError: (error: StreamFailure) => errors.push(error),
    });
    await stream.start();
    expect(events).toEqual([]);
    expect(fetcher).toHaveBeenCalledTimes(4);
    expect(refresh).toHaveBeenCalledTimes(2);
    expect(errors[0].code).toBe("cursor_conflict");
  });

  it("does not advance the cursor or apply an event from another run", async () => {
    let calls = 0;
    const fetcher = vi.fn(async () => ++calls === 1
      ? new Response(frame(9, "foreign-run", "不应展示") + frame(1))
      : new Response("", { status: 401 }));
    const events: { seq: number; run_id?: string; text: unknown }[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, sleep: async () => undefined,
      onEvent: (event) => {
        events.push({ seq: event.seq, run_id: event.run_id, text: event.payload.text });
        if (event.run_id === "r-bounded") stream.stop();
      },
    });
    await stream.start();
    expect(events).toEqual([{ seq: 1, run_id: "r-bounded", text: "已保存" }]);
    expect(stream.lastSeq).toBe(1);
  });

  it.each([
    { name: "zero", seq: 0 },
    { name: "negative", seq: -1 },
    { name: "fractional", seq: 1.5 },
    { name: "unsafe integer", seq: Number.MAX_SAFE_INTEGER + 1 },
    { name: "numeric string", seq: "2" },
    { name: "null", seq: null },
  ] as { name: string; seq: unknown }[])("ignores an envelope with $name seq without skipping a valid event", async ({ seq }) => {
    let calls = 0;
    const fetcher = vi.fn(async () => ++calls === 1
      ? new Response(frame(seq, "r-bounded", "invalid", 9) + frame(1))
      : new Response("", { status: 401 }));
    const received: { seq: number; text: unknown }[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, sleep: async () => undefined,
      onEvent: (event) => {
        received.push({ seq: event.seq, text: event.payload.text });
        if (event.seq === 1) stream.stop();
      },
    });
    await stream.start();
    expect(received).toEqual([{ seq: 1, text: "已保存" }]);
    expect(stream.lastSeq).toBe(1);
  });

  it("rejects an invalid initial cursor before issuing a request", async () => {
    for (const afterSeq of [Number.NaN, -1, 0.5, Number.MAX_SAFE_INTEGER + 1]) {
      const fetcher = vi.fn(async () => new Response("", { status: 401 }));
      const errors: StreamFailure[] = [];
      const stream = new SupportRunStream("r-bounded", {
        fetcher, afterSeq, onError: (error: StreamFailure) => errors.push(error),
      });
      await stream.start();
      expect(fetcher).not.toHaveBeenCalled();
      expect(errors[0].code).toBe("cursor_invalid");
    }
  });

  it("does not emit connected when a stopped fetch resolves late", async () => {
    const response = deferred<Response>();
    const fetcher = vi.fn(() => response.promise);
    const statuses: string[] = [];
    const received: number[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, onStatus: (status) => statuses.push(status),
      onEvent: (event) => received.push(event.seq),
    });
    const running = stream.start();
    expect(fetcher).toHaveBeenCalledTimes(1);
    stream.stop();
    response.resolve(new Response(frame(1)));
    await running;
    expect(statuses).toEqual(["stopped"]);
    expect(received).toEqual([]);
    expect(stream.lastSeq).toBe(0);
  });

  it("does not emit a read that resolves after stop even when the reader ignores cancellation", async () => {
    const pending = deferred<ReadableStreamReadResult<Uint8Array>>();
    const reader = {
      read: vi.fn(() => pending.promise),
      cancel: vi.fn(async () => undefined),
      releaseLock: vi.fn(),
    };
    const response = { ok: true, status: 200, body: { getReader: () => reader } } as unknown as Response;
    const received: number[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher: async () => response, onEvent: (event) => received.push(event.seq),
    });
    const running = stream.start();
    await vi.waitFor(() => expect(reader.read).toHaveBeenCalledTimes(1));
    stream.stop();
    pending.resolve({ done: false, value: new TextEncoder().encode(frame(1)) });
    await running;
    expect(received).toEqual([]);
    expect(stream.lastSeq).toBe(0);
  });

  it("does not emit later frames from the same chunk after an onEvent callback stops", async () => {
    const received: number[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher: async () => new Response(frame(1) + frame(2)),
      onEvent: (event) => { received.push(event.seq); stream.stop(); },
    });
    await stream.start();
    expect(received).toEqual([1]);
    expect(stream.lastSeq).toBe(1);
  });

  it("does not restart when a stopped snapshot callback eventually returns a valid cursor", async () => {
    const recovered = deferred<number>();
    const refresh = vi.fn(() => recovered.promise);
    const fetcher = vi.fn(async () => new Response("", { status: 409 }));
    const errors: StreamFailure[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, onCursorConflict: refresh,
      onError: (error: StreamFailure) => errors.push(error),
    });
    const running = stream.start();
    await vi.waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    stream.stop();
    recovered.resolve(3);
    await running;
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(stream.lastSeq).toBe(0);
    expect(errors).toEqual([]);
  });

  it("consumes a CRLF frame before EOF with CR/LF and UTF-8 split across chunks", async () => {
    const wire = new TextEncoder().encode(frame(1, "r-bounded", "中文🙂").replace(/\n/g, "\r\n"));
    const firstCr = wire.findIndex((byte) => byte === 13);
    const emoji = wire.findIndex((byte) => byte === 0xf0);
    const splits = [0, firstCr + 1, emoji + 1, wire.length - 1, wire.length];
    let controller!: ReadableStreamDefaultController<Uint8Array>;
    let cancelled = false;
    let serverClosed = false;
    const body = new ReadableStream<Uint8Array>({
      start(selected) {
        controller = selected;
        for (let index = 1; index < splits.length; index++) {
          selected.enqueue(wire.slice(splits[index - 1], splits[index]));
        }
      },
      cancel() { cancelled = true; },
    });
    let calls = 0;
    const fetcher = vi.fn(async () => ++calls === 1
      ? new Response(body)
      : new Response("", { status: 401 }));
    const received: { text: unknown; serverClosed: boolean }[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, sleep: async () => undefined,
      onEvent: (event) => {
        received.push({ text: event.payload.text, serverClosed });
        stream.stop();
      },
    });
    const running = stream.start();
    try {
      await vi.waitFor(() => expect(received).toEqual([{ text: "中文🙂", serverClosed: false }]), { timeout: 250, interval: 10 });
      expect(fetcher).toHaveBeenCalledTimes(1);
    } finally {
      serverClosed = true;
      if (!cancelled) controller.close();
      await running;
    }
  });

  it("consumes separate CRLF frames at EOF without merging their JSON payloads", async () => {
    const wire = new TextEncoder().encode((frame(1) + frame(2, "r-bounded", "尾段")).replace(/\n/g, "\r\n"));
    const body = new ReadableStream<Uint8Array>({
      start(controller) { controller.enqueue(wire); controller.close(); },
    });
    let calls = 0;
    const fetcher = vi.fn(async () => ++calls === 1
      ? new Response(body)
      : new Response("", { status: 401 }));
    const received: { seq: number; text: unknown }[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, sleep: async () => undefined,
      onEvent: (event) => {
        received.push({ seq: event.seq, text: event.payload.text });
        if (event.seq === 2) stream.stop();
      },
    });
    await stream.start();
    expect(received).toEqual([{ seq: 1, text: "已保存" }, { seq: 2, text: "尾段" }]);
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it("aborts a stalled handshake and reconnects after backoff from the saved cursor", async () => {
    vi.useFakeTimers();
    const first = deferred<Response>();
    const fetcher = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => new Response(frame(8)))
      .mockImplementationOnce(() => first.promise);
    const waits: number[] = [];
    const received: number[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, afterSeq: 7, heartbeatTimeoutMs: 500,
      sleep: async (ms) => { waits.push(ms); },
      onEvent: (event) => { received.push(event.seq); stream.stop(); },
    });
    const running = stream.start();
    try {
      const signal = fetcher.mock.calls[0][1]?.signal;
      await vi.advanceTimersByTimeAsync(499);
      expect(signal?.aborted).toBe(false);
      await vi.advanceTimersByTimeAsync(1);
      expect(signal?.aborted).toBe(true);
      expect(waits).toHaveLength(1);
      expect(waits[0]).toBeGreaterThanOrEqual(800);
      expect(waits[0]).toBeLessThanOrEqual(1200);
      expect(fetcher).toHaveBeenCalledTimes(2);
      const [url, init] = fetcher.mock.calls[1];
      expect(String(url)).toContain("after_seq=7");
      expect(new Headers(init?.headers).get("Last-Event-ID")).toBe("7");
      expect(received).toEqual([8]);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      stream.stop();
      first.resolve(new Response(frame(9)));
      await running;
      vi.useRealTimers();
    }
  });

  it("settles a stopped handshake even when fetch ignores abort and never retries it", async () => {
    vi.useFakeTimers();
    const pending = deferred<Response>();
    const fetcher = vi.fn(() => pending.promise);
    const statuses: string[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, heartbeatTimeoutMs: 500, onStatus: (status) => statuses.push(status),
    });
    const settled = vi.fn();
    const running = stream.start().then(settled);
    try {
      stream.stop();
      expect(vi.getTimerCount()).toBe(0);
      await vi.advanceTimersByTimeAsync(2000);
      expect(settled).toHaveBeenCalledOnce();
      expect(fetcher).toHaveBeenCalledOnce();
      expect(statuses).toEqual(["stopped"]);
    } finally {
      pending.resolve(new Response(frame(1)));
      await running;
      vi.useRealTimers();
    }
  });

  it("counts response header timeouts against the reconnect limit", async () => {
    vi.useFakeTimers();
    const pending = deferred<Response>();
    const fetcher = vi.fn(() => pending.promise);
    const errors: StreamFailure[] = [];
    const stream = new SupportRunStream("r-bounded", {
      fetcher, heartbeatTimeoutMs: 500, maxReconnectAttempts: 1, sleep: async () => undefined,
      onError: (error) => errors.push(error),
    });
    const running = stream.start();
    try {
      await vi.advanceTimersByTimeAsync(1000);
      expect(fetcher).toHaveBeenCalledTimes(2);
      expect(errors.map((error) => error.code)).toEqual(["network_unreachable"]);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      stream.stop();
      pending.resolve(new Response(frame(1)));
      await running;
      vi.useRealTimers();
    }
  });

  it("reconnects when a half-open stream misses heartbeat beyond heartbeatTimeoutMs", async () => {
    vi.useFakeTimers();
    let calls = 0;
    const statuses: string[] = [];
    const received: number[] = [];
    const readerHang = {
      read: vi.fn(() => new Promise<ReadableStreamReadResult<Uint8Array>>(() => undefined)),
      cancel: vi.fn(async () => undefined),
      releaseLock: vi.fn(),
    };
    const fetcher = vi.fn(async () => {
      calls++;
      if (calls === 1) {
        return { ok: true, status: 200, body: { getReader: () => readerHang } } as unknown as Response;
      }
      return new Response(frame(1, "r-half-open"));
    });
    let stream!: SupportRunStream;
    stream = new SupportRunStream("r-half-open", {
      fetcher,
      heartbeatTimeoutMs: 500,
      sleep: async () => undefined,
      onStatus: (status) => statuses.push(status),
      onEvent: (event) => {
        received.push(event.seq);
        stream.stop();
      },
    });
    const running = stream.start();
    try {
      await vi.advanceTimersByTimeAsync(0);
      expect(calls).toBe(1);
      await vi.advanceTimersByTimeAsync(500);
      await running;
      expect(readerHang.cancel).toHaveBeenCalledTimes(1);
      expect(statuses).toContain("reconnecting");
      expect(received).toEqual([1]);
    } finally {
      stream.stop();
      vi.useRealTimers();
    }
  });

  it("stops immediately on 403/422 and caps consecutive reconnect failures", async () => {
    for (const [status, code] of [[403, "forbidden"], [422, "invalid_request"]] as const) {
      const errors: StreamFailure[] = [];
      const fetcher = vi.fn(async () => new Response("", { status }));
      const stream = new SupportRunStream("r-http-stop", {
        fetcher,
        sleep: async () => { throw new Error("should not retry"); },
        onError: (err) => errors.push(err),
      });
      await stream.start();
      expect(fetcher).toHaveBeenCalledTimes(1);
      expect(errors[0].code).toBe(code);
    }

    const errors: StreamFailure[] = [];
    const fetcher = vi.fn(async () => { throw new TypeError("offline"); });
    const stream = new SupportRunStream("r-cap", {
      fetcher,
      maxReconnectAttempts: 3,
      sleep: async () => undefined,
      onError: (err) => errors.push(err),
    });
    await stream.start();
    expect(fetcher).toHaveBeenCalledTimes(4);
    expect(errors[0].code).toBe("network_unreachable");
  });
});
