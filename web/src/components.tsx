import { useState } from "react";
import { Button, Collapse, Input, Space, Tag } from "antd";
import {
  CheckOutlined,
  MinusCircleOutlined,
  PlusOutlined,
} from "@ant-design/icons";
import type { Plan, RunEvent } from "./types";

export function EvidenceExcerpt({
  body,
  chunkStart,
  chunkEnd,
  start,
  end,
}: {
  body: string;
  chunkStart: number;
  chunkEnd: number;
  start: number;
  end: number;
}) {
  // Server offsets count Unicode code points, including supplementary characters.
  const characters = Array.from(body);
  return (
    <>
      {characters.slice(Math.max(chunkStart, start - 150), start).join("")}
      <mark>{characters.slice(start, end).join("")}</mark>
      {characters.slice(end, Math.min(chunkEnd, end + 150)).join("")}
    </>
  );
}

const eventLabels: Record<string, string> = {
  created: "研究已创建",
  planning: "正在分析需求",
  awaiting_confirmation: "等待确认计划",
  needs_clarification: "需要补充信息",
  plan_confirmed: "研究计划已确认",
  plan_edited: "研究计划已修改",
  tool_started: "开始调用",
  tool_finished: "调用完成",
  tool_error: "调用失败",
  tool_reserved: "登记调用",
  researching: "正在研究",
  research_completed: "本轮研究结束",
  evidence_checked: "证据已检查",
  completed: "研究完成",
  partial: "部分完成",
  failed: "研究失败",
  timed_out: "研究超时",
  cancelled: "研究已取消",
  resumed: "研究已恢复",
  lease_expired: "执行中断，正在恢复",
};
export function RunLog({ events }: { events: RunEvent[] }) {
  return (
    <Collapse
      className="run-log"
      items={[
        {
          key: "log",
          label: `运行记录 · ${events.length} 条`,
          children: (
            <ol className="event-list">
              {events.map((event) => (
                <li key={event.id}>
                  <div>
                    <span>{eventLabels[event.kind] || event.kind}</span>
                    {event.payload.tool ? (
                      <Tag>{String(event.payload.tool)}</Tag>
                    ) : null}
                  </div>
                  {event.payload.query ? (
                    <p>{String(event.payload.query)}</p>
                  ) : null}
                  {event.payload.error ? (
                    <p className="error-text">{String(event.payload.error)}</p>
                  ) : null}
                  {event.payload.gaps ? (
                    <p>{(event.payload.gaps as string[]).join("；")}</p>
                  ) : null}
                </li>
              ))}
            </ol>
          ),
        },
      ]}
    />
  );
}
export function PlanEditor({
  plan,
  busy,
  onConfirm,
}: {
  plan: Plan;
  busy: boolean;
  onConfirm: (plan: Plan) => void;
}) {
  const [value, setValue] = useState<Plan>(structuredClone(plan));
  const valid =
    value.goal.trim() &&
    value.required_points.some((p) => p.trim()) &&
    value.questions.every((q) => q.question.trim());
  return (
    <section className="plan-editor">
      <h2>确认研究计划</h2>
      <p className="secondary">
        调整目标与问题后再开始。系统会围绕必答点查找证据。
      </p>
      <label htmlFor="plan-goal">研究目标</label>
      <Input
        id="plan-goal"
        value={value.goal}
        onChange={(e) => setValue({ ...value, goal: e.target.value })}
        maxLength={2000}
      />
      <label htmlFor="plan-points">必答点（每行一项）</label>
      <Input.TextArea
        id="plan-points"
        rows={3}
        value={value.required_points.join("\n")}
        onChange={(e) =>
          setValue({
            ...value,
            required_points: e.target.value.split("\n").slice(0, 10),
          })
        }
      />
      <h3>研究问题</h3>
      {value.questions.map((q, index) => (
        <div className="question-row" key={q.id}>
          <label htmlFor={"question-" + q.id}>{index + 1}</label>
          <Input
            id={"question-" + q.id}
            aria-label={`子问题 ${index + 1}`}
            value={q.question}
            onChange={(e) =>
              setValue({
                ...value,
                questions: value.questions.map((item) =>
                  item.id === q.id ? { ...q, question: e.target.value } : item,
                ),
              })
            }
            maxLength={1000}
          />
          <Button
            aria-label={`移除子问题 ${index + 1}`}
            icon={<MinusCircleOutlined />}
            disabled={value.questions.length === 1}
            onClick={() =>
              setValue({
                ...value,
                questions: value.questions.filter((item) => item.id !== q.id),
              })
            }
          />
        </div>
      ))}
      <Space wrap>
        <Button
          icon={<PlusOutlined />}
          disabled={value.questions.length >= 3}
          onClick={() =>
            setValue({
              ...value,
              questions: [
                ...value.questions,
                { id: "q" + Date.now(), question: "" },
              ],
            })
          }
        >
          添加问题
        </Button>
        <Button
          type="primary"
          icon={<CheckOutlined />}
          loading={busy}
          disabled={!valid}
          onClick={() =>
            onConfirm({
              ...value,
              required_points: value.required_points.filter((p) => p.trim()),
            })
          }
        >
          确认计划并开始研究
        </Button>
      </Space>
    </section>
  );
}
