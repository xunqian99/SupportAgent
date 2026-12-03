import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { EvidenceExcerpt, PlanEditor, RunLog } from "../src/components";

describe("研究工作台验收", () => {
  it("含emoji的保存正文按后端字符位置高亮原文", () => {
    render(
      <EvidenceExcerpt
        body="📄中文😀过滤支持。"
        chunkStart={0}
        chunkEnd={9}
        start={4}
        end={6}
      />,
    );
    const quote = screen.getByText("过滤");
    expect(quote.tagName).toBe("MARK");
    expect(quote.parentElement).toHaveTextContent("📄中文😀过滤支持。");
  });
  it("工具调用默认折叠，需要时展开", () => {
    render(
      <RunLog
        events={[
          {
            id: 1,
            kind: "tool_started",
            payload: { tool: "web", query: "PostgreSQL filtering" },
          },
        ]}
      />,
    );
    expect(screen.queryByText("PostgreSQL filtering")).not.toBeInTheDocument();
    fireEvent.click(screen.getByText(/运行记录/));
    expect(screen.getByText("PostgreSQL filtering")).toBeVisible();
  });
  it("计划可编辑，确认提交实际编辑后的目标", () => {
    const onConfirm = vi.fn();
    render(
      <PlanEditor
        plan={{
          goal: "原目标",
          required_points: ["维护成本"],
          questions: [{ id: "a", question: "过滤如何影响召回？" }],
        }}
        busy={false}
        onConfirm={onConfirm}
      />,
    );
    fireEvent.change(screen.getByLabelText("研究目标"), {
      target: { value: "考虑两人维护团队" },
    });
    fireEvent.click(screen.getByRole("button", { name: /确认计划并开始研究/ }));
    expect(onConfirm).toHaveBeenCalledWith(
      expect.objectContaining({ goal: "考虑两人维护团队" }),
    );
  });
});
