import { currentMetrics, type Run } from "./support-projection";

const number = new Intl.NumberFormat("zh-CN");

export function RunMetrics({ run }: { run?: Run }) {
  const data = run && currentMetrics(run);
  if (!run || !data) return null;
  const { elapsed_ms, model_calls, unknown_usage_calls, reported_tokens, strategies } = data;
  const duration = elapsed_ms < 1000 ? `${elapsed_ms} 毫秒` : `${number.format(elapsed_ms / 1000)} 秒`;
  const rows = [
    ["模型调用尝试", `${number.format(model_calls)} 次`],
    ["用量", [
      model_calls > unknown_usage_calls && `已报告 ${number.format(reported_tokens)} tokens`,
      unknown_usage_calls > 0 && `${number.format(unknown_usage_calls)} 次用量未知`,
      model_calls === 0 && "未调用模型",
    ].filter(Boolean).join("，")],
    ["向量缓存", [
      `命中 ${data.cache_hits} 次`, `未命中 ${data.cache_misses} 次`,
      data.cache_errors > 0 && `异常 ${data.cache_errors} 次`,
      data.cache_disabled > 0 && `未启用 ${data.cache_disabled} 次`,
    ].filter(Boolean).join("，")],
    ["检索策略", `直接检索 ${strategies.direct} 次，改写 ${strategies.rewrite} 次，拆分 ${strategies.split} 次`],
  ];
  return (
    <details key={run.id + ":" + data.attempt}
      style={{ color: "var(--muted)", fontSize: 12, fontVariantNumeric: "tabular-nums", maxWidth: 440 }}>
      <summary style={{ cursor: "pointer", paddingBlock: 8 }}>
        运行指标 · 第 {data.attempt} 次执行 · {duration}
      </summary>
      <dl style={{ margin: 0, lineHeight: 1.8 }}>
        {rows.map(([label, value]) => (
          <div key={label} style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
            <dt style={{ flexShrink: 0 }}>{label}</dt>
            <dd style={{ color: "var(--text)", margin: 0, textAlign: "right", overflowWrap: "anywhere" }}>{value}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}
