import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { App as AntApp, ConfigProvider } from "antd";
import SupportWorkbench from "../src/support-workbench";
import SupportApp from "../src/support-app";

function renderApp() {
  return render(
    <ConfigProvider>
      <AntApp>
        <SupportWorkbench />
      </AntApp>
    </ConfigProvider>,
  );
}

type Submission = { content: string; client_message_id: string };

function chatFixture(options: { existing?: boolean; active?: boolean; firstFailure?: "network" | 409 | 422 | 503 } = {}) {
  const conversation = { id: "direct-chat", title: "技术问答", created_at: "2026-11-22T00:00:00Z" };
  const savedContext = { environment_id: "demo-a", service_id: "worker", component_version: "5.5" };
  const submissions: Submission[] = [];
  let created = false;
  let snapshotReads = 0;
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/api/v2/conversations")) {
      if (init?.method === "POST") {
        created = true;
        return Response.json(conversation, { status: 201 });
      }
      return Response.json(options.existing || created ? [conversation] : []);
    }
    if (url.endsWith("/api/v2/sources")) return Response.json([]);
    if (url.endsWith("/direct-chat/snapshot")) {
      snapshotReads++;
      return Response.json({
        conversation: options.existing ? { ...conversation, confirmed_context: savedContext, context_revision: 7 } : conversation,
        messages: options.existing ? [{ id: "previous-answer", run_id: "previous-run", role: "assistant", content: "历史回答" }] : [],
        runs: options.existing || options.active ? [{
          id: "previous-run", status: options.active ? "running" : "completed", last_seq: 0,
          context_snapshot: options.existing ? savedContext : undefined,
        }] : [],
      });
    }
    if (url.endsWith("/direct-chat/messages")) {
      const submission: Submission = JSON.parse(String(init?.body));
      submissions.push(submission);
      if (submissions.length === 1 && options.firstFailure === "network") throw new TypeError("network interrupted");
      if (submissions.length === 1 && typeof options.firstFailure === "number") {
        return Response.json({ detail: "消息暂未受理" }, { status: options.firstFailure });
      }
      return Response.json({
        run_id: "accepted-run",
        message: { id: "accepted-user", run_id: "accepted-run", role: "user", content: submission.content },
      }, { status: 202 });
    }
    if (url.includes("/runs/accepted-run/events")) {
      return new Response(
        'id: 1\nevent: message.finalized\ndata: {"run_id":"accepted-run","seq":1,"type":"message.finalized","payload":{"message_id":"assistant:accepted-run","revision":2,"text":"文档回答"}}\n\n' +
        'id: 2\nevent: run.completed\ndata: {"run_id":"accepted-run","seq":2,"type":"run.completed","payload":{}}\n\n',
        { headers: { "Content-Type": "text/event-stream" } },
      );
    }
    if (url.includes("/runs/previous-run/events")) return new Response("");
    throw new Error("Unexpected chat request " + url);
  });
  vi.stubGlobal("fetch", fetcher);
  return { submissions, fetcher, get snapshotReads() { return snapshotReads; } };
}

describe("直接对话", () => {
  const question = "Celery Worker 订阅队列怎么查？";

  beforeEach(() => { sessionStorage.setItem("techresearch_token", "test-token"); });
  afterEach(() => { cleanup(); vi.clearAllMocks(); sessionStorage.clear(); });

  async function sendQuestion() {
    fireEvent.change(screen.getByLabelText("输入问题"), { target: { value: question } });
    const send = screen.getByRole("button", { name: "发送" });
    await waitFor(() => expect(send).toBeEnabled());
    fireEvent.click(send);
  }

  it.each([
    { label: "新会话", existing: false },
    { label: "保存过诊断条件的历史会话", existing: true },
  ])("$label 可以直接发送问题", async ({ existing }) => {
    const fixture = chatFixture({ existing });
    renderApp();
    if (existing) {
      expect(await screen.findByText("历史回答")).toBeVisible();
    } else {
      fireEvent.click(await screen.findByRole("button", { name: "开始新会话" }));
      await screen.findByRole("heading", { name: "你想了解或排查什么？" });
    }
    await sendQuestion();

    expect(await screen.findByText("文档回答")).toBeVisible();
    expect(fixture.submissions).toEqual([{ content: question, client_message_id: expect.any(String) }]);
    expect(fixture.fetcher.mock.calls.some(([url]) => String(url).endsWith("/environments"))).toBe(false);
    expect(screen.queryByText(/诊断条件/)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/诊断条件/)).not.toBeInTheDocument();
    expect(screen.queryByText(/demo-a/)).not.toBeInTheDocument();
  });

  it("活动运行时禁止提交新问题", async () => {
    const fixture = chatFixture({ existing: true, active: true });
    renderApp();
    await screen.findByText("历史回答");
    const input = screen.getByLabelText("输入问题");
    fireEvent.change(input, { target: { value: question } });
    expect(screen.getByRole("button", { name: "发送" })).toBeDisabled();
    fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
    expect(fixture.submissions).toHaveLength(0);
  });

  it.each([422, "network", 503] as const)("%s 失败保留正文，提交结果不明时重试沿用原请求", async (failure) => {
    const fixture = chatFixture({ existing: true, firstFailure: failure });
    renderApp();
    await screen.findByText("历史回答");
    await sendQuestion();
    const uncertain = failure !== 422;
    const send = screen.getByRole("button", { name: "发送" });
    expect(await screen.findByText(uncertain ? /提交结果尚未确认/ : "消息暂未受理")).toBeVisible();
    await waitFor(() => expect(send).toBeEnabled());
    expect(fixture.submissions).toHaveLength(1);
    expect(screen.getByLabelText("输入问题")).toHaveValue(question);
    expect(within(screen.getByRole("region", { name: "对话内容" })).queryByText(question)).not.toBeInTheDocument();
    if (uncertain) expect(screen.getByLabelText("输入问题")).toHaveAttribute("readonly");

    fireEvent.click(send);
    await screen.findByText("文档回答");
    expect(fixture.submissions).toHaveLength(2);
    if (uncertain) expect(fixture.submissions[1]).toEqual(fixture.submissions[0]);
    expect(screen.getAllByText(question)).toHaveLength(1);
  });

  it("409 刷新会话并保留问题，等待用户再次发送", async () => {
    const fixture = chatFixture({ existing: true, firstFailure: 409 });
    renderApp();
    await screen.findByText("历史回答");
    await sendQuestion();

    expect(await screen.findByText(/会话状态已变化/)).toBeVisible();
    await waitFor(() => expect(fixture.snapshotReads).toBe(2));
    expect(fixture.submissions).toHaveLength(1);
    expect(screen.getByLabelText("输入问题")).toHaveValue(question);
    const send = screen.getByRole("button", { name: "发送" });
    await waitFor(() => expect(send).toBeEnabled());
    fireEvent.click(send);

    expect(await screen.findByText("文档回答")).toBeVisible();
    expect(fixture.submissions).toHaveLength(2);
    expect(fixture.submissions[1]).toEqual({ content: question, client_message_id: expect.any(String) });
  });
});

describe("SupportAgent v2 工作台", () => {
  beforeEach(() => {
    sessionStorage.setItem("techresearch_token", "test-token");
  });

  afterEach(() => {
    vi.clearAllMocks();
    cleanup();
    sessionStorage.clear();
  });

  it.each(["live", "snapshot"])("B01：%s 追问结束后等待用户补充，下一轮仍可发送", async (mode) => {
    let subscriptions = 0;
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const response = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
      if (url.endsWith("/api/v2/conversations")) return response([{ id: "b01-chat", title: "多轮诊断", created_at: "2026-11-22T00:00:00Z" }]);
      if (url.endsWith("/api/v2/sources")) return response([]);
      if (url.endsWith("/b01-chat/snapshot")) return response({
        conversation: { id: "b01-chat", title: "多轮诊断" },
        messages: mode === "snapshot" ? [{ id: "clarification", run_id: "b01-first", role: "assistant", content: "请提供环境。", status: "completed" }] : [],
        runs: [{ id: "b01-first", status: mode === "snapshot" ? "awaiting_input" : "running", last_seq: mode === "snapshot" ? 3 : 1 }],
      });
      if (url.includes("/runs/b01-first/events")) {
        subscriptions++;
        return new Response(
          'id: 2\nevent: message.finalized\ndata: {"run_id":"b01-first","seq":2,"type":"message.finalized","payload":{"message_id":"assistant:b01-first","revision":2,"text":"请提供环境。"}}\n\n' +
          'id: 3\nevent: run.awaiting_input\ndata: {"run_id":"b01-first","seq":3,"type":"run.awaiting_input","payload":{"question":"请提供环境。"}}\n\n',
          { status: 200, headers: { "Content-Type": "text/event-stream" } },
        );
      }
      if (url.endsWith("/b01-chat/messages")) {
        expect(JSON.parse(String(init?.body)).content).toBe("环境是 demo-a");
        return new Response(JSON.stringify({ run_id: "b01-second", message: { id: "follow-up" } }), { status: 202 });
      }
      if (url.includes("/runs/b01-second/events")) return new Response(
        'id: 1\nevent: message.finalized\ndata: {"run_id":"b01-second","seq":1,"type":"message.finalized","payload":{"message_id":"assistant:b01-second","revision":2,"text":"收到新条件。"}}\n\n' +
        'id: 2\nevent: run.completed\ndata: {"run_id":"b01-second","seq":2,"type":"run.completed","payload":{}}\n\n',
        { status: 200, headers: { "Content-Type": "text/event-stream" } },
      );
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);
    renderApp();
    expect(await screen.findByText("请提供环境。")).toBeVisible();
    await waitFor(() => expect(screen.getByRole("button", { name: "取消运行" })).toBeDisabled());
    expect(screen.getByText("等待补充信息")).toBeVisible();
    expect(subscriptions).toBe(mode === "live" ? 1 : 0);
    fireEvent.change(screen.getByLabelText("输入问题"), { target: { value: "环境是 demo-a" } });
    fireEvent.click(screen.getByRole("button", { name: "发送" }));
    expect(await screen.findByText("收到新条件。")).toBeVisible();
    expect(screen.getByText("请提供环境。")).toBeVisible();
    expect(subscriptions).toBe(mode === "live" ? 1 : 0);
  });

  it("恢复会话快照并发送消息，最终结果替换增量草稿", async () => {
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) {
        return new Response(JSON.stringify([{ id: "c1", title: "RAG 选型", created_at: "2026-11-22T00:00:00Z" }]), { status: 200 });
      }
      if (url.endsWith("/api/v2/conversations/c1/snapshot")) {
        return new Response(JSON.stringify({ conversation: { id: "c1", title: "RAG 选型" }, messages: [], runs: [] }), { status: 200 });
      }
      if (url.endsWith("/api/v2/conversations/c1/messages")) {
        expect(init?.method).toBe("POST");
        return new Response(JSON.stringify({ conversation_id: "c1", run_id: "r1", message: { id: "m1" } }), { status: 202 });
      }
      if (url.includes("/api/v2/runs/r1/events")) {
        expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer test-token");
        return new Response(
          'id: 1\nevent: message.delta\ndata: {"run_id":"r1","seq":1,"type":"message.delta","payload":{"message_id":"assistant:r1","revision":2,"text":"草稿"}}\n\n' +
            'id: 2\nevent: message.finalized\ndata: {"run_id":"r1","seq":2,"type":"message.finalized","payload":{"message_id":"assistant:r1","revision":3,"text":"最终答案"}}\n\n' +
            'id: 3\nevent: run.completed\ndata: {"run_id":"r1","seq":3,"type":"run.completed","payload":{}}\n\n',
          { status: 200, headers: { "Content-Type": "text/event-stream" } },
        );
      }
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);

    renderApp();
    await screen.findByRole("heading", { name: "RAG 选型" });
    fireEvent.change(screen.getByLabelText("输入问题"), { target: { value: "比较 pgvector 和 Milvus" } });
    fireEvent.click(screen.getByRole("button", { name: "发送" }));

    expect(await screen.findByText("最终答案")).toBeVisible();
    expect(screen.queryByText("草稿")).not.toBeInTheDocument();
    expect(fetcher).toHaveBeenCalledWith(
      "/api/v2/conversations/c1/messages",
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("工具调用默认折叠，取消按钮调用 v2 取消接口", async () => {
    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) {
        return new Response(JSON.stringify([{ id: "c1", title: "诊断", created_at: "2026-11-22T00:00:00Z" }]), { status: 200 });
      }
      if (url.endsWith("/api/v2/conversations/c1/snapshot")) {
        return new Response(JSON.stringify({ conversation: { id: "c1", title: "诊断" }, messages: [], runs: [{ id: "r2", status: "running", attempt: 1, last_seq: 1 }] }), { status: 200 });
      }
      if (url.includes("/api/v2/runs/r2/events")) {
        return new Response('id: 2\nevent: tool.completed\ndata: {"run_id":"r2","seq":2,"type":"tool.completed","payload":{"tool":"get_worker_status","detail":"secret detail"}}\n\n', { status: 200 });
      }
      if (url.endsWith("/api/v2/runs/r2/cancel")) {
        return new Response(JSON.stringify({ id: "r2", status: "cancelled" }), { status: 200 });
      }
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);

    renderApp();
    await screen.findByRole("heading", { name: "诊断" });
    await screen.findByText(/工具调用/);
    expect(screen.queryByText("secret detail")).not.toBeInTheDocument();
    fireEvent.click(screen.getByText(/工具调用/));
    expect(await screen.findByText(/secret detail/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "取消运行" }));
    await waitFor(() => expect(fetcher).toHaveBeenCalledWith("/api/v2/runs/r2/cancel", expect.objectContaining({ method: "POST" })));
  });

  it("未登录时提供登录入口，成功后进入 v2 会话列表", async () => {
    sessionStorage.clear();
    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/login")) return new Response(JSON.stringify({ token: "logged-in" }), { status: 200 });
      if (url.endsWith("/api/v2/conversations")) return new Response(JSON.stringify([]), { status: 200 });
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);

    render(<SupportApp />);
    expect(screen.getByRole("heading", { name: "登录工作区" })).toBeVisible();
    fireEvent.change(screen.getByLabelText("用户名"), { target: { value: "demo" } });
    fireEvent.change(screen.getByLabelText("密码"), { target: { value: "password-password" } });
    fireEvent.click(screen.getByRole("button", { name: "登录" }));

    await screen.findByText("还没有会话");
    expect(sessionStorage.getItem("techresearch_token")).toBe("logged-in");
    expect(fetcher).toHaveBeenCalledWith("/api/v1/auth/login", expect.objectContaining({ method: "POST" }));
  });

  it("渲染完成事件中的 Markdown 和引用，并支持对话导出", async () => {
    const createObjectURL = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:test");
    const revokeObjectURL = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    const answer = [
      "### PostgreSQL 索引检查",
      "",
      "**过滤条件**影响索引选择 [D1]",
      "",
      "- 查看查询计划",
      "",
      "```sql",
      "EXPLAIN SELECT 1;",
      "```",
    ].join("\n");
    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return new Response(JSON.stringify([{ id: "c3", title: "引用演示", created_at: "2026-11-22T00:00:00Z" }]), { status: 200 });
      if (url.endsWith("/api/v2/conversations/c3/snapshot")) return new Response(JSON.stringify({ conversation: { id: "c3", title: "引用演示" }, messages: [], runs: [{ id: "r3", status: "running", last_seq: 0 }] }), { status: 200 });
      if (url.includes("/api/v2/runs/r3/events")) {
        const finalized = {
          run_id: "r3",
          seq: 1,
          type: "message.finalized",
          payload: {
            message_id: "assistant:r3",
            revision: 2,
            text: answer,
            citations: [{ id: "D1", title: "PostgreSQL 文档", quote: "过滤条件会影响索引选择", page: 3 }],
          },
        };
        return new Response(
          `id: 1\nevent: message.finalized\ndata: ${JSON.stringify(finalized)}\n\n` +
            'id: 2\nevent: run.completed\ndata: {"run_id":"r3","seq":2,"type":"run.completed","payload":{}}\n\n',
          { status: 200 },
        );
      }
      if (url.endsWith("/api/v2/sources")) return Response.json([]);
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);

    renderApp();
    const heading = await screen.findByRole("heading", { name: "PostgreSQL 索引检查" });
    const reply = heading.closest("article")!;
    expect(within(reply).getByText("过滤条件").tagName).toBe("STRONG");
    expect(reply).toHaveTextContent("[D1]");
    expect(within(reply).getByRole("listitem")).toHaveTextContent("查看查询计划");
    expect(reply.querySelector("pre code")).toHaveTextContent("EXPLAIN SELECT 1;");
    fireEvent.click(screen.getByRole("button", { name: "查看引用" }));
    expect(await screen.findByText("过滤条件会影响索引选择")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "导出对话" }));
    expect(createObjectURL).toHaveBeenCalled();
    expect(click).toHaveBeenCalled();
    revokeObjectURL.mockRestore();
    createObjectURL.mockRestore();
    click.mockRestore();
  });

  it("历史回答渲染 Markdown 并屏蔽原始 HTML 和远程图片", async () => {
    const conversation = { id: "history-md", title: "历史会话" };
    const answer = [
      "## 队列检查结果",
      "",
      "**订阅正常**",
      "",
      '<img src="/raw-image.png" alt="原始 HTML 图片" />',
      "",
      "![远程 Markdown 图片](https://example.com/image.png)",
      "",
      "[不安全链接](javascript:void(0))",
    ].join("\n");
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return Response.json([conversation]);
      if (url.endsWith("/api/v2/sources")) return Response.json([]);
      if (url.endsWith("/api/v2/conversations/history-md/snapshot")) return Response.json({
        conversation,
        messages: [
          { id: "question", run_id: "history-run", role: "user", content: "**检查队列**" },
          { id: "answer", run_id: "history-run", role: "assistant", content: answer },
        ],
        runs: [{ id: "history-run", status: "completed", last_seq: 0 }],
      });
      throw new Error(`unexpected ${url}`);
    }));

    renderApp();
    const heading = await screen.findByRole("heading", { name: "队列检查结果" });
    const reply = heading.closest("article")!;
    expect(within(reply).getByText("订阅正常").tagName).toBe("STRONG");
    expect(reply.querySelector("img")).not.toBeInTheDocument();
    expect(reply.querySelector('a[href^="javascript:"]')).not.toBeInTheDocument();
    expect(screen.getByText("**检查队列**")).toBeVisible();
  });

  it("运行引用在抽屉与导出对话中展示同一份采样信息", async () => {
    const conversation = { id: "c-runtime", title: "运行引用" };
    const citation = {
      kind: "runtime", id: "O1", observation_id: "obs-1", environment_id: "demo-env",
      observed_at: "2026-12-12T12:00:00Z", tool_name: "get_queue_status",
    };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/conversations")) return Response.json([conversation]);
      if (url.endsWith("/sources")) return Response.json([]);
      if (url.endsWith("/snapshot")) return Response.json({
        conversation, runs: [{ id: "run", status: "completed" }],
        messages: [{ id: "a", run_id: "run", role: "assistant", content: "见采样[O1]与文档[D1]。",
          citations: [citation, { id: "D1", quote: "文档原文" }] }],
      });
      throw new Error("unexpected " + url);
    }));
    const create = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:local-md");
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    try {
      renderApp();
      await screen.findByText("见采样[O1]与文档[D1]。", {}, { timeout: 5000 });
      fireEvent.click(screen.getByRole("button", { name: "导出对话" }));
      const blob = create.mock.calls[0][0] as Blob;
      const reader = new FileReader();
      const markdown = await new Promise<string>((resolve, reject) => {
        reader.onload = () => resolve(String(reader.result));
        reader.onerror = () => reject(reader.error);
        reader.readAsText(blob);
      });
      fireEvent.click(screen.getByRole("button", { name: "查看引用" }));
      const drawer = await screen.findByRole("dialog");
      expect(markdown).not.toContain("undefined");
      for (const value of ["get_queue_status", "demo-env", citation.observed_at, "obs-1", "文档原文"]) {
        expect(drawer).toHaveTextContent(value);
        expect(markdown).toContain(value);
      }
    } finally {
      click.mockRestore();
      create.mockRestore();
    }
  });

  it("原句按 Unicode 字符定位，导出对话保留原文与最后一次回答的限制", async () => {
    const conversation = { id: "c-spans", title: "原文复核" };
    const support = { quote: "先查队列", start: 43, end: 47 };
    const citation = {
      id: "D1", title: "手册", page: 2, start: 40, end: 52, quote: "📕第一先查队列再核对日志",
      supporting_quotes: [support, support, { quote: "错位", start: 43, end: 46 },
        { quote: "再核对日志", start: 47, end: 52 }, null],
    };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/conversations")) return Response.json([conversation]);
      if (url.endsWith("/sources")) return Response.json([]);
      if (url.endsWith("/snapshot")) return Response.json({
        conversation, runs: [{ id: "run", status: "partial", gaps: [" 范围待核实 ", "范围待核实", ""] }],
        messages: [{ id: "q", run_id: "run", role: "user", content: "怎么排查" },
          { id: "a0", run_id: "run", role: "assistant", content: "旧稿" },
          { id: "a", run_id: "run", role: "assistant", content: "见手册[D1]。", citations: [citation] }],
      });
      throw new Error("unexpected " + url);
    }));
    const create = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:local-md");
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    try {
      renderApp();
      await screen.findByText("见手册[D1]。", {}, { timeout: 5000 });
      fireEvent.click(screen.getByRole("button", { name: "导出对话" }));
      const reader = new FileReader();
      const markdown = await new Promise<string>((resolve, reject) => {
        reader.onload = () => resolve(String(reader.result));
        reader.onerror = () => reject(reader.error);
        reader.readAsText(create.mock.calls[0][0] as Blob);
      });
      expect(markdown.match(/范围待核实/g)).toHaveLength(1);
      expect(markdown.indexOf("回答限制")).toBeGreaterThan(markdown.indexOf("见手册"));
      expect(markdown).toContain("引用原句");
      expect(markdown).toContain("43:47");
      expect(markdown).toContain(citation.quote);
      expect(markdown).not.toContain("错位");
      fireEvent.click(screen.getByRole("button", { name: "查看引用" }));
      const drawer = await screen.findByRole("dialog");
      expect(within(drawer).getByText("先查队列")).toBeVisible();
      expect(within(drawer).getByText("再核对日志")).toBeVisible();
      expect(drawer).toHaveTextContent("43:47");
      expect(drawer).not.toHaveTextContent("错位");
      const summary = within(drawer).getByText("完整片段");
      expect(summary.closest("details")).not.toHaveAttribute("open");
      fireEvent.click(summary);
      expect(summary.closest("details")).toHaveTextContent(citation.quote);
    } finally {
      click.mockRestore();
      create.mockRestore();
    }
  });

  it("上传本地文档，等待解析完成后刷新文档库", async () => {
    const filename = "队列运行手册.md";
    const content = "# 队列运行手册\n\n先检查任务路由配置。";
    const uri = `local:${encodeURIComponent(filename)}`;
    let ready = false;
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return Response.json([]);
      if (url.endsWith("/api/v2/sources") && init?.method === "POST") {
        expect(JSON.parse(String(init.body))).toEqual({
          uri, title: filename, text: content, media_type: "text/markdown",
        });
        return Response.json({ job_id: "upload-job", source_id: "upload-source", version_id: "upload-version", status: "queued" }, { status: 202 });
      }
      if (url.endsWith("/api/v2/ingestions/upload-job")) {
        ready = true;
        return Response.json({ job_id: "upload-job", status: "ready" });
      }
      if (url.endsWith("/api/v2/sources")) {
        return Response.json(ready ? [{ id: "upload-source", uri, title: filename, current_version_id: "upload-version", retrieval_status: "keyword_only" }] : []);
      }
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);
    renderApp();

    const input = screen.getByLabelText("选择要上传的文档");
    const openPicker = vi.spyOn(input, "click");
    fireEvent.click(screen.getByRole("button", { name: "上传文档" }));
    expect(openPicker).toHaveBeenCalledOnce();
    openPicker.mockRestore();

    const document = new File([content], filename, { type: "text/markdown" });
    Object.defineProperty(document, "arrayBuffer", { value: async () => new TextEncoder().encode(content).buffer });
    fireEvent.change(input, { target: { files: [document] } });

    expect(await screen.findByText(`已导入 ${filename}，仅可关键词检索`)).toHaveAttribute("role", "status");
    expect(screen.getByRole("button", { name: filename })).toBeVisible();
  });

  it("通过 multipart 接口上传 PDF 文档并在解析完成后刷新文档库", async () => {
    const filename = "worker故障手册.pdf";
    const uri = `local:${encodeURIComponent(filename)}`;
    let ready = false;
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return Response.json([]);
      if (url.endsWith("/api/v2/sources/upload") && init?.method === "POST") {
        expect(init.body).toBeInstanceOf(FormData);
        const headers = new Headers(init.headers);
        expect(headers.get("Content-Type")).toBeNull();
        expect(headers.get("Authorization")).toBe("Bearer test-token");
        const uploaded = (init.body as FormData).get("file") as File;
        expect(uploaded.name).toBe(filename);
        return Response.json({ job_id: "pdf-job", source_id: "pdf-source", version_id: "pdf-version", status: "queued" }, { status: 202 });
      }
      if (url.endsWith("/api/v2/ingestions/pdf-job")) {
        ready = true;
        return Response.json({ job_id: "pdf-job", status: "ready" });
      }
      if (url.endsWith("/api/v2/sources")) {
        return Response.json(ready ? [{ id: "pdf-source", uri, title: filename, current_version_id: "pdf-version" }] : []);
      }
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);
    renderApp();

    const input = screen.getByLabelText("选择要上传的文档") as HTMLInputElement;
    expect(input.accept).toContain(".pdf");
    const pdfFile = new File(["%PDF-1.7\n"], filename, { type: "application/pdf" });
    fireEvent.change(input, { target: { files: [pdfFile] } });

    expect(await screen.findByText(`已导入 ${filename}`, { exact: true })).toHaveAttribute("role", "status");
    expect(screen.getByRole("button", { name: filename })).toBeVisible();
  });

  it("加载资料列表并打开当前版本的解析预览", async () => {
    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return new Response(JSON.stringify([]), { status: 200 });
      if (url.endsWith("/api/v2/sources")) return Response.json([
        { id: "s1", title: "Queue Manual", uri: "self://queue", current_version_id: "v1" },
        { id: "legacy", title: "Celery Workers（演示摘录）", uri: "sample://celery/workers", current_version_id: "legacy-version" },
      ]);
      if (url.endsWith("/api/v2/sources/s1/versions")) return new Response(JSON.stringify([{ id: "v1", status: "ready", is_current: true, artifacts: [{ id: "a1", kind: "parsed", media_type: "application/json" }] }]), { status: 200 });
      if (url.endsWith("/api/v2/sources/s1/artifacts/a1")) return new Response(JSON.stringify({ artifact: { id: "a1", kind: "parsed" }, document: { body: "worker timeout depends on socket_timeout." } }), { status: 200 });
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);

    renderApp();
    const sourceButton = await screen.findByRole("button", { name: "Queue Manual" });
    expect(screen.queryByText("Celery Workers（演示摘录）")).not.toBeInTheDocument();
    fireEvent.click(sourceButton);

    expect(await screen.findByText("worker timeout depends on socket_timeout.")).toBeVisible();
    expect(screen.getByText("v1 · ready")).toBeVisible();
  });

  it("区分资料检索状态，刷新仅查询列表，不调用模型", async () => {
    let refreshed = false;
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/conversations")) return Response.json([]);
      if (url.endsWith("/sources")) {
        const values = refreshed ? ["chat_ready"] : ["pending", "failed", "model_unconfigured", "keyword_only", "profile_mismatch"];
        return Response.json(values.map((retrieval_status, id) => ({
          id: String(id), title: "手册" + id, uri: "self://" + id, retrieval_status,
        })));
      }
      throw new Error(`unexpected ${init?.method} ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);
    renderApp();
    const library = within(screen.getByRole("region", { name: "文档库" }));
    await library.findByText("手册0");
    for (const text of ["解析中", "解析失败", "模型未配置", "仅可关键词检索", "需重建向量索引"]) {
      expect(library.getByText(text, { exact: false })).toBeVisible();
    }
    refreshed = true;
    fireEvent.click(library.getByRole("button", { name: "刷新文档状态" }));
    expect(await library.findByText("可用于聊天检索")).toBeVisible();
    expect(fetcher.mock.calls.every(([, init]) => !init?.method || init.method === "GET")).toBe(true);
  });

  it.each(["profile_mismatch", "keyword_only"])("当前版本 %s 仅在用户点击后触发建索引并刷新", async (initial) => {
    let status = initial;
    const indexCalls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/conversations")) return Response.json([]);
      if (url.endsWith("/sources")) return Response.json([{
        id: "s1", title: "手册", current_version_id: "v1", retrieval_status: status,
      }]);
      if (url.endsWith("/sources/s1/versions")) return Response.json([{
        id: "v1", status: "ready", is_current: true, retrieval_status: status,
      }]);
      if (url.includes("/sources/s1/index") && init?.method === "POST") {
        indexCalls.push(url);
        status = "chat_ready";
        return Response.json({ version_id: "v1", status: "ready" });
      }
      throw new Error("unexpected " + url);
    }));
    renderApp();
    fireEvent.click(await screen.findByRole("button", { name: "手册" }));
    const drawer = within(await screen.findByRole("dialog"));
    expect(drawer.getByText(/调用.*模型.*费用/)).toBeVisible();
    expect(indexCalls).toEqual([]);
    fireEvent.click(drawer.getByRole("button", { name: /建.*向量索引/ }));
    expect(await drawer.findByText("可用于聊天检索")).toBeVisible();
    expect(screen.getAllByText("可用于聊天检索")).toHaveLength(2);
    expect(drawer.queryByRole("button", { name: /建.*向量索引/ })).toBeNull();
    expect(indexCalls).toEqual(["/api/v2/sources/s1/index?expected_version_id=v1"]);
  });

  it("索引请求遇到版本变更时只刷新状态，不自动对另一份资料调用模型", async () => {
    let version = "v1";
    const indexCalls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/conversations")) return Response.json([]);
      if (url.endsWith("/sources")) return Response.json([{
        id: "s1", title: "手册", current_version_id: version,
        retrieval_status: version === "v1" ? "keyword_only" : "chat_ready",
      }]);
      if (url.endsWith("/sources/s1/versions")) return Response.json([{
        id: "v1", status: "ready", is_current: true, retrieval_status: "keyword_only",
      }]);
      if (url.includes("/sources/s1/index") && init?.method === "POST") {
        indexCalls.push(url);
        version = "v2";
        return Response.json({ detail: "当前版本已变更" }, { status: 409 });
      }
      throw new Error("unexpected " + url);
    }));
    renderApp();
    fireEvent.click(await screen.findByRole("button", { name: "手册" }));
    const drawer = within(await screen.findByRole("dialog"));
    fireEvent.click(drawer.getByRole("button", { name: /建.*向量索引/ }));
    expect(await screen.findByText("可用于聊天检索")).toBeVisible();
    expect(await screen.findByText(/版本.*变更/)).toBeVisible();
    expect(indexCalls).toEqual(["/api/v2/sources/s1/index?expected_version_id=v1"]);
  });

  it("对 PDF 资料按认证请求原始文件并显示预览", async () => {
    const createObjectURL = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:pdf");
    const revokeObjectURL = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return new Response(JSON.stringify([]));
      if (url.endsWith("/api/v2/sources")) return new Response(JSON.stringify([{ id: "s2", title: "PDF Manual", uri: "self://pdf" }]));
      if (url.endsWith("/api/v2/sources/s2/versions")) return new Response(JSON.stringify([{ id: "v2", status: "ready", is_current: true, artifacts: [{ id: "raw-2", kind: "original", media_type: "application/pdf" }] }]));
      if (url.endsWith("/api/v2/sources/s2/versions/v2/original")) {
        expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer test-token");
        return new Response(new Blob(["%PDF-1.7"], { type: "application/pdf" }), { status: 200 });
      }
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);

    renderApp();
    fireEvent.click(await screen.findByRole("button", { name: "PDF Manual" }));
    expect(await screen.findByText("v2 · ready")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "打开原始文件" }));

    expect(await screen.findByTitle("原始文件预览")).toBeVisible();
    expect(fetcher).toHaveBeenCalledWith(
      "/api/v2/sources/s2/versions/v2/original",
      expect.objectContaining({ method: "GET" }),
    );
    revokeObjectURL.mockRestore();
    createObjectURL.mockRestore();
  });

  it("使用关键词检索并展示带引用范围的命中片段", async () => {
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return new Response(JSON.stringify([]), { status: 200 });
      if (url.endsWith("/api/v2/sources")) return new Response(JSON.stringify([]), { status: 200 });
      if (url.endsWith("/api/v2/search")) {
        expect(init?.method).toBe("POST");
        expect(JSON.parse(String(init?.body))).toMatchObject({ query: "socket_timeout", scheme: "keyword" });
        return Response.json([
          { chunk_id: "c1", title: "Queue Manual", text: "socket_timeout controls worker connection timeout.", start: 10, end: 59, page: null, citation: { quote: "socket_timeout controls worker connection timeout.", start: 10, end: 59 } },
          { chunk_id: "legacy", title: "Celery Workers（演示摘录）", uri: "sample://celery/workers", text: "A legacy excerpt.", start: 0, end: 17, page: null },
        ]);
      }
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);

    renderApp();
    fireEvent.change(await screen.findByLabelText("检索资料"), { target: { value: "socket_timeout" } });
    fireEvent.click(screen.getByRole("button", { name: "检索" }));

    expect(await screen.findByText("socket_timeout controls worker connection timeout.")).toBeVisible();
    expect(screen.getByText("10:59")).toBeVisible();
    expect(screen.queryByText("Celery Workers（演示摘录）")).not.toBeInTheDocument();
  });

  it("从已完成运行生成服务器报告并下载 HTML", async () => {
    const createObjectURL = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:report");
    const revokeObjectURL = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return new Response(JSON.stringify([{ id: "c4", title: "报告演示", created_at: "2026-11-22T00:00:00Z" }]));
      if (url.endsWith("/api/v2/sources")) return new Response(JSON.stringify([]));
      if (url.endsWith("/api/v2/conversations/c4/snapshot")) {
        return new Response(JSON.stringify({
          conversation: { id: "c4", title: "报告演示" },
          messages: [{ id: "m4", run_id: "r4", role: "assistant", content: "已完成回答", status: "completed" }],
          runs: [{ id: "r4", status: "completed", last_seq: 4 }],
        }));
      }
      if (url.endsWith("/api/v2/runs/r4/reports")) {
        expect(init?.method).toBe("POST");
        expect(JSON.parse(String(init?.body))).toMatchObject({ operation_key: "workbench:r4:attempt:1:report" });
        return new Response(JSON.stringify({ version: 1, markdown: "# 报告", html: "<html>报告</html>" }));
      }
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);

    renderApp();
    await screen.findByText("已完成回答");
    fireEvent.click(screen.getByRole("button", { name: "下载 HTML 报告" }));

    await waitFor(() => expect(fetcher).toHaveBeenCalledWith(
      "/api/v2/runs/r4/reports",
      expect.objectContaining({ method: "POST" }),
    ));
    expect(createObjectURL).toHaveBeenCalled();
    expect(click).toHaveBeenCalled();
    revokeObjectURL.mockRestore();
    createObjectURL.mockRestore();
    click.mockRestore();
  });

  it("从失败运行生成包含失败原因的服务器报告", async () => {
    const createObjectURL = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:failed-report");
    const revokeObjectURL = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return new Response(JSON.stringify([{ id: "c7", title: "失败报告", created_at: "2026-11-22T00:00:00Z" }]));
      if (url.endsWith("/api/v2/sources")) return new Response(JSON.stringify([]));
      if (url.endsWith("/api/v2/conversations/c7/snapshot")) {
        return new Response(JSON.stringify({
          conversation: { id: "c7", title: "失败报告" },
          messages: [{ id: "m7", run_id: "r7", role: "user", content: "检查配置", status: "accepted" }],
          runs: [{ id: "r7", status: "failed", last_seq: 3, error: { type: "ProviderError", message: "缺少 DASHSCOPE_API_KEY" } }],
        }));
      }
      if (url.endsWith("/api/v2/runs/r7/reports")) {
        expect(init?.method).toBe("POST");
        return new Response(JSON.stringify({ version: 1, markdown: "# 失败报告", html: "<html>ProviderError</html>" }));
      }
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);

    renderApp();
    await screen.findByText("检查配置");
    fireEvent.click(screen.getByRole("button", { name: "下载 HTML 报告" }));

    await waitFor(() => expect(fetcher).toHaveBeenCalledWith(
      "/api/v2/runs/r7/reports",
      expect.objectContaining({ method: "POST" }),
    ));
    expect(createObjectURL).toHaveBeenCalled();
    expect(click).toHaveBeenCalled();
    revokeObjectURL.mockRestore();
    createObjectURL.mockRestore();
    click.mockRestore();
  });

  it("运行失败时展示可解释错误，并把运行标记为失败", async () => {
    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return new Response(JSON.stringify([{ id: "c5", title: "失败演示", created_at: "2026-11-22T00:00:00Z" }]));
      if (url.endsWith("/api/v2/sources")) return new Response(JSON.stringify([]));
      if (url.endsWith("/api/v2/conversations/c5/snapshot")) {
        return new Response(JSON.stringify({
          conversation: { id: "c5", title: "失败演示" },
          messages: [],
          runs: [{ id: "r5", status: "running", last_seq: 2 }],
        }));
      }
      if (url.includes("/api/v2/runs/r5/events")) {
        return new Response('id: 3\nevent: run.failed\ndata: {"run_id":"r5","seq":3,"type":"run.failed","payload":{"error":"TypeError","message":"缺少 DASHSCOPE_API_KEY"}}\n\n', { status: 200 });
      }
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);

    renderApp();

    expect(await screen.findByText("模型服务暂不可用，请稍后重试。")).toBeVisible();
    expect(screen.queryByText(/DASHSCOPE_API_KEY/)).not.toBeInTheDocument();
  });

  it("刷新后从会话快照恢复失败原因", async () => {
    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return new Response(JSON.stringify([{ id: "c6", title: "失败恢复", created_at: "2026-11-22T00:00:00Z" }]));
      if (url.endsWith("/api/v2/sources")) return new Response(JSON.stringify([]));
      if (url.endsWith("/api/v2/conversations/c6/snapshot")) {
        return new Response(JSON.stringify({
          conversation: { id: "c6", title: "失败恢复" },
          messages: [{ id: "m6", run_id: "r6", role: "user", content: "检查配置", status: "accepted" }],
          runs: [{ id: "r6", status: "failed", last_seq: 3, error: { type: "ProviderError", message: "缺少 DASHSCOPE_API_KEY" } }],
        }));
      }
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);

    renderApp();

    expect(await screen.findByText("模型服务暂不可用，请稍后重试。")).toBeVisible();
    expect(screen.queryByText(/DASHSCOPE_API_KEY/)).not.toBeInTheDocument();
  });

  it("SSE 游标冲突时重新读取快照并从持久化游标继续", async () => {
    let snapshotCalls = 0;
    let eventCalls = 0;
    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return new Response(JSON.stringify([{ id: "c8", title: "游标恢复", created_at: "2026-11-22T00:00:00Z" }]));
      if (url.endsWith("/api/v2/sources")) return new Response(JSON.stringify([]));
      if (url.endsWith("/api/v2/conversations/c8/snapshot")) {
        snapshotCalls += 1;
        return new Response(JSON.stringify({
          conversation: { id: "c8", title: "游标恢复" },
          messages: [],
          runs: [{ id: "r8", status: "running", last_seq: snapshotCalls === 1 ? 9 : 3 }],
        }));
      }
      if (url.includes("/api/v2/runs/r8/events")) {
        eventCalls += 1;
        if (eventCalls === 1) return new Response("", { status: 409 });
        return new Response(
          'id: 4\nevent: message.finalized\ndata: {"run_id":"r8","seq":4,"type":"message.finalized","payload":{"message_id":"assistant:r8","revision":2,"text":"从快照游标恢复的答案"}}\n\n' +
          'id: 5\nevent: run.completed\ndata: {"run_id":"r8","seq":5,"type":"run.completed","payload":{}}\n\n',
          { status: 200, headers: { "Content-Type": "text/event-stream" } },
        );
      }
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);

    renderApp();

    expect(await screen.findByText("从快照游标恢复的答案")).toBeVisible();
    expect(snapshotCalls).toBe(2);
    expect(eventCalls).toBe(2);
  });

  it.each(["completed", "partial"])("消息结束后断线仍补读运行终态 %s，允许导出报告", async (status) => {
    const eventRequests: string[] = [];
    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return Response.json([{ id: "c-drain", title: "终态续传" }]);
      if (url.endsWith("/api/v2/sources")) return Response.json([]);
      if (url.endsWith("/api/v2/conversations/c-drain/snapshot")) {
        return Response.json({
          conversation: { id: "c-drain", title: "终态续传" }, messages: [],
          runs: [{ id: "r-drain", status: "running", last_seq: 2 }],
        });
      }
      if (url.includes("/api/v2/runs/r-drain/events")) {
        eventRequests.push(url);
        const frame = (seq: number, type: string, payload: Record<string, unknown>) =>
          `id: ${seq}\nevent: ${type}\ndata: ${JSON.stringify({ run_id: "r-drain", seq, type, payload })}\n\n`;
        if (eventRequests.length === 1) {
          return new Response(frame(3, status === "completed" ? "message.finalized" : "message.partial", { message_id: "assistant:r-drain", revision: 2, text: "持久化的正文" }));
        }
        return new Response(
          frame(3, status === "completed" ? "message.finalized" : "message.partial", { message_id: "assistant:r-drain", revision: 2, text: "持久化的正文" }) +
          frame(4, "tool.completed", { tool: "终态前的证据" }) +
          frame(5, `run.${status}`, {}),
        );
      }
      if (url.endsWith("/api/v2/runs/r-drain/reports")) return Response.json({ markdown: "# 保存的报告", html: "<p>保存的报告</p>" });
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);
    const objectUrl = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:drain-report");
    const revokeUrl = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
    const anchorClick = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    // Exercise the documented 1.2s upper first retry, rather than relying on a
    // random delay fitting Testing Library's default 1s query timeout.
    const retryRandom = vi.spyOn(Math, "random").mockReturnValue(1);
    try {
      renderApp();
      await screen.findByText("持久化的正文");
      expect(await screen.findByText(/工具调用（1）/, {}, { timeout: 3000 })).toBeVisible();
      expect(screen.getAllByText("持久化的正文")).toHaveLength(1);
      expect(screen.getByRole("button", { name: "取消运行" })).toBeDisabled();
      expect(eventRequests).toHaveLength(2);
      expect(eventRequests[1]).toContain("after_seq=3");
      fireEvent.click(screen.getByRole("button", { name: "下载 HTML 报告" }));
      await waitFor(() => expect(fetcher).toHaveBeenCalledWith("/api/v2/runs/r-drain/reports", expect.objectContaining({ method: "POST" })));
    } finally {
      retryRandom.mockRestore();
      objectUrl.mockRestore();
      revokeUrl.mockRestore();
      anchorClick.mockRestore();
    }
  });

  it("发送首条消息自动同步会话标题并支持手动重命名", async () => {
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations") && (!init?.method || init.method === "GET")) {
        return Response.json([{ id: "c-rename", title: "新的技术研究", created_at: "2026-12-04T00:00:00Z" }]);
      }
      if (url.endsWith("/api/v2/sources")) return Response.json([]);
      if (url.endsWith("/api/v2/conversations/c-rename/snapshot")) {
        return Response.json({
          conversation: { id: "c-rename", title: "新的技术研究" },
          messages: [],
          runs: [],
        });
      }
      if (url.endsWith("/api/v2/conversations/c-rename/messages") && init?.method === "POST") {
        const body = JSON.parse(String(init.body));
        return Response.json({
          run_id: "r-rename",
          conversation_title: "Celery worker 阻塞排查",
          message: { id: "m-rename", run_id: "r-rename", role: "user", content: body.content },
        }, { status: 202 });
      }
      if (url.includes("/api/v2/runs/r-rename/events")) {
        return new Response(
          'id: 1\nevent: message.finalized\ndata: {"run_id":"r-rename","seq":1,"type":"message.finalized","payload":{"message_id":"a-rename","revision":2,"text":"已排查。"}}\n\n' +
          'id: 2\nevent: run.completed\ndata: {"run_id":"r-rename","seq":2,"type":"run.completed","payload":{}}\n\n',
          { headers: { "Content-Type": "text/event-stream" } },
        );
      }
      if (url.endsWith("/api/v2/conversations/c-rename") && init?.method === "PATCH") {
        const body = JSON.parse(String(init.body));
        expect(body).toEqual({ title: "自定义排查标题" });
        return Response.json({ id: "c-rename", title: "自定义排查标题", created_at: "2026-12-04T00:00:00Z" });
      }
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);
    renderApp();

    await screen.findByRole("heading", { name: "新的技术研究" });
    fireEvent.change(screen.getByLabelText("输入问题"), { target: { value: "Celery worker 阻塞排查" } });
    fireEvent.click(screen.getByRole("button", { name: "发送" }));

    expect(await screen.findByRole("heading", { name: "Celery worker 阻塞排查" })).toBeVisible();
    await screen.findByText("已排查。");

    fireEvent.click(screen.getByRole("button", { name: "重命名 Celery worker 阻塞排查" }));
    const renameInput = screen.getByLabelText("编辑会话名称");
    fireEvent.change(renameInput, { target: { value: "自定义排查标题" } });
    fireEvent.click(screen.getByRole("button", { name: "保存会话名称" }));

    expect(await screen.findByRole("heading", { name: "自定义排查标题" })).toBeVisible();
    expect(screen.getByRole("button", { name: "自定义排查标题" })).toBeVisible();
  }, 15000);

  it("确认后删除知识库文档并关闭当前预览", async () => {
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) return Response.json([]);
      if (url.endsWith("/api/v2/sources") && (!init?.method || init.method === "GET")) {
        return Response.json([{ id: "s-del", title: "待删手册.pdf", uri: "local:wait.pdf", current_version_id: "v-del" }]);
      }
      if (url.endsWith("/api/v2/sources/s-del/versions")) {
        return Response.json([{ id: "v-del", status: "ready", is_current: true, artifacts: [{ id: "a-del", kind: "parsed", media_type: "application/json" }] }]);
      }
      if (url.endsWith("/api/v2/sources/s-del/artifacts/a-del")) {
        return Response.json({ artifact: { id: "a-del", kind: "parsed" }, document: { body: "临时文档内容" } });
      }
      if (url.endsWith("/api/v2/sources/s-del") && init?.method === "DELETE") {
        return Response.json({ id: "s-del", deleted: true });
      }
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);
    renderApp();

    fireEvent.click(await screen.findByRole("button", { name: "待删手册.pdf" }));
    expect(await screen.findByText("临时文档内容")).toBeVisible();

    fireEvent.click(screen.getByRole("button", { name: "删除 待删手册.pdf" }));
    fireEvent.click(await screen.findByRole("button", { name: "确认删除文档 待删手册.pdf" }));

    expect(await screen.findByText("已删除 待删手册.pdf")).toHaveAttribute("role", "status");
    expect(screen.queryByRole("button", { name: "待删手册.pdf" })).not.toBeInTheDocument();
    expect(screen.queryByText("临时文档内容")).not.toBeInTheDocument();
  }, 15000);

  it("确认后删除会话并自动切换到剩余会话", async () => {
    let deleted = false;
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v2/conversations")) {
        return Response.json(deleted
          ? [{ id: "c-2", title: "保留会话", created_at: "2026-12-04T00:01:00Z" }]
          : [
              { id: "c-1", title: "待删会话", created_at: "2026-12-04T00:00:00Z" },
              { id: "c-2", title: "保留会话", created_at: "2026-12-04T00:01:00Z" },
            ]);
      }
      if (url.endsWith("/api/v2/sources")) return Response.json([]);
      if (url.endsWith("/api/v2/conversations/c-1/snapshot")) {
        return Response.json({ conversation: { id: "c-1", title: "待删会话" }, messages: [], runs: [] });
      }
      if (url.endsWith("/api/v2/conversations/c-2/snapshot")) {
        return Response.json({
          conversation: { id: "c-2", title: "保留会话" },
          messages: [{ id: "m-2", run_id: "r-2", role: "assistant", content: "第二条会话内容" }],
          runs: [{ id: "r-2", status: "completed", last_seq: 1 }],
        });
      }
      if (url.endsWith("/api/v2/conversations/c-1") && init?.method === "DELETE") {
        deleted = true;
        return Response.json({ id: "c-1", deleted: true });
      }
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal("fetch", fetcher);
    renderApp();

    expect(await screen.findByRole("heading", { name: "待删会话" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "删除会话 待删会话" }));
    fireEvent.click(await screen.findByRole("button", { name: "确认删除会话 待删会话" }));

    expect(await screen.findByRole("heading", { name: "保留会话" })).toBeVisible();
    expect(await screen.findByText("第二条会话内容")).toBeVisible();
    expect(screen.queryByRole("button", { name: "待删会话" })).not.toBeInTheDocument();
  }, 15000);
});
