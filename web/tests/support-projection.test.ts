import { describe, expect, it } from "vitest";
import {
  projectSupportEvent,
  type Message,
  type Run,
  type Snapshot,
} from "../src/support-projection";
import type { SupportRunEvent } from "../src/support-stream";

const user: Message = {
  id: "u-1", run_id: "run-1", role: "user", content: "检查已保存的结果", revision: 1,
};
const currentDraft: Message = {
  id: "a-current", run_id: "run-1", role: "assistant", content: "已存🙂",
  status: "streaming", revision: 3,
};

function snapshot(messages: Message[] = [currentDraft], run: Partial<Run> = {}): Snapshot {
  return {
    conversation: { id: "chat-1", title: "恢复后的回答" },
    messages: [structuredClone(user), ...structuredClone(messages)],
    runs: [{ id: "run-1", status: "running", attempt: 2, last_seq: 20, tool_calls: 5, ...run }],
  };
}

function event(
  seq: number,
  type: string,
  payload: Record<string, unknown> = {},
  attempt = 2,
  runId = "run-1",
): SupportRunEvent {
  return { run_id: runId, attempt, seq, type, payload, created_at: "2026-11-23T00:00:00Z" };
}

function assistant(state: Snapshot, id: string) {
  const message = state.messages.find((item) => item.id === id);
  expect(message?.role).toBe("assistant");
  return message!;
}

describe("B06-B durable message and run projection", () => {
  it("keeps the old partial answer and resumed answer independent through the actual event sequence", () => {
    const old: Message = {
      id: "a-old", run_id: "run-1", role: "assistant", content: "第一次已保存正文",
      status: "partial", revision: 7, citations: [{ id: "D-old", quote: "旧引用" }],
    };
    const before = snapshot([old], { status: "queued", attempt: 1, error: { type: "ProviderError", message: "旧错误" } });
    const untouched = structuredClone(before);
    let projected = projectSupportEvent(before, event(21, "run.started", { attempt: 2 }));
    projected = projectSupportEvent(projected.snapshot, event(22, "message.superseded", {
      message_id: "a-old", replacement_message_id: "a-new", revision: 7,
    }));
    projected = projectSupportEvent(projected.snapshot, event(23, "message.delta", {
      message_id: "a-new", revision: 2, text: "第二次🙂",
    }));
    projected = projectSupportEvent(projected.snapshot, event(24, "message.finalized", {
      message_id: "a-new", revision: 3, text: "第二次完整回答[D1]。",
      citations: [{ id: "D1", quote: "新引用" }],
    }));
    expect(projected.terminal).toBe(false);
    expect(assistant(projected.snapshot, "a-old")).toMatchObject({ content: old.content, status: "partial", revision: 7, citations: old.citations });
    expect(assistant(projected.snapshot, "a-new")).toMatchObject({ content: "第二次完整回答[D1]。", status: "completed", revision: 3, citations: [{ id: "D1", quote: "新引用" }] });
    expect(projected.snapshot.messages.filter((item) => item.role === "assistant")).toHaveLength(2);
    projected = projectSupportEvent(projected.snapshot, event(25, "run.completed", { tool_calls: 5 }));
    expect(projected.terminal).toBe(true);
    expect(projected.snapshot.runs[0]).toMatchObject({ status: "completed", attempt: 2, tool_calls: 5, last_seq: 25 });
    expect(projected.snapshot.runs[0].error).toBeUndefined();
    expect(before).toEqual(untouched);
  });

  it("accepts a superseded relation at the old revision without assigning that revision to the replacement", () => {
    const before = snapshot([{ id: "a-old", run_id: "run-1", role: "assistant", content: "保留旧片段", status: "partial", revision: 9 }]);
    const result = projectSupportEvent(before, event(21, "message.superseded", {
      message_id: "a-old", replacement_message_id: "a-new", revision: 9,
    }));
    expect(result.accepted).toBe(true);
    expect(result.terminal).toBe(false);
    expect(assistant(result.snapshot, "a-old")).toMatchObject({ content: "保留旧片段", revision: 9, superseded_by: "a-new" });
    expect(assistant(result.snapshot, "a-new")).toMatchObject({ content: "", status: "streaming", revision: 1 });
    expect(assistant(result.snapshot, "a-new").citations ?? []).toEqual([]);
  });

  it("does not append duplicate or older message revisions even when their event sequence is new", () => {
    let state = snapshot();
    for (const [seq, revision, text] of [[21, 3, "重复"], [22, 2, "过时"]] as const) {
      state = projectSupportEvent(state, event(seq, "message.delta", { message_id: "a-current", revision, text })).snapshot;
    }
    state = projectSupportEvent(state, event(23, "message.delta", { message_id: "a-current", revision: 4, text: "新尾段✅" })).snapshot;
    state = projectSupportEvent(state, event(24, "message.finalized", { message_id: "a-current", revision: 3, text: "不能覆盖" })).snapshot;
    expect(assistant(state, "a-current")).toMatchObject({ content: "已存🙂新尾段✅", revision: 4, status: "streaming" });
    expect(state.runs[0].last_seq).toBe(24);
  });

  it("replaces the matching message with full final text and honors explicit empty citations", () => {
    const before = snapshot([{ ...currentDraft, citations: [{ id: "D-old", quote: "候选引用" }] }]);
    const result = projectSupportEvent(before, event(21, "message.finalized", {
      message_id: "a-current", revision: 4, text: "规范最终正文", citations: [],
    }));
    expect(assistant(result.snapshot, "a-current")).toMatchObject({ content: "规范最终正文", status: "completed", revision: 4, citations: [] });
    expect(result.snapshot.runs[0].status).toBe("running");
    expect(result.terminal).toBe(false);
  });

  it("refuses message IDs belonging to another run or to a user message", () => {
    const before = snapshot([currentDraft, { id: "a-foreign", run_id: "run-other", role: "assistant", content: "别轮回答", revision: 2, status: "streaming" }]);
    before.runs.push({ id: "run-other", status: "running", attempt: 1, last_seq: 8 });
    for (const messageId of ["a-foreign", "u-1"]) {
      const result = projectSupportEvent(before, event(21, "message.delta", { message_id: messageId, revision: 4, text: "污染" }));
      expect(result.accepted).toBe(false);
      expect(result.terminal).toBe(false);
      expect(result.snapshot).toEqual(before);
    }
  });

  it("ignores an old attempt terminal rather than ending the new attempt or displaying its failure", () => {
    const before = snapshot();
    const result = projectSupportEvent(before, event(21, "run.failed", { error: "OldProviderError", message: "旧尝试错误" }, 1));
    expect(result.accepted).toBe(false);
    expect(result.terminal).toBe(false);
    expect(result.error).toBeUndefined();
    expect(result.snapshot).toEqual(before);
  });

  it("queues a resume authorization without inventing its target attempt, then applies the real run.started", () => {
    const before = snapshot([], { status: "failed", attempt: 1, error: { type: "ProviderError", message: "上次失败" } });
    const authorized = projectSupportEvent(before, event(21, "run.resume_requested", {
      request_id: "grant-1", client_request_id: "request-1", from_attempt: 1, target_attempt: 2,
    }, 1));
    expect(authorized.snapshot.runs[0]).toMatchObject({ status: "queued", attempt: 1, tool_calls: 5 });
    expect(authorized.snapshot.runs[0].error).toBeUndefined();
    const premature = projectSupportEvent(authorized.snapshot, event(22, "message.delta", { message_id: "a-new", revision: 2, text: "不能提前显示" }));
    expect(premature.accepted).toBe(false);
    expect(premature.snapshot.messages).toEqual(authorized.snapshot.messages);
    const started = projectSupportEvent(authorized.snapshot, event(22, "run.started", { attempt: 2 }));
    expect(started.snapshot.runs[0]).toMatchObject({ status: "running", attempt: 2, tool_calls: 5, last_seq: 22 });
    expect(started.terminal).toBe(false);
  });

  it("回答限制不会从前一次执行泄漏到没有缺口的新终态", () => {
    const before = snapshot([], { status: "partial", attempt: 1, gaps: ["首次审核中断"] });
    const started = projectSupportEvent(before, event(21, "run.started", { attempt: 2 }));
    const result = projectSupportEvent(started.snapshot, event(22, "run.partial", { gaps: [] }));
    expect(result.snapshot.runs[0].status).toBe("partial");
    expect(result.snapshot.runs[0].gaps).toBeUndefined();
    expect(before.runs[0].gaps).toEqual(["首次审核中断"]);
  });

  it("keeps a partial message visible while waiting for the separate timed_out run terminal", () => {
    const partial = projectSupportEvent(snapshot(), event(21, "message.partial", { message_id: "a-current", revision: 4, text: "已经保存的部分正文", citations: [] }));
    expect(partial.terminal).toBe(false);
    expect(partial.snapshot.runs[0].status).toBe("running");
    const result = projectSupportEvent(partial.snapshot, event(22, "run.timed_out", {
      error: "RunBudgetExceeded", message: "达到活动预算", code: "active_budget_exceeded",
    }));
    expect(result.terminal).toBe(true);
    expect(result.error).toContain("达到活动预算");
    expect(result.snapshot.runs[0]).toMatchObject({ status: "timed_out", attempt: 2, tool_calls: 5, error: { type: "RunBudgetExceeded", message: "达到活动预算", code: "active_budget_exceeded" } });
    expect(assistant(result.snapshot, "a-current")).toMatchObject({ content: "已经保存的部分正文", status: "partial", revision: 4 });
  });

  it("does not roll back the cursor or create a ghost run from duplicate, stale or unknown-run events", () => {
    const before = snapshot();
    for (const candidate of [event(20, "run.cancelled"), event(19, "message.delta", { message_id: "a-current", text: "重复", revision: 4 }), event(21, "run.started", { attempt: 2 }, 2, "missing-run")]) {
      const result = projectSupportEvent(before, candidate);
      expect(result.accepted).toBe(false);
      expect(result.snapshot).toEqual(before);
      expect(result.terminal).toBe(false);
    }
  });

  it("ends an awaiting_input execution without losing its question or confirmed context", () => {
    const before = snapshot([{ id: "clarification", run_id: "run-1", role: "assistant", content: "请补充时间窗", status: "completed", revision: 2 }]);
    before.conversation.confirmed_context = { environment_id: "demo-a" };
    const result = projectSupportEvent(before, event(21, "run.awaiting_input", { question: "请补充时间窗" }));
    expect(result.accepted).toBe(true);
    expect(result.terminal).toBe(true);
    expect(result.snapshot.runs[0].status).toBe("awaiting_input");
    expect(assistant(result.snapshot, "clarification").content).toBe("请补充时间窗");
    expect(result.snapshot.conversation.confirmed_context).toEqual({ environment_id: "demo-a" });
  });

  it("retains valid runtime citations that have observation metadata instead of a document quote", () => {
    const runtimeCitation = { id: "O1", kind: "runtime", observation_id: "observation-1", environment_id: "demo-a", tool_name: "get_worker_status", observed_at: "2026-11-23T00:00:00Z" };
    const result = projectSupportEvent(snapshot(), event(21, "message.finalized", { message_id: "a-current", revision: 4, text: "当前采样可达[O1]。", citations: [runtimeCitation] }));
    expect(assistant(result.snapshot, "a-current").citations).toEqual([runtimeCitation]);
    expect(assistant(result.snapshot, "a-current").content).toBe("当前采样可达[O1]。");
  });

  it("does not mutate a closed message or invent a message for missing IDs and invalid revisions", () => {
    const before = snapshot([{ ...currentDraft, status: "completed" }]);
    const invalidPayloads: Record<string, unknown>[] = [
      { message_id: "a-current", revision: 4, text: "不能接长已完成正文" },
      { revision: 2, text: "缺少消息ID" },
      { message_id: "", revision: 2, text: "空消息ID" },
      ...[0, -1, 1.5, Number.NaN, Number.MAX_SAFE_INTEGER + 1].map((revision) => ({ message_id: "a-new", revision, text: "无效版本" })),
    ];
    for (const payload of invalidPayloads) {
      const result = projectSupportEvent(before, event(21, "message.delta", payload));
      expect(result.accepted).toBe(false);
      expect(result.snapshot).toEqual(before);
    }
  });
});
