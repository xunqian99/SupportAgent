import { cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { RunMetrics } from "../src/run-metrics";
import { projectSupportEvent, type Run, type Snapshot } from "../src/support-projection";

afterEach(cleanup);

const metrics = {
  attempt: 1, elapsed_ms: 1800, model_calls: 4, reported_tokens: 1320, unknown_usage_calls: 1,
  cache_hits: 1, cache_misses: 1, cache_errors: 0, cache_disabled: 0,
  strategies: { direct: 1, rewrite: 2, split: 1 },
};
const run = { id: "r", status: "completed", attempt: 1, metrics };

function apply(current: Run, type: string, payload: Record<string, unknown>, attempt = 1) {
  const snapshot: Snapshot = { conversation: { id: "c", title: "诊断" }, runs: [current], messages: [] };
  return projectSupportEvent(snapshot, {
    run_id: current.id, seq: (current.last_seq ?? 0) + 1, attempt, type, payload,
  });
}

describe("attempt metrics", () => {
  it("shows the current attempt in a collapsed disclosure with reported and missing usage separated", () => {
    const { container, getByText } = render(<RunMetrics run={run} />);
    const details = container.querySelector("details");
    expect(details).not.toHaveAttribute("open");
    fireEvent.click(getByText(/第 1 次执行/));
    expect(details).toHaveAttribute("open");
    for (const text of ["1.8 秒", "模型调用尝试", "4 次", "已报告 1,320 tokens", "1 次用量未知",
      "向量缓存", "命中 1 次", "未命中 1 次", "直接检索 1 次", "改写 2 次", "拆分 1 次"]) {
      expect(details).toHaveTextContent(text);
    }
  });

  it("never presents wholly missing token usage as zero", () => {
    const { container } = render(<RunMetrics run={{ ...run, metrics: {
      ...metrics, reported_tokens: 0, unknown_usage_calls: 4, cache_disabled: 3, cache_errors: 1,
    } }} />);
    expect(container).toHaveTextContent("4 次用量未知");
    expect(container).not.toHaveTextContent("0 tokens");
    expect(container).toHaveTextContent("未启用 3 次");
    expect(container).toHaveTextContent("异常 1 次");
  });

  it("does not display missing, stale, active or malformed snapshot metrics", () => {
    const { container, rerender } = render(<RunMetrics />);
    expect(container).toBeEmptyDOMElement();
    for (const current of [{ id: "old", status: "completed" }, { ...run, attempt: 2 },
      { ...run, status: "queued" }, { ...run, status: "running" }, { ...run, metrics: { ...metrics, cache_hits: -1 } }]) {
      rerender(<RunMetrics run={current} />);
      expect(container).toBeEmptyDOMElement();
    }
  });

  it("keeps terminal metrics isolated from mutable envelopes, previous attempts and resume snapshots", () => {
    const payload = { metrics: structuredClone(metrics) };
    const current = apply({ id: "r", status: "running", attempt: 1 }, "run.failed", payload).snapshot.runs[0];
    payload.metrics.strategies.direct++;
    expect(current.metrics).toEqual(metrics);
    const queued = apply(current, "run.resume_requested", { from_attempt: 1, target_attempt: 2 }).snapshot.runs[0];
    expect(queued.metrics).toBeUndefined();
    const resumed = apply(current, "run.started", { attempt: 2 }, 2).snapshot.runs[0];
    expect(resumed.metrics).toBeUndefined();
    expect(apply(resumed, "run.partial", { metrics }, 2).snapshot.runs[0].metrics).toBeUndefined();
    const next = { ...metrics, attempt: 2 };
    expect(apply(resumed, "run.completed", { metrics: next }, 2).snapshot.runs[0].metrics).toEqual(next);
    expect(current.metrics).toEqual(metrics);
  });

  it.each([null, undefined, {}, { ...metrics, reported_tokens: 1.5 }, { ...metrics, cache_errors: "0" },
    { ...metrics, unknown_usage_calls: 5 }, { ...metrics, strategies: { direct: -1 } }])(
    "accepts terminal state without trusting invalid metrics %j", (value) => {
      const result = apply({ id: "r", status: "running" }, "run.completed", { metrics: value });
      expect(result.terminal).toBe(true);
      expect(result.snapshot.runs[0].metrics).toBeUndefined();
    },
  );
});
