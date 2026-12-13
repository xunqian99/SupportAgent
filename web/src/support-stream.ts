export type ParsedSseBlock = {
  id: number;
  type: string;
  data: string;
};

export type SupportRunEvent = {
  run_id?: string;
  attempt?: number;
  seq: number;
  type: string;
  payload: Record<string, unknown>;
  created_at?: string;
};

type StreamStatus = "connected" | "reconnecting" | "stopped";

export type SupportStreamError = {
  code:
    | "unauthorized"
    | "forbidden"
    | "not_found"
    | "invalid_request"
    | "cursor_conflict"
    | "cursor_invalid"
    | "cursor_recovery_failed"
    | "network_unreachable";
  message: string;
};

function validCursor(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

export function parseSseBlock(block: string): ParsedSseBlock | null {
  let id = 0;
  let type = "message";
  const data: string[] = [];
  for (const rawLine of block.replace(/\r\n/g, "\n").split("\n")) {
    if (!rawLine || rawLine.startsWith(":")) continue;
    const separator = rawLine.indexOf(":");
    const field = separator < 0 ? rawLine : rawLine.slice(0, separator);
    const value = separator < 0 ? "" : rawLine.slice(separator + 1).replace(/^ /, "");
    if (field === "id") id = Number(value) || 0;
    if (field === "event") type = value || "message";
    if (field === "data") data.push(value);
  }
  if (!id && !data.length) return null;
  return { id, type, data: data.join("\n") };
}

type StreamOptions = {
  fetcher?: (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
  token?: string;
  sleep?: (milliseconds: number) => Promise<void>;
  onEvent?: (event: SupportRunEvent) => void;
  onStatus?: (status: StreamStatus) => void;
  onError?: (error: SupportStreamError) => void;
  onCursorConflict?: () => Promise<number | void> | number | void;
  basePath?: string;
  afterSeq?: number;
  heartbeatTimeoutMs?: number;
  maxReconnectAttempts?: number;
};

export class SupportRunStream {
  private readonly fetcher: NonNullable<StreamOptions["fetcher"]>;
  private readonly sleep?: StreamOptions["sleep"];
  private readonly onEvent?: StreamOptions["onEvent"];
  private readonly onStatus?: StreamOptions["onStatus"];
  private readonly onError?: StreamOptions["onError"];
  private readonly onCursorConflict?: StreamOptions["onCursorConflict"];
  private readonly token?: string;
  private readonly basePath: string;
  private readonly runId: string;
  private readonly heartbeatTimeoutMs: number;
  private readonly maxReconnectAttempts: number;
  private cursor = 0;
  private stopped = false;
  private started = false;
  private conflictRecoveries = 0;
  private reconnectFailures = 0;
  private reconnectDelay = 1000;
  private controller?: AbortController;
  private reader?: ReadableStreamDefaultReader<Uint8Array>;
  private waitingTimer?: ReturnType<typeof setTimeout>;
  private finishWait?: () => void;
  private heartbeatTimer?: ReturnType<typeof setTimeout>;
  private abortRead?: () => void;

  constructor(runId: string, options: StreamOptions = {}) {
    this.runId = runId;
    this.fetcher = options.fetcher || globalThis.fetch.bind(globalThis);
    this.sleep = options.sleep;
    this.onEvent = options.onEvent;
    this.onStatus = options.onStatus;
    this.onError = options.onError;
    this.onCursorConflict = options.onCursorConflict;
    this.token = options.token;
    this.basePath = options.basePath || "/api/v2";
    this.cursor = options.afterSeq === undefined ? 0 : options.afterSeq;
    this.heartbeatTimeoutMs = options.heartbeatTimeoutMs === undefined ? 15000 : options.heartbeatTimeoutMs;
    this.maxReconnectAttempts = options.maxReconnectAttempts === undefined ? 12 : options.maxReconnectAttempts;
  }

  get lastSeq() {
    return this.cursor;
  }

  stop() {
    if (this.stopped) return;
    this.stopped = true;
    this.clearHeartbeat();
    this.abortRead?.();
    this.controller?.abort();
    void this.reader?.cancel().catch(() => undefined);
    this.finishWait?.();
    this.onStatus?.("stopped");
  }

  private clearHeartbeat() {
    if (this.heartbeatTimer !== undefined) {
      clearTimeout(this.heartbeatTimer);
      this.heartbeatTimer = undefined;
    }
    this.abortRead = undefined;
  }

  private fail(code: SupportStreamError["code"], message: string) {
    if (this.stopped) return;
    this.stop();
    this.onError?.({ code, message });
  }

  private async waitForReconnect() {
    if (this.stopped) return;
    const milliseconds = Math.min(this.reconnectDelay * (0.8 + Math.random() * 0.4), 15000);
    this.reconnectDelay = Math.min(this.reconnectDelay * 2, 15000);
    if (this.sleep) {
      await this.sleep(milliseconds);
      return;
    }
    await new Promise<void>((resolve) => {
      const finish = () => {
        if (this.waitingTimer !== undefined) clearTimeout(this.waitingTimer);
        this.waitingTimer = undefined;
        this.finishWait = undefined;
        resolve();
      };
      this.finishWait = finish;
      this.waitingTimer = setTimeout(finish, milliseconds);
    });
  }

  private async openStream(url: string, headers: Record<string, string>, controller: AbortController) {
    const { signal } = controller;
    // A transport may ignore cancellation or deliver its response after a retry.
    const aborted = new Promise<never>((_, reject) => {
      signal.addEventListener("abort", () => reject(signal.reason), { once: true });
    });
    if (this.heartbeatTimeoutMs > 0) {
      this.heartbeatTimer = setTimeout(() => controller.abort(), this.heartbeatTimeoutMs);
    }
    try {
      const request = this.fetcher(url, { headers, signal }).then((response) => {
        if (signal.aborted) void response.body?.cancel().catch(() => undefined);
        return response;
      });
      return await Promise.race([request, aborted]);
    } finally {
      this.clearHeartbeat();
    }
  }

  async start() {
    if (this.started || this.stopped) return;
    this.started = true;
    if (!validCursor(this.cursor)) {
      this.fail("cursor_invalid", "会话事件游标无效，请刷新会话后重试。");
      return;
    }
    while (!this.stopped) {
      this.controller = new AbortController();
      try {
        const query = new URLSearchParams({ after_seq: String(this.cursor) });
        const headers: Record<string, string> = {
          Accept: "text/event-stream",
          "Last-Event-ID": String(this.cursor),
        };
        if (this.token) headers.Authorization = `Bearer ${this.token}`;
        const response = await this.openStream(
          `${this.basePath}/runs/${encodeURIComponent(this.runId)}/events?${query}`,
          headers, this.controller,
        );
        if (this.stopped) {
          void response.body?.cancel().catch(() => undefined);
          break;
        }
        if (response.status === 401) {
          this.fail("unauthorized", "登录已过期，请重新登录后查看会话。");
          return;
        }
        if (response.status === 403) {
          this.fail("forbidden", "没有权限访问该运行记录，请刷新会话。");
          return;
        }
        if (response.status === 404) {
          this.fail("not_found", "运行不存在或已不可访问，请选择其他会话。");
          return;
        }
        if (response.status === 422) {
          this.fail("invalid_request", "会话事件请求参数无效，请刷新会话后重试。");
          return;
        }
        if (response.status === 409) {
          if (!this.onCursorConflict || this.conflictRecoveries >= 2) {
            this.fail("cursor_conflict", "会话状态无法同步，已停止自动重连，请刷新会话后重试。");
            return;
          }
          this.conflictRecoveries += 1;
          this.onStatus?.("reconnecting");
          if (this.stopped) break;
          let refreshedCursor: number | void;
          try {
            refreshedCursor = await this.onCursorConflict();
          } catch {
            this.fail("cursor_recovery_failed", "无法恢复会话状态，请刷新会话后重试。");
            return;
          }
          if (this.stopped) break;
          if (!validCursor(refreshedCursor)) {
            this.fail("cursor_invalid", "会话事件游标无效，请刷新会话后重试。");
            return;
          }
          this.cursor = refreshedCursor;
          continue;
        }
        if (!response.ok || !response.body) throw new Error(`SSE ${response.status}`);
        this.onStatus?.("connected");
        if (this.stopped) break;
        await this.consume(response.body.getReader());
        if (this.stopped) break;
        throw new Error("SSE stream closed");
      } catch (error) {
        if (this.stopped) break;
        this.reconnectFailures += 1;
        if (this.maxReconnectAttempts > 0 && this.reconnectFailures > this.maxReconnectAttempts) {
          this.fail("network_unreachable", "网络连接持续中断，请检查网络后刷新会话或重试。");
          return;
        }
        this.onStatus?.("reconnecting");
        await this.waitForReconnect();
        void error;
      }
    }
  }

  private async readNext(reader: ReadableStreamDefaultReader<Uint8Array>): Promise<ReadableStreamReadResult<Uint8Array>> {
    if (this.heartbeatTimeoutMs <= 0) {
      return await reader.read();
    }
    return await new Promise<ReadableStreamReadResult<Uint8Array>>((resolve, reject) => {
      let settled = false;
      const done = (fn: () => void) => {
        if (settled) return;
        settled = true;
        this.clearHeartbeat();
        fn();
      };
      this.abortRead = () => done(() => resolve({ done: true, value: undefined }));
      this.heartbeatTimer = setTimeout(() => {
        done(() => {
          this.controller?.abort();
          void reader.cancel().catch(() => undefined);
          reject(new Error("SSE heartbeat timeout"));
        });
      }, this.heartbeatTimeoutMs);
      reader.read().then(
        (result) => done(() => resolve(result)),
        (err) => done(() => reject(err)),
      );
    });
  }

  private async consume(reader: ReadableStreamDefaultReader<Uint8Array>) {
    const decoder = new TextDecoder();
    let buffer = "";
    this.reader = reader;
    try {
      while (!this.stopped) {
        const { value, done } = await this.readNext(reader);
        if (this.stopped) return;
        buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
        let boundary: RegExpExecArray | null;
        while (!this.stopped && (boundary = /\r?\n\r?\n/.exec(buffer))) {
          const block = buffer.slice(0, boundary.index);
          buffer = buffer.slice(boundary.index + boundary[0].length);
          this.emitBlock(block);
        }
        if (done) {
          if (buffer.trim() && !this.stopped) this.emitBlock(buffer);
          return;
        }
      }
    } finally {
      if (this.reader === reader) this.reader = undefined;
      reader.releaseLock();
    }
  }

  private emitBlock(block: string) {
    if (this.stopped) return;
    const parsed = parseSseBlock(block);
    if (!parsed || !parsed.id || !parsed.data) return;
    const envelope = JSON.parse(parsed.data) as Partial<SupportRunEvent>;
    if (!envelope || typeof envelope !== "object" || Array.isArray(envelope)) return;
    if (envelope.run_id !== undefined && envelope.run_id !== this.runId) return;
    const seq = envelope.seq === undefined ? parsed.id : envelope.seq;
    if (!validCursor(seq) || seq === 0 || seq <= this.cursor) return;
    this.onEvent?.({
      run_id: this.runId,
      attempt: envelope.attempt,
      seq,
      type: envelope.type || parsed.type,
      payload: (envelope.payload || envelope) as Record<string, unknown>,
      created_at: envelope.created_at,
    });
    this.cursor = seq;
    this.conflictRecoveries = 0;
    this.reconnectFailures = 0;
    this.reconnectDelay = 1000;
  }
}
