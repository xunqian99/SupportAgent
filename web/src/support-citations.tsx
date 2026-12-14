import type { Citation, Message, Run, SupportingQuote } from "./support-projection";

export function answerGaps(run?: Run): string[] {
  if (run?.status !== "partial" || !Array.isArray(run.gaps)) return [];
  return [...new Set(run.gaps.filter((gap) => typeof gap === "string").map((gap) => gap.trim()).filter(Boolean))];
}

function citationText(citation: Citation) {
  if (citation.kind !== "runtime") return citation.quote || citation.title || "未保存摘录";
  const fields = [
    citation.tool_name && `工具 ${citation.tool_name}`,
    citation.environment_id && `环境 ${citation.environment_id}`,
    citation.observed_at && `采样时间 ${citation.observed_at}`,
    citation.observation_id && `采样编号 ${citation.observation_id}`,
  ];
  return fields.filter(Boolean).join(" · ") || citation.quote || "未保存采样信息";
}

function checkedQuotes(citation: Citation) {
  const { quote, start: base, supporting_quotes: spans } = citation;
  if (citation.kind === "runtime" || !Array.isArray(spans) || !quote ||
      typeof base !== "number" || !Number.isSafeInteger(base) || base < 0) return [];
  // Server offsets count Unicode code points. String.slice uses UTF-16 code units.
  const source = Array.from(quote);
  const verified = new Map<string, SupportingQuote>();
  for (const span of spans) {
    if (!span || !Number.isSafeInteger(span.start) || !Number.isSafeInteger(span.end)) continue;
    const start = span.start - base;
    const end = span.end - base;
    if (start < 0 || start >= end || end > source.length) continue;
    if (source.slice(start, end).join("") === span.quote) {
      verified.set(`${span.start}:${span.end}`, span);
    }
  }
  return [...verified.values()];
}

function range(span: SupportingQuote) {
  return `引用原句（字符 ${span.start}:${span.end}）`;
}

function indent(text: string) {
  return text.split(/\r\n?|\n/).map((line) => `    ${line}`).join("\n");
}

export function messageMarkdown(item: Message, run?: Run): string {
  const lines = [`## ${item.role === "user" ? "用户" : "SupportAgent"}`, "", item.content];
  const gaps = answerGaps(run);
  if (gaps.length) lines.push("", "### 回答限制", "", ...gaps.map((gap) => `- ${gap}`));
  for (const [index, citation] of (item.citations || []).entries()) {
    const id = citation.id || index + 1;
    const spans = checkedQuotes(citation);
    if (!spans.length) {
      lines.push("", `> [${id}] ${citationText(citation).replace(/\r\n?|\n/g, "\n> ")}`);
      continue;
    }
    lines.push("", `### [${id}] ${citation.title || "来源"}`);
    for (const span of spans) lines.push("", range(span), "", indent(span.quote));
    lines.push("", "完整片段", "", indent(citationText(citation)));
  }
  return lines.join("\n");
}

export function CitationExcerpt({ citation }: { citation: Citation }) {
  const spans = checkedQuotes(citation);
  const context = <blockquote>{citationText(citation)}</blockquote>;
  if (!spans.length) return context;
  return <>
    {spans.map((span) => <section className="support-quote" key={range(span)}>
      <small>{range(span)}</small>
      <blockquote>{span.quote}</blockquote>
    </section>)}
    <details>
      <summary>完整片段</summary>
      {context}
    </details>
  </>;
}
