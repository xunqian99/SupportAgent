import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { App as AntApp } from "antd";
import SupportWorkbench from "../src/support-workbench";

const saved = { environment_id: "dev", service_id: "jobs", component_version: "5.5",
  time_range: { since: "2026-12-13T02:30:00Z", until: "2026-12-13T02:40:00Z" } };
const environments = [
  { id: "dev", title: "开发环境", service_ids: ["jobs", "queue"] },
  { id: "stage", title: "预发环境", service_ids: ["api"] },
];
const chats = [{ id: "c1", title: "会话甲" }, { id: "c2", title: "会话乙" }];

function fixture({ error, getEnvironments = async () => Response.json(environments) }: {
  error?: number; getEnvironments?: () => Promise<Response>;
} = {}) {
  let revision = 4;
  const submissions: Record<string, unknown>[] = [];
  const readEnvironments = vi.fn(getEnvironments);
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/conversations")) return Response.json(chats);
    if (url.endsWith("/sources")) return Response.json([]);
    if (url.endsWith("/environments")) return readEnvironments();
    if (url.endsWith("/snapshot")) {
      const first = url.includes("/c1/");
      return Response.json({
        conversation: { ...(first ? chats[0] : chats[1]), context_revision: revision, confirmed_context: first ? saved : {} },
        messages: [], runs: [],
      });
    }
    if (url.endsWith("/messages")) {
      const body = JSON.parse(String(init?.body));
      submissions.push(body);
      if (error && submissions.length === 1) {
        if (error === 409) revision++;
        return Response.json({ detail: "提交失败" }, { status: error });
      }
      return Response.json({ run_id: "run", message: { id: "msg" }, context_revision: revision + 1,
        context_snapshot: body.context_patch?.environment_id ? { environment_id: body.context_patch.environment_id } : {} });
    }
    if (url.includes("/runs/run/events")) return new Response(
      'id: 1\nevent: run.completed\ndata: {"run_id":"run","seq":1,"type":"run.completed","payload":{}}\n\n'
    );
    throw new Error(url);
  });
  vi.stubGlobal("fetch", fetcher);
  render(<AntApp><SupportWorkbench /></AntApp>);
  return { submissions, readEnvironments };
}

beforeEach(() => { sessionStorage.setItem("techresearch_token", "scope-test"); });
afterEach(() => { cleanup(); sessionStorage.clear(); vi.unstubAllGlobals(); });

const field = (name: string) => screen.getByLabelText(name);
const change = (name: string, value: string) => fireEvent.change(field(name), { target: { value } });
async function open() {
  fireEvent.click(await screen.findByLabelText("现场诊断", {}, { timeout: 3000 }));
  await screen.findByText("开发环境", {}, { timeout: 5000 });
}
function send() {
  change("输入问题", "检查任务状态");
  fireEvent.click(field("发送"));
}

it("进入现场诊断才读取环境，切换时清除子项并校验一小时范围，随消息提交", async () => {
  const { submissions, readEnvironments } = fixture();
  await screen.findByText("会话乙");
  expect(readEnvironments).not.toHaveBeenCalled();
  await open();
  expect(field("服务")).toHaveValue("jobs");
  expect(field("组件版本")).toHaveValue("5.5");
  change("服务", "queue");
  expect(field("组件版本")).toHaveValue("");
  change("环境", "stage");
  for (const label of ["服务", "组件版本", "开始时间", "结束时间"]) expect(field(label)).toHaveValue("");
  change("服务", "api");
  change("组件版本", " 3.1 ");
  change("开始时间", "2026-12-12T09:00");
  change("结束时间", "2026-12-12T10:01");
  fireEvent.click(field("确认范围"));
  expect(await screen.findByText(/不超过一小时/)).toBeVisible();
  change("结束时间", "2026-12-12T10:00");
  fireEvent.click(field("确认范围"));
  expect(await screen.findByText(/待发送.*stage/)).toBeVisible();
  expect(submissions).toHaveLength(0);
  send();
  await waitFor(() => expect(submissions).toHaveLength(1));
  expect(submissions[0]).toMatchObject({ expected_context_revision: 4, context_patch: {
    environment_id: "stage", service_id: "api", component_version: "3.1",
    time_range: { since: new Date("2026-12-12T09:00").toISOString(), until: new Date("2026-12-12T10:00").toISOString() },
  } });
  await waitFor(() => expect(screen.queryByText(/待发送.*stage/)).toBeNull());
});

it("清除范围也须随消息提交，提交结果不明时禁止改动并按相同 UUID 重试", async () => {
  const { submissions } = fixture({ error: 503 });
  await open();
  fireEvent.click(field("清除范围"));
  expect(await screen.findByText(/待发送.*清除/)).toBeVisible();
  send();
  await screen.findByText(/提交结果尚未确认/);
  expect(field("现场诊断")).toBeDisabled();
  expect(submissions[0]).toMatchObject({ expected_context_revision: 4, context_patch: {
    environment_id: null, service_id: null, component_version: null, time_range: null,
  } });
  fireEvent.click(field("发送"));
  await waitFor(() => expect(submissions).toHaveLength(2));
  expect(submissions[1]).toEqual(submissions[0]);
});

it("上下文冲突刷新后必须重新确认，保留原问题并使用新版本号", async () => {
  const { submissions } = fixture({ error: 409 });
  await open();
  fireEvent.click(field("清除范围"));
  send();
  await screen.findByText(/重新确认诊断范围/);
  expect(field("输入问题")).toHaveValue("检查任务状态");
  expect(field("发送")).toBeDisabled();
  await open();
  fireEvent.click(field("清除范围"));
  fireEvent.click(field("发送"));
  await waitFor(() => expect(submissions).toHaveLength(2));
  expect(submissions[1].expected_context_revision).toBe(5);
  expect(submissions[1].client_message_id).not.toBe(submissions[0].client_message_id);
});

it("不将已确认的草稿套用到其他会话", async () => {
  const { submissions } = fixture();
  await open();
  fireEvent.click(field("清除范围"));
  fireEvent.click(screen.getByText("会话乙"));
  await screen.findByRole("heading", { name: "会话乙" });
  await waitFor(() => expect(field("现场诊断")).toBeEnabled());
  expect(screen.queryByText(/待发送.*清除/)).toBeNull();
  send();
  await waitFor(() => expect(submissions).toHaveLength(1));
  expect(submissions[0]).toEqual({ content: "检查任务状态", client_message_id: expect.any(String) });
});

it("无可访问环境时仍能清除历史范围，不能确认已撤销的范围", async () => {
  fixture({ getEnvironments: async () => Response.json([]) });
  fireEvent.click(await screen.findByLabelText("现场诊断"));
  await screen.findByText(/暂无可访问的环境/, {}, { timeout: 3000 });
  expect(field("确认范围")).toBeDisabled();
  expect(field("清除范围")).toBeEnabled();
});

it("切换会话时丢弃仍在加载的环境响应和旧范围", async () => {
  let complete!: (response: Response) => void;
  const delayed = new Promise<Response>((resolve) => { complete = resolve; });
  const { readEnvironments } = fixture({ getEnvironments: () => delayed });
  fireEvent.click(await screen.findByLabelText("现场诊断"));
  await screen.findByText(/正在读取可访问的环境/);
  fireEvent.click(screen.getByText("会话乙"));
  await screen.findByRole("heading", { name: "会话乙" });
  complete(Response.json(environments));
  await waitFor(() => expect(field("现场诊断")).toBeEnabled());
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByText("开发环境")).toBeNull();
  expect(field("现场诊断")).not.toHaveTextContent("已确认");
  expect(readEnvironments).toHaveBeenCalledTimes(1);
});

it("原服务被撤销后能直接改为不限服务，清空原版本", async () => {
  const { submissions } = fixture({ getEnvironments: async () =>
    Response.json([{ id: "dev", title: "开发环境", service_ids: [] }]) });
  await open();
  expect(field("确认范围")).toBeDisabled();
  expect(field("服务")).toHaveDisplayValue("原服务已不可用");
  change("服务", "");
  expect(field("组件版本")).toHaveValue("");
  expect(field("确认范围")).toBeEnabled();
  fireEvent.click(field("确认范围"));
  send();
  await waitFor(() => expect(submissions).toHaveLength(1));
  expect(submissions[0]).toMatchObject({ context_patch: {
    environment_id: "dev", service_id: null, component_version: null,
  } });
});

it.each(["恢复", "失败"])("运行指标在%s快照中只出现一次并对应最后一条消息", async (scenario) => {
  const resumed = scenario === "恢复";
  const attempt = resumed ? 2 : 1;
  const metrics = {
    attempt, elapsed_ms: 1800, model_calls: 4, reported_tokens: 1320, unknown_usage_calls: 1,
    cache_hits: 1, cache_misses: 1, cache_errors: 0, cache_disabled: 0,
    strategies: { direct: 1, rewrite: 2, split: 1 },
  };
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith("/conversations")) return Response.json(chats);
    if (url.endsWith("/sources")) return Response.json([]);
    if (url.endsWith("/snapshot")) return Response.json({
      conversation: chats[0],
      messages: [
        { id: "q", run_id: "r", role: "user", content: "问运行情况" },
        ...(resumed ? [
          { id: "a", run_id: "r", role: "assistant", status: "partial", content: "旧草稿" },
          { id: "b", run_id: "r", role: "assistant", status: "completed", content: "恢复后的回答" },
        ] : []),
      ],
      runs: [{ id: "r", status: resumed ? "completed" : "failed", attempt, metrics }],
    });
    throw new Error(url);
  }));
  render(<AntApp><SupportWorkbench /></AntApp>);
  const tail = await screen.findByText(resumed ? "恢复后的回答" : "问运行情况");
  expect(screen.queryAllByText(/运行指标/)).toHaveLength(1);
  expect(tail.closest("article")).toHaveTextContent(`第 ${attempt} 次执行`);
});
