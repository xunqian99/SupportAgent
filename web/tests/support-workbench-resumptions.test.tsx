import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { App as AntApp, ConfigProvider } from "antd";
import SupportWorkbench from "../src/support-workbench";

// B06-D component contracts. These are explicit HTTP fixtures, not PG/broker or
// real-provider acceptance; the separate browser driver verifies native HTTP.
type Run = {
  id: string; conversation_id: string; status: string; attempt: number; last_seq: number;
  parent_run_id?: string; error?: { type: string; message: string };
};
type Message = { id: string; conversation_id: string; run_id: string; role: string; content: string; status: string; revision: number };
type Snapshot = { conversation: { id: string; title: string; confirmed_context: object; context_revision: number }; runs: Run[]; messages: Message[] };
type Operation = "retry" | "resume";
type Submission = { operation: Operation; runId: string; body: Record<string, unknown>; bearer: string | null };
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value));
const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((complete) => { resolve = complete; });
  return { promise, resolve };
}

function fixture(options: { status?: string; attempt?: number } = {}) {
  const conversation = (id: string, title: string) => ({ id, title, confirmed_context: {}, context_revision: 0 });
  const run = (id: string, chat: string, status: string, attempt = 1): Run => ({
    id, conversation_id: chat, status, attempt, last_seq: 7,
    ...(status === "failed" ? { error: { type: "FixtureError", message: "父运行已知失败" } } : {}),
  });
  const message = (id: string, chat: string, runId: string, content: string, role = "assistant"): Message => ({
    id, conversation_id: chat, run_id: runId, role, content, status: role === "user" ? "accepted" : "partial", revision: 3,
  });
  const snapshots: Record<string, Snapshot> = {
    "recover-a": { conversation: conversation("recover-a", "恢复会话 A"), runs: [run("parent-a", "recover-a", options.status || "failed", options.attempt || 1)],
      messages: [message("question-a", "recover-a", "parent-a", "原问题 A", "user"), message("old-a", "recover-a", "parent-a", "原尝试已保存片段 A")] },
    "recover-b": { conversation: conversation("recover-b", "恢复会话 B"), runs: [run("parent-b", "recover-b", "failed")],
      messages: [message("question-b", "recover-b", "parent-b", "原问题 B", "user"), message("old-b", "recover-b", "parent-b", "新会话安全正文 B")] },
  };
  const controls: Submission[] = [];
  const reports: { runId: string; body: Record<string, unknown> }[] = [];
  const subscriptions: { runId: string; afterSeq: number; lastEventId: string | null; controller: ReadableStreamDefaultController<Uint8Array>; closed: boolean }[] = [];
  const snapshotReads: Record<string, number> = { "recover-a": 0, "recover-b": 0 };
  const accepted = new Map<string, object>();
  let handler: ((request: Submission, accept: () => Response) => Promise<Response> | Response) | undefined;
  const accept = (request: Submission): Response => {
    const chat = request.runId === "parent-b" ? "recover-b" : "recover-a";
    const view = snapshots[chat];
    const parent = view.runs.find(item => item.id === request.runId)!;
    const key = `${request.runId}:${request.operation}:${String(request.body.client_request_id)}`;
    if (accepted.has(key)) return Response.json(accepted.get(key), { status: 202 });
    let result: object;
    if (request.operation === "resume") {
      parent.status = "queued";
      parent.last_seq++;
      result = { id: "grant-" + chat, run_id: parent.id, conversation_id: chat,
        client_request_id: request.body.client_request_id, from_attempt: parent.attempt, target_attempt: parent.attempt + 1,
        accepted_seq: parent.last_seq, accepted_at: "2026-11-24T00:00:00Z" };
    } else {
      const id = `child-${chat}-${[...accepted.keys()].filter(item => item.startsWith(request.runId + ":retry:")).length + 1}`;
      const user = message("user-" + id, chat, id, chat === "recover-a" ? "原问题 A" : "原问题 B", "user");
      view.messages.push(user);
      view.runs.push({ ...run(id, chat, "queued"), last_seq: 1, parent_run_id: parent.id });
      result = { conversation_id: chat, run_id: id, message: user, parent_run_id: parent.id,
        client_request_id: request.body.client_request_id, context_snapshot: {}, context_revision: 0 };
    }
    accepted.set(key, result);
    return Response.json(result, { status: 202 });
  };
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/api/v2/conversations")) return Response.json(Object.values(snapshots).map(item => item.conversation));
    if (url.endsWith("/api/v2/sources") || url.endsWith("/api/v2/environments")) return Response.json([]);
    const snapshot = /\/conversations\/(recover-[ab])\/snapshot$/.exec(url);
    if (snapshot) { snapshotReads[snapshot[1]]++; return Response.json(clone(snapshots[snapshot[1]])); }
    const control = /\/runs\/([^/]+)\/(resume|retry)$/.exec(url);
    if (control) {
      const request: Submission = { operation: control[2] as Operation, runId: control[1], body: JSON.parse(String(init?.body)), bearer: new Headers(init?.headers).get("Authorization") };
      controls.push(request);
      return handler ? handler(request, () => accept(request)) : accept(request);
    }
    const report = /\/runs\/([^/]+)\/reports$/.exec(url);
    if (report) {
      reports.push({ runId: report[1], body: JSON.parse(String(init?.body)) });
      return Response.json({ version: 1, markdown: "# 已保存报告", html: "<html>已保存报告</html>" });
    }
    const events = /\/runs\/([^/]+)\/events\?(.+)$/.exec(url);
    if (events) {
      const row = { runId: events[1], afterSeq: Number(new URLSearchParams(events[2]).get("after_seq")), lastEventId: new Headers(init?.headers).get("Last-Event-ID"), controller: undefined as unknown as ReadableStreamDefaultController<Uint8Array>, closed: false };
      return new Response(new ReadableStream<Uint8Array>({
        start(controller) {
          row.controller = controller;
          subscriptions.push(row);
          init?.signal?.addEventListener("abort", () => { if (!row.closed) { row.closed = true; controller.close(); } }, { once: true });
        },
        cancel() { row.closed = true; },
      }), { headers: { "Content-Type": "text/event-stream" } });
    }
    throw new Error("Unexpected recovery component fixture path: " + url);
  });
  vi.stubGlobal("fetch", fetcher);
  return {
    snapshots, controls, reports, subscriptions, snapshotReads, fetcher,
    setHandler(value: typeof handler) { handler = value; },
    emit(runId: string, seq: number, type: string, payload: Record<string, unknown>, attempt = 1) {
      for (const stream of subscriptions.filter(item => item.runId === runId && !item.closed && seq > item.afterSeq)) {
        stream.controller.enqueue(new TextEncoder().encode(`id: ${seq}\nevent: ${type}\ndata: ${JSON.stringify({ run_id: runId, seq, type, payload, attempt })}\n\n`));
      }
    },
  };
}

async function mount() {
  render(<ConfigProvider><AntApp><SupportWorkbench /></AntApp></ConfigProvider>);
  await screen.findByText("原尝试已保存片段 A");
}

describe("B06-D owner controls, uncertain submissions and attempt reports", () => {
  let restoreDownloads: (() => void)[] = [];
  beforeEach(() => {
    sessionStorage.setItem("techresearch_token", "recovery-component-token");
    const create = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:recovery-report");
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    restoreDownloads = [() => create.mockRestore(), () => revoke.mockRestore(), () => click.mockRestore()];
  });
  afterEach(() => { cleanup(); sessionStorage.clear(); vi.unstubAllGlobals(); restoreDownloads.forEach(restore => restore()); vi.clearAllMocks(); });

  it("重新尝试仅POST原父run的UUID，并在原会话展示关联新run", async () => {
    const f = fixture();
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "重新尝试" }));
    await waitFor(() => expect(f.controls).toHaveLength(1));
    expect(f.controls[0].runId).toBe("parent-a");
    expect(Object.keys(f.controls[0].body)).toEqual(["client_request_id"]);
    expect(f.controls[0].body.client_request_id).toMatch(uuidPattern);
    expect(f.controls[0].bearer).toBe("Bearer recovery-component-token");
    await waitFor(() => expect(f.subscriptions.some(item => item.runId === "child-recover-a-1")).toBe(true));
    await act(async () => {
      f.emit("child-recover-a-1", 2, "run.started", { attempt: 1 });
      f.emit("child-recover-a-1", 3, "message.finalized", { message_id: "child-answer", text: "新run独立回答", revision: 2, citations: [] });
      f.emit("child-recover-a-1", 4, "run.completed", {});
    });
    expect(await screen.findByText("新run独立回答")).toBeVisible();
    expect(screen.getByRole("heading", { name: "恢复会话 A" })).toBeVisible();
    expect(screen.getByText("原尝试已保存片段 A")).toBeVisible();
    expect(screen.queryByText(/运行失败.*父运行已知失败/)).not.toBeInTheDocument();
  });

  it("继续原运行发送严格的原attempt，读取queued快照并在accepted_seq后订阅", async () => {
    const f = fixture({ status: "partial" });
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "继续原运行" }));
    await waitFor(() => expect(f.controls).toHaveLength(1));
    const body = f.controls[0].body;
    expect(Object.keys(body).sort()).toEqual(["client_request_id", "expected_attempt"]);
    expect(body.client_request_id).toMatch(uuidPattern);
    expect(body.expected_attempt).toBe(1);
    expect(f.snapshots["recover-a"].runs[0]).toMatchObject({ id: "parent-a", status: "queued", attempt: 1, last_seq: 8 });
    await waitFor(() => expect(f.snapshotReads["recover-a"]).toBeGreaterThanOrEqual(2));
    await waitFor(() => expect(f.subscriptions).toHaveLength(1));
    expect(f.subscriptions[0]).toMatchObject({ runId: "parent-a", afterSeq: 8, lastEventId: "8" });
    expect(screen.getByText("原尝试已保存片段 A")).toBeVisible();
    // The authorization is not a claim. Only the actual started event advances
    // the run; report keys below verify that later UI follows actual attempts.
    expect(screen.getByRole("button", { name: "取消运行" })).toBeEnabled();
    expect(f.snapshots["recover-a"].runs).toHaveLength(1);
  });

  it("同一操作双击只提交一次且不并发提交另一个恢复操作", async () => {
    const f = fixture();
    const response = deferred<Response>();
    f.setHandler(() => response.promise);
    await mount();
    const retry = screen.getByRole("button", { name: "重新尝试" });
    const resume = screen.getByRole("button", { name: "继续原运行" });
    act(() => { fireEvent.click(retry); fireEvent.click(retry); fireEvent.click(resume); });
    expect(f.controls).toHaveLength(1);
    expect(retry).toBeDisabled();
    expect(resume).toBeDisabled();
    await act(async () => { response.resolve(Response.json({ code: "active_run", detail: "会话已有活动运行" }, { status: 409 })); });
  });

  it.each([
    { operation: "retry" as const, failure: "503" }, { operation: "retry" as const, failure: "network" },
    { operation: "resume" as const, failure: "503" }, { operation: "resume" as const, failure: "network" },
  ])("$operation 的 $failure 结果不确定时复用UUID及完整原请求体", async ({ operation, failure }) => {
    const f = fixture();
    f.setHandler((_request, accept) => {
      const accepted = accept(); // Represents an acceptance whose acknowledgement was lost.
      if (f.controls.length > 1) return accepted;
      if (failure === "network") throw new TypeError("explicit component transport interruption");
      return Response.json({ code: "recovery_unavailable", detail: "请使用同一请求标识重试" }, { status: 503 });
    });
    await mount();
    const label = operation === "retry" ? "重新尝试" : "继续原运行";
    fireEvent.click(screen.getByRole("button", { name: label }));
    await waitFor(() => expect(f.controls).toHaveLength(1));
    await waitFor(() => expect(screen.getByRole("button", { name: label })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: label }));
    await waitFor(() => expect(f.controls).toHaveLength(2));
    expect(f.controls[1].body).toEqual(f.controls[0].body);
    expect(f.controls[1].body.client_request_id).toMatch(uuidPattern);
    expect(f.controls.map(item => item.operation)).toEqual([operation, operation]);
    expect(f.controls.map(item => item.runId)).toEqual(["parent-a", "parent-a"]);
    if (operation === "resume") expect(f.controls[1].body.expected_attempt).toBe(1);
    expect(f.snapshots["recover-a"].runs).toHaveLength(operation === "retry" ? 2 : 1);
  });

  it("409刷新服务端状态并展示安全原因，不自动改成retry或重发POST", async () => {
    const f = fixture();
    f.setHandler(() => {
      f.snapshots["recover-a"].messages[1].content = "服务器刷新后的阶段正文";
      return Response.json({ code: "wall_budget_exceeded", detail: "原运行预算已耗尽，请重新尝试" }, { status: 409 });
    });
    await mount();
    const beforeReads = f.snapshotReads["recover-a"];
    fireEvent.click(screen.getByRole("button", { name: "继续原运行" }));
    expect(await screen.findByText("原运行预算已耗尽，请重新尝试")).toBeVisible();
    expect(await screen.findByText("服务器刷新后的阶段正文")).toBeVisible();
    expect(f.snapshotReads["recover-a"]).toBeGreaterThan(beforeReads);
    expect(f.controls).toHaveLength(1);
    expect(f.controls[0].operation).toBe("resume");
  });

  it("同attempt的Markdown和HTML下载使用同一包含attempt的报告键", async () => {
    const f = fixture({ status: "completed", attempt: 1 });
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "下载 Markdown 报告" }));
    await waitFor(() => expect(f.reports).toHaveLength(1));
    await waitFor(() => expect(screen.getByRole("button", { name: "下载 HTML 报告" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "下载 HTML 报告" }));
    await waitFor(() => expect(f.reports).toHaveLength(2));
    expect(f.reports.map(item => item.body)).toEqual([
      { operation_key: "workbench:parent-a:attempt:1:report" },
      { operation_key: "workbench:parent-a:attempt:1:report" },
    ]);
  });

  it("同run快照进入实际attempt2后新建报告键，不复用attempt1的版本", async () => {
    const f = fixture({ status: "completed", attempt: 1 });
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "下载 Markdown 报告" }));
    await waitFor(() => expect(f.reports).toHaveLength(1));
    f.snapshots["recover-a"].runs[0].attempt = 2;
    f.snapshots["recover-a"].messages[1].content = "第二次尝试已保存正文";
    fireEvent.click(screen.getByRole("button", { name: "刷新会话" }));
    await screen.findByText("第二次尝试已保存正文");
    fireEvent.click(screen.getByRole("button", { name: "下载 HTML 报告" }));
    await waitFor(() => expect(f.reports).toHaveLength(2));
    expect(f.reports.map(item => item.body.operation_key)).toEqual([
      "workbench:parent-a:attempt:1:report", "workbench:parent-a:attempt:2:report",
    ]);
  });

  it("timed_out仍可下载含阶段正文的服务端报告", async () => {
    const f = fixture({ status: "timed_out", attempt: 2 });
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "下载 Markdown 报告" }));
    await waitFor(() => expect(f.reports).toHaveLength(1));
    expect(f.reports[0]).toEqual({ runId: "parent-a", body: { operation_key: "workbench:parent-a:attempt:2:report" } });
    expect(URL.createObjectURL).toHaveBeenCalled();
  });

  it("切换会话后旧操作202及finally不覆盖新会话或解除其新操作busy", async () => {
    const f = fixture();
    const aResponse = deferred<Response>();
    const bResponse = deferred<Response>();
    let acceptA!: () => Response;
    let acceptB!: () => Response;
    f.setHandler((request, accept) => {
      if (request.runId === "parent-a") { acceptA = accept; return aResponse.promise; }
      acceptB = accept;
      return bResponse.promise;
    });
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "重新尝试" }));
    await waitFor(() => expect(f.controls).toHaveLength(1));
    fireEvent.click(screen.getByRole("button", { name: "恢复会话 B" }));
    await screen.findByText("新会话安全正文 B");
    fireEvent.click(screen.getByRole("button", { name: "重新尝试" }));
    await waitFor(() => expect(f.controls).toHaveLength(2));
    await act(async () => { aResponse.resolve(acceptA()); });
    expect(screen.getByRole("heading", { name: "恢复会话 B" })).toBeVisible();
    expect(screen.getByText("新会话安全正文 B")).toBeVisible();
    expect(screen.getByRole("button", { name: "重新尝试" })).toBeDisabled();
    expect(f.subscriptions.some(item => item.runId.startsWith("child-recover-a"))).toBe(false);
    await act(async () => { bResponse.resolve(acceptB()); });
  }, 15000);
});
