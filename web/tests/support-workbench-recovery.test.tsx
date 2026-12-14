import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { App as AntApp, ConfigProvider } from "antd";
import type { SupportRunEvent } from "../src/support-stream";
import type { Snapshot } from "../src/support-projection";
import * as metricsView from "../src/run-metrics";

const transport = vi.hoisted(() => ({ instances: [] as { runId: string; options: { onEvent?: (event: SupportRunEvent) => void; onStatus?: (status: "connected" | "reconnecting" | "stopped") => void; onError?: (error: { code: string; message: string }) => void; onCursorConflict?: () => Promise<number | void>; afterSeq?: number }; stop: ReturnType<typeof vi.fn> }[] }));
vi.mock("../src/support-stream", () => ({
  SupportRunStream: class {
    stop = vi.fn();
    constructor(readonly runId: string, readonly options: typeof transport.instances[number]["options"]) { transport.instances.push(this); }
    async start() { this.options.onStatus?.("connected"); }
  },
}));
import SupportWorkbench from "../src/support-workbench";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}
function snapshot(id = "a", status = "running", attempt = 2): Snapshot {
  return { conversation: { id, title: `会话${id}` }, messages: [
    { id: `u-${id}`, run_id: `r-${id}`, role: "user", content: `问题${id}` },
  ], runs: [{ id: `r-${id}`, status, attempt, last_seq: 10 }] };
}
function fixture(initial = snapshot()) {
  const snapshots: Record<string, Snapshot> = { a: initial, b: snapshot("b", "completed", 1) };
  const reads: Record<string, number> = {};
  const requests: { url: string; body: unknown }[] = [];
  const handlers: { snapshot?: (id: string, count: number, init?: RequestInit) => Promise<Response> | Response | undefined; request?: (url: string, body: unknown) => Promise<Response> | Response | undefined } = {};
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    if (init?.method === "POST") requests.push({ url, body });
    const custom = handlers.request?.(url, body);
    if (custom) return custom;
    if (url.endsWith("/api/v2/conversations")) return Response.json([{ id: "a", title: "会话a" }, { id: "b", title: "会话b" }]);
    if (url.endsWith("/sources") || url.endsWith("/environments")) return Response.json([]);
    const match = url.match(/conversations\/(a|b|c)\/snapshot$/);
    if (match) {
      const id = match[1];
      reads[id] = (reads[id] || 0) + 1;
      return handlers.snapshot?.(id, reads[id], init) ?? Response.json(snapshots[id]);
    }
    throw new Error("Unexpected recovery test path " + url);
  }));
  sessionStorage.setItem("techresearch_token", "recovery-components-test");
  render(<ConfigProvider><AntApp><SupportWorkbench /></AntApp></ConfigProvider>);
  return { snapshots, reads, requests, handlers };
}
async function ready() { await screen.findByText("问题a"); }
function event(type: string, seq: number, payload: Record<string, unknown> = {}, attempt = 2): SupportRunEvent { return { run_id: "r-a", attempt, seq, type, payload }; }
async function emit(...events: SupportRunEvent[]) { await act(async () => { for (const item of events) transport.instances.at(-1)!.options.onEvent?.(item); }); }
function thread() { return within(screen.getByRole("region", { name: "对话内容" })); }
async function select(id: "a" | "b") { fireEvent.click(screen.getByRole("button", { name: `会话${id}` })); await screen.findByText(`问题${id}`); }
function send(text: string) { fireEvent.change(screen.getByLabelText("输入问题"), { target: { value: text } }); fireEvent.click(screen.getByRole("button", { name: "发送" })); }

describe("B06-B/C recovery projection and request epochs", () => {
  afterEach(() => { cleanup(); sessionStorage.clear(); transport.instances.length = 0; vi.unstubAllGlobals(); });

  it("回答限制只在历史运行最后一条助手正文下展开，忽略过期和空白缺口", async () => {
    const initial = snapshot("a", "completed");
    initial.runs[0].gaps = ["已解决的旧限制"];
    initial.runs.unshift({ id: "past", status: "partial", gaps: ["证据不足", "复核未完成", "  ", "证据不足"] });
    initial.messages.unshift(
      { id: "old", run_id: "past", role: "assistant", status: "partial", content: "原稿", superseded_by: "new" },
      { id: "new", run_id: "past", role: "assistant", status: "partial", content: "保留的答复" },
    );
    initial.messages.push({ id: "latest", run_id: "r-a", role: "assistant", content: "最新答复" });
    fixture(initial);
    await ready();
    const summary = screen.getByText(/回答限制/);
    expect(summary.closest("article")).toHaveTextContent("保留的答复");
    expect(screen.queryByText("已解决的旧限制")).not.toBeInTheDocument();
    expect(screen.getByText("证据不足")).not.toBeVisible();
    fireEvent.click(summary);
    expect(screen.getByText("证据不足")).toBeVisible();
    expect(screen.getByText("复核未完成")).toBeVisible();
    expect(within(summary.closest("details")!).getAllByRole("listitem")).toHaveLength(2);
    fireEvent.click(summary);
    expect(screen.getByText("复核未完成")).not.toBeVisible();
  });

  it("回答限制随 run.partial 到达，保留已定稿正文且不重复显示顶部提示", async () => {
    fixture();
    await ready();
    await emit(event("message.finalized", 11, { message_id: "answer", revision: 2, text: "本次答复" }));
    expect(screen.queryByText(/回答限制/)).not.toBeInTheDocument();
    await emit(event("run.partial", 12, { gaps: ["无法验证引用 D1"] }));
    const summary = screen.getByText(/回答限制/);
    expect(summary.closest("article")).toHaveTextContent("本次答复");
    fireEvent.click(summary);
    expect(screen.getByText("无法验证引用 D1")).toBeVisible();
    expect(screen.queryByText(/部分完成：/)).not.toBeInTheDocument();
  });

  it("回答限制在无正文时只沿用原有状态提示", async () => {
    fixture();
    await ready();
    await emit(event("run.partial", 11, { gaps: ["未取得运行记录"] }));
    expect(screen.getByText("部分完成：未取得运行记录")).toBeVisible();
    expect(screen.queryByText(/回答限制/)).not.toBeInTheDocument();
  });

  it("回答限制在新草稿仅有空白时不会被上一份正文遮蔽", async () => {
    const initial = snapshot("a", "partial");
    initial.runs[0].gaps = ["未生成新的答复"];
    initial.messages.push(
      { id: "old", run_id: "r-a", role: "assistant", status: "partial", content: "旧答复", superseded_by: "new" },
      { id: "new", run_id: "r-a", role: "assistant", status: "partial", content: "   " },
    );
    fixture(initial);
    await ready();
    expect(screen.getByText("部分完成：未生成新的答复")).toBeVisible();
    expect(screen.queryByText(/回答限制/)).not.toBeInTheDocument();
  });

  it("长会话中逐条显示流式回答和最终依据，历史指标不随增量或输入反复渲染", async () => {
    const initial = snapshot();
    const metrics = {
      attempt: 1, elapsed_ms: 100, model_calls: 1, reported_tokens: 123, unknown_usage_calls: 0,
      cache_hits: 0, cache_misses: 1, cache_errors: 0, cache_disabled: 0,
      strategies: { direct: 1, rewrite: 0, split: 0 },
    };
    for (let n = 0; n < 30; n++) {
      const id = "history-" + n;
      initial.runs.unshift({ id, status: "completed", attempt: 1, metrics });
      initial.messages.unshift(
        { id: "q-" + n, run_id: id, role: "user", content: "历史问题" + n },
        { id: "a-" + n, run_id: id, role: "assistant", content: "历史答复" + n, status: "completed" },
      );
    }
    // Spy on the real per-run child, without replacing its rendering or the Markdown renderer.
    const renders = vi.spyOn(metricsView, "RunMetrics");
    const historyCalls = () => renders.mock.calls.filter(([props]) => props.run?.id.startsWith("history-")).length;
    try {
      fixture(initial);
      await ready();
      expect(screen.getAllByText(/第 1 次执行/)).toHaveLength(30);
      expect(historyCalls()).toBeGreaterThanOrEqual(30);
      renders.mockClear();
      for (let i = 0; i < 10; i++) {
        await emit(event("message.delta", i + 11, { message_id: "answer", revision: i + 2, text: String(i) }));
        expect(screen.getByText("0123456789".slice(0, i + 1))).toBeInTheDocument();
      }
      const streamed = historyCalls();
      renders.mockClear();
      fireEvent.change(screen.getByLabelText("输入问题"), { target: { value: "下一个问题" } });
      expect(screen.getByLabelText("输入问题")).toHaveValue("下一个问题");
      const typed = historyCalls();
      await emit(event("message.finalized", 21, {
        message_id: "answer", revision: 12, text: "完整答复[D1]", citations: [{ id: "D1", quote: "当前依据" }],
      }));
      await emit(event("run.completed", 22, { metrics: { ...metrics, attempt: 2, reported_tokens: 456 } }));
      const latest = screen.getByText("完整答复[D1]").closest("article")!;
      expect(latest).toHaveTextContent("第 2 次执行");
      expect(latest).toHaveTextContent("456 tokens");
      fireEvent.click(within(latest).getByLabelText("查看引用"));
      expect(await screen.findByText("当前依据")).toBeVisible();
      expect({ streamed, typed }).toEqual({ streamed: 0, typed: 0 });
    } finally {
      renders.mockRestore();
    }
  });

  it("跟随新回答，上翻阅读时保持位置，回到底部后继续跟随", async () => {
    let resize: (() => void) | undefined;
    vi.stubGlobal("ResizeObserver", class {
      constructor(private changed: () => void) {}
      observe(node: Element) {
        if (node.getAttribute("aria-label") === "对话内容") resize = this.changed;
      }
      unobserve() {}
      disconnect() {}
    });
    fixture();
    await ready();
    const viewport = screen.getByRole("region", { name: "对话内容" }).parentElement!;
    let height = 2000;
    Object.defineProperties(viewport, {
      clientHeight: { value: 400 },
      scrollHeight: { get: () => height },
    });
    resize?.();
    expect(viewport.scrollTop).toBeGreaterThanOrEqual(1600);
    fireEvent.scroll(viewport, { target: { scrollTop: 500 } });
    height += 100;
    resize?.();
    expect(viewport.scrollTop).toBe(500);
    fireEvent.scroll(viewport, { target: { scrollTop: 1700 } });
    height += 100;
    resize?.();
    expect(viewport.scrollTop).toBeGreaterThanOrEqual(1800);
  });

  it("loads new A before a retired same-URL snapshot releases its browser cache transaction", async () => {
    const f = fixture(snapshot("a", "completed", 1));
    const old = deferred<Response>();
    f.handlers.snapshot = (id, count, init) => {
      if (id !== "a" || count === 1) return;
      if (count === 2) return old.promise;
      // Mirrors the independently observed native Chromium cache transaction:
      // default fetch waits for the in-flight same URL, no-store proceeds.
      if (init?.cache !== "no-store") return old.promise.then(() => Response.json(f.snapshots.a));
    };
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "刷新会话" }));
    await waitFor(() => expect(f.reads.a).toBe(2));
    f.snapshots.a = { ...snapshot("a", "completed", 1), messages: [{ id: "new-a", run_id: "r-a", role: "assistant", content: "新A无需等待旧快照", revision: 2, status: "completed" }] };
    try {
      await select("b");
      fireEvent.click(screen.getByRole("button", { name: "会话a" }));
      expect(await screen.findByText("新A无需等待旧快照")).toBeVisible();
    } finally {
      await act(async () => { old.resolve(Response.json({ detail: "旧缓存事务释放" }, { status: 503 })); });
    }
    expect(screen.queryByText("旧缓存事务释放")).not.toBeInTheDocument();
  }, 15000);

  it("keeps old partial content and equal-revision replacement relationship with separate new body and citations", async () => {
    const initial = snapshot();
    initial.messages.push({ id: "old", run_id: "r-a", role: "assistant", content: "旧半段", status: "partial", revision: 7, citations: [{ id: "D1", quote: "旧引用" }] });
    fixture(initial); await ready();
    await emit(event("message.superseded", 11, { message_id: "old", replacement_message_id: "new", revision: 7 }), event("message.delta", 12, { message_id: "new", text: "新", revision: 2 }), event("message.delta", 13, { message_id: "new", text: "正文", revision: 3 }));
    expect(thread().getByText("旧半段", { exact: true })).toBeVisible();
    expect(thread().getByText("新正文", { exact: true })).toBeVisible();
    await emit(event("message.finalized", 14, { message_id: "new", text: "新正文", revision: 4, citations: [{ id: "D2", quote: "新引用" }] }));
    const citations = screen.getAllByRole("button", { name: "查看引用" });
    expect(citations).toHaveLength(2);
    fireEvent.click(citations[1]);
    expect(await screen.findByText("新引用", { exact: true })).toBeVisible();
    expect(screen.queryByText("旧引用", { exact: true })).not.toBeInTheDocument();
  });

  it("does not let stale revision replace the newer body and clears explicit empty citations", async () => {
    const initial = snapshot();
    initial.messages.push({ id: "new", run_id: "r-a", role: "assistant", content: "已保存", status: "streaming", revision: 5, citations: [{ id: "D1", quote: "候选引用" }] });
    fixture(initial); await ready();
    await emit(event("message.delta", 11, { message_id: "new", text: "过期", revision: 4 }));
    expect(thread().getByText("已保存", { exact: true })).toBeVisible();
    await emit(event("message.finalized", 12, { message_id: "new", text: "已核对正文", revision: 6, citations: [] }));
    expect(thread().getByText("已核对正文", { exact: true })).toBeVisible();
    expect(thread().queryByText(/过期/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "查看引用" })).not.toBeInTheDocument();
  });

  it("ignores an old-attempt terminal without stopping the new stream or displaying its failure", async () => {
    fixture(); await ready();
    const stream = transport.instances.at(-1)!;
    await emit(event("run.failed", 11, { error: "OldAttempt", message: "过期故障" }, 1));
    expect(stream.stop).not.toHaveBeenCalled();
    expect(screen.queryByText(/过期故障/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "取消运行" })).not.toBeDisabled();
    await emit(event("message.finalized", 12, { message_id: "new", text: "当前回答", revision: 2, citations: [] }), event("run.completed", 13));
    expect(thread().getByText("当前回答", { exact: true })).toBeVisible();
    expect(screen.getByRole("button", { name: "取消运行" })).toBeDisabled();
  });

  it("keeps message terminal distinct from run terminal and accepts tail tools", async () => {
    fixture(); await ready();
    const stream = transport.instances.at(-1)!;
    await emit(event("message.finalized", 11, { message_id: "new", text: "已结束正文", revision: 2 }));
    expect(stream.stop).not.toHaveBeenCalled();
    await emit(event("tool.completed", 12, { tool: "尾部核验" }), event("run.completed", 13));
    expect(screen.getByText(/工具调用（1）/)).toBeVisible();
    expect(stream.stop).toHaveBeenCalledTimes(1);
  });

  it("advances actual attempt on run.started and ignores lower-attempt late final", async () => {
    fixture(snapshot("a", "queued", 1)); await ready();
    await emit(event("run.started", 11, { attempt: 2 }), event("message.delta", 12, { message_id: "new", text: "当前", revision: 2 }), event("message.finalized", 13, { message_id: "old", text: "旧回答", revision: 9 }, 1));
    expect(thread().getByText("当前", { exact: true })).toBeVisible();
    await emit(event("message.finalized", 14, { message_id: "new", text: "当前回答", revision: 3 }));
    expect(thread().getByText("当前回答", { exact: true })).toBeVisible();
    expect(thread().queryByText("旧回答", { exact: true })).not.toBeInTheDocument();
  });

  it("does not show historical parent failure as successful retry child error", async () => {
    const initial = snapshot("a", "failed", 1);
    initial.runs[0].error = { type: "ParentError", message: "历史父错误" };
    initial.runs.push({ id: "child", parent_run_id: "r-a", status: "completed", attempt: 1, last_seq: 3 });
    fixture(initial); await ready();
    expect(screen.queryByText(/历史父错误/)).not.toBeInTheDocument();
  });

  it.each(["success", "failure"])("ignores old A snapshot %s after A to B to A", async (kind) => {
    const gate = deferred<Response>();
    const f = fixture(); f.handlers.snapshot = (id, count) => id === "a" && count === 1 ? gate.promise : undefined;
    await waitFor(() => expect(f.reads.a).toBe(1));
    await select("b"); await select("a");
    await act(async () => {
      if (kind === "failure") gate.reject(new Error("最早A的旧失败"));
      else { const stale = snapshot(); stale.messages[0].content = "最早A的旧正文"; gate.resolve(Response.json(stale)); }
    });
    expect(thread().getByText("问题a", { exact: true })).toBeVisible();
    expect(screen.queryByText(/最早A的旧/)).not.toBeInTheDocument();
  });

  it("ignores retired stream events, statuses and unauthorized errors after same-chat refresh", async () => {
    fixture(); await ready(); const retired = transport.instances.at(-1)!;
    fireEvent.click(screen.getByRole("button", { name: "刷新会话" }));
    await waitFor(() => expect(transport.instances).toHaveLength(2));
    await act(async () => { retired.options.onEvent?.(event("run.failed", 99, { message: "退休流错误" })); retired.options.onStatus?.("reconnecting"); retired.options.onError?.({ code: "unauthorized", message: "退休认证错误" }); });
    expect(screen.queryByText(/退休/)).not.toBeInTheDocument();
    expect(screen.getByText("实时连接", { exact: true })).toBeVisible();
    expect(sessionStorage.getItem("techresearch_token")).toBe("recovery-components-test");
  });

  it("does not let an old cancel response stop or alter the fresh same-chat subscription", async () => {
    const gate = deferred<Response>(); const f = fixture();
    f.handlers.request = (url) => url.endsWith("/cancel") ? gate.promise : undefined;
    await ready(); fireEvent.click(screen.getByRole("button", { name: "取消运行" }));
    await waitFor(() => expect(f.requests).toHaveLength(1));
    fireEvent.click(screen.getByRole("button", { name: "刷新会话" }));
    await waitFor(() => expect(transport.instances).toHaveLength(2));
    const fresh = transport.instances.at(-1)!;
    await act(async () => gate.resolve(Response.json({ status: "cancelled" })));
    expect(fresh.stop).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "取消运行" })).not.toBeDisabled();
  });

  it("does not let old send finally release the current send busy guard", async () => {
    const first = deferred<Response>(); const second = deferred<Response>();
    const f = fixture(snapshot("a", "completed", 1));
    f.handlers.request = (url) => url.endsWith("/messages") ? f.requests.filter(row => row.url.endsWith("/messages")).length === 1 ? first.promise : second.promise : undefined;
    await ready(); send("旧发送"); await waitFor(() => expect(f.requests).toHaveLength(1));
    await select("b"); send("新发送");
    await waitFor(() => expect(f.requests).toHaveLength(2));
    await act(async () => first.resolve(Response.json({ run_id: "retired", message: { id: "retired-user" } })));
    expect(screen.getByLabelText("输入问题")).toHaveAttribute("readonly");
    fireEvent.keyDown(screen.getByLabelText("输入问题"), { key: "Enter", code: "Enter" });
    expect(f.requests).toHaveLength(2);
    await act(async () => second.resolve(Response.json({ run_id: "b-next", message: { id: "b-next-user" } })));
  });

  it.each(["success", "failure"])("ignores old A send %s after A to B to A without changing the new draft", async (kind) => {
    const gate = deferred<Response>();
    const f = fixture(snapshot("a", "completed", 1));
    f.handlers.request = (url) => url.endsWith("/messages") ? gate.promise : undefined;
    await ready(); send("最早A发送");
    await waitFor(() => expect(f.requests).toHaveLength(1));
    await select("b"); await select("a");
    fireEvent.change(screen.getByLabelText("输入问题"), { target: { value: "当前A草稿" } });
    await act(async () => {
      if (kind === "failure") gate.reject(new Error("最早A发送失败"));
      else gate.resolve(Response.json({ run_id: "old-send", message: { id: "old-user" } }));
    });
    expect(screen.getByLabelText("输入问题")).toHaveValue("当前A草稿");
    expect(thread().queryByText(/最早A发送/)).not.toBeInTheDocument();
    expect(screen.queryByText(/最早A发送失败/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "发送" })).not.toBeDisabled();
  }, 15000);

  it("retired create success cannot navigate away from a newer conversation send or release its busy state", async () => {
    const created = deferred<Response>();
    const sending = deferred<Response>();
    const f = fixture(snapshot("a", "completed", 1));
    f.snapshots.c = snapshot("c", "completed", 1);
    f.handlers.request = (url, body) => {
      if (url.endsWith("/api/v2/conversations") && body) return created.promise;
      if (url.endsWith("/messages")) return sending.promise;
    };
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "新建会话" }));
    await waitFor(() => expect(f.requests).toHaveLength(1));
    await select("b"); send("B的新发送");
    await waitFor(() => expect(f.requests).toHaveLength(2));
    try {
      await act(async () => created.resolve(Response.json({ id: "c", title: "会话c" })));
      expect(screen.getByRole("heading", { name: "会话b" })).toBeVisible();
      expect(screen.getByLabelText("输入问题")).toHaveValue("B的新发送");
      expect(screen.getByLabelText("输入问题")).toHaveAttribute("readonly");
    } finally {
      await act(async () => sending.resolve(Response.json({ run_id: "b-next", message: { id: "b-next-user" } })));
    }
  });

  it("upload failure stays in the document library while a newer conversation keeps its send busy state", async () => {
    const importing = deferred<Response>();
    const sending = deferred<Response>();
    const f = fixture(snapshot("a", "completed", 1));
    f.snapshots.b.runs[0].status = "failed";
    f.snapshots.b.runs[0].error = { type: "CurrentB", message: "B当前错误" };
    f.handlers.request = (url, body) => {
      if (url.endsWith("/sources") && body) return importing.promise;
      if (url.endsWith("/messages")) return sending.promise;
    };
    await ready();
    const content = "本地队列手册";
    const document = new File([content], "queue.md", { type: "text/markdown" });
    Object.defineProperty(document, "arrayBuffer", { value: async () => new TextEncoder().encode(content).buffer });
    fireEvent.change(screen.getByLabelText("选择要上传的文档"), { target: { files: [document] } });
    await waitFor(() => expect(f.requests).toHaveLength(1));
    await select("b");
    expect(screen.getByText(/B当前错误/)).toBeVisible();
    send("B的新发送");
    await waitFor(() => expect(f.requests).toHaveLength(2));
    try {
      await act(async () => importing.resolve(Response.json({ detail: "文档服务暂时不可用" }, { status: 503 })));
      expect(within(screen.getByRole("complementary")).getByRole("alert")).toHaveTextContent("文档服务暂时不可用");
      expect(within(screen.getByRole("main")).queryByText("文档服务暂时不可用")).not.toBeInTheDocument();
      expect(screen.getByLabelText("输入问题")).toHaveAttribute("readonly");
      fireEvent.keyDown(screen.getByLabelText("输入问题"), { key: "Enter", code: "Enter" });
      expect(f.requests).toHaveLength(2);
    } finally {
      await act(async () => sending.resolve(Response.json({ run_id: "b-next", message: { id: "b-next-user" } })));
    }
  });

  it("handles current snapshot failure without an unhandled rejection and allows refresh retry", async () => {
    const f = fixture(); await ready();
    f.handlers.snapshot = (id, count) => id === "a" && count === 2 ? Response.json({ detail: "本次快照失败" }, { status: 503 }) : undefined;
    fireEvent.click(screen.getByRole("button", { name: "刷新会话" }));
    expect(await screen.findByText("本次快照失败", { exact: true })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "刷新会话" }));
    await waitFor(() => expect(f.reads.a).toBe(3));
    expect(screen.queryByText("本次快照失败", { exact: true })).not.toBeInTheDocument();
  });
});
