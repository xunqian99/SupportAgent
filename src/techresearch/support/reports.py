"""Immutable report versions built from the persisted SupportAgent run journal."""

from html import escape

from sqlalchemy import func, select

from ..storage import (
    SupportConversation,
    SupportMessage,
    SupportReport,
    SupportRun,
    SupportRunEvent,
    now,
)
from .citation_format import checked_quotes
from .events import TERMINAL, EventConflict


class ReportConflict(EventConflict):
    """The run cannot produce the requested report yet."""


def _citation_key(citation: dict) -> tuple:
    return (
        citation.get("version_id"),
        citation.get("chunk_id"),
        citation.get("start"),
        citation.get("end"),
        citation.get("quote"),
    )


def _safe_href(value) -> str:
    """Only preserve navigable HTTP(S) links in an exported HTML report."""
    href = str(value or "")
    if href.startswith(("https://", "http://")):
        return escape(href, quote=True)
    return "#"


def _report_payload(
    conversation: SupportConversation,
    run: SupportRun,
    messages: list[SupportMessage],
    events: list[SupportRunEvent],
) -> dict:
    question = next(
        (message.content for message in reversed(messages) if message.role == "user"),
        "",
    )
    current_key = f"assistant:{run.id}" + (f":{run.attempt}" if run.attempt > 1 else "")
    assistant = next((message for message in reversed(messages) if message.role == "assistant" and message.client_message_id == current_key), None)
    if assistant is None:
        replay_id = next((event.payload.get("message_id") for event in reversed(events)
                          if event.attempt == run.attempt and event.type in {"message.finalized", "message.partial"}), None)
        assistant = next((message for message in messages if message.role == "assistant" and message.id == replay_id), None)
    if assistant is None and run.attempt == 1:
        assistant = next((message for message in reversed(messages) if message.role == "assistant"), None)
    answer = assistant.content if assistant is not None else ""
    citations: list[dict] = []
    observations: list[dict] = []
    failure: dict[str, str] | None = None
    seen: set[tuple] = set()
    # Only legacy first-attempt completions predate explicit message citations.
    use_legacy_candidates = run.attempt == 1 and run.status == "completed"
    for event in events:
        payload = event.payload or {}
        if event.type in {"run.failed", "run.timed_out"} and event.attempt == run.attempt and run.status in {"failed", "timed_out"}:
            failure = {
                "type": str(payload.get("error") or ("TimeoutError" if event.type == "run.timed_out" else "UnknownError")),
                "message": str(payload.get("message") or ("后台运行超时" if event.type == "run.timed_out" else "后台运行失败")),
            }
            if event.type == "run.timed_out" and isinstance(payload.get("code"), str):
                failure["code"] = payload["code"]
        elif event.type in {"message.finalized", "message.partial"} and "citations" in payload and event.attempt == run.attempt:
            use_legacy_candidates = False
            final = payload["citations"]
            citations = [item for item in final if isinstance(item, dict)] if isinstance(final, list) else []
        elif event.type == "retrieval.completed":
            observations.append(
                {
                    "type": "retrieval",
                    "query": payload.get("query", ""),
                    "count": payload.get("count", 0),
                }
            )
            if not use_legacy_candidates:
                continue
            for citation in payload.get("citations", []):
                if not isinstance(citation, dict):
                    continue
                key = _citation_key(citation)
                if key not in seen:
                    seen.add(key)
                    citations.append(citation)
        elif event.type == "tool.completed":
            observations.append(
                {
                    "type": "tool",
                    "tool_name": payload.get("tool_name", ""),
                    "status": payload.get("status", "unknown"),
                }
            )
    result = {
        "conversation_id": conversation.id,
        "run_id": run.id,
        "status": run.status,
        "question": question,
        "answer": answer,
        "citations": citations,
        "observations": observations,
        "last_seq": run.next_seq,
    }
    if failure is not None:
        result["error"] = failure
    if run.status == "partial":
        terminal = next((event for event in reversed(events)
                         if event.attempt == run.attempt and event.type == "run.partial"), None)
        gaps = (terminal.payload or {}).get("gaps") if terminal else None
        if isinstance(gaps, list):
            result["gaps"] = list(dict.fromkeys(gap.strip() for gap in gaps if isinstance(gap, str) and gap.strip()))
    return result


def _quoted_lines(value):
    # Preserve multiline snippets as inert code, even when the document contains
    # Markdown headings or its own fences.
    return ["    " + line for line in str(value or "").splitlines()]


def _markdown_excerpt(citation):
    spans = checked_quotes(citation, citation.get("supporting_quotes"))
    if not spans:
        return [f"> {citation.get('quote', '')}"]
    lines = []
    for span in spans:
        lines.extend([f"引用原句（字符 {span['start']}:{span['end']}）", "",
                      *_quoted_lines(span["quote"]), ""])
    lines.extend(["完整片段", "", *_quoted_lines(citation["quote"])])
    return lines


def _html_excerpt(citation):
    spans = checked_quotes(citation, citation.get("supporting_quotes"))
    quote = "<blockquote>" + escape(str(citation.get("quote") or "")) + "</blockquote>"
    if not spans:
        return quote
    extracts = "".join(
        f"<small>引用原句（字符 {span['start']}:{span['end']}）</small>"
        f"<blockquote>{escape(span['quote'])}</blockquote>" for span in spans
    )
    return extracts + "<details><summary>完整片段</summary>" + quote + "</details>"


def _render_markdown(title: str, data: dict, created_at: str) -> str:
    lines = [
        f"# {title}",
        "",
        f"状态：{data['status']}",
        f"生成时间：{created_at}",
        "",
        "## 问题",
        "",
        data["question"] or "（未保存用户问题）",
        "",
        "## 回答",
        "",
        data["answer"] or "（没有已保存的回答正文）",
        "",
    ]
    if data.get("gaps"):
        lines.extend(["## 回答限制", "", *(f"- {gap}" for gap in data["gaps"]), ""])
    lines.extend(["## 运行证据", ""])
    if data.get("error"):
        lines.insert(
            4,
            f"错误：{data['error'].get('type', 'UnknownError')}：{data['error'].get('message', '后台运行失败')}",
        )
    if data["observations"]:
        for item in data["observations"]:
            label = item["type"]
            detail = item.get("query") or item.get("tool_name") or ""
            status = item.get("status")
            suffix = f"，状态：{status}" if status else ""
            lines.append(f"- {label}: {detail}{suffix}")
    else:
        lines.append("- 无")
    lines.extend(["", "## 引用", ""])
    if data["citations"]:
        for index, citation in enumerate(data["citations"], 1):
            title_text = citation.get("title") or "来源"
            lines.extend(
                [
                    f"### [{citation.get('id', index)}] {title_text}",
                    "",
                    *_markdown_excerpt(citation),
                    "",
                    f"来源：{citation.get('uri', '')}",
                    f"环境：{citation.get('environment_id', '')}，采样时间：{citation.get('observed_at', '')}",
                    *([f"工具：{citation.get('tool_name', '')}，采样编号：{citation['observation_id']}"]
                      if citation.get("kind") == "runtime" and citation.get("observation_id") else []),
                    "版本：{version}，片段：{chunk}，范围：{start}:{end}，页码：{page}".format(
                        version=citation.get("version_id", ""),
                        chunk=citation.get("chunk_id", ""),
                        start=citation.get("start", ""),
                        end=citation.get("end", ""),
                        page=citation.get("page") or "—",
                    ),
                    "",
                ]
            )
    else:
        lines.append("无已保存引用。")
    return "\n".join(lines)


def _render_html(title: str, data: dict, created_at: str) -> str:
    def text(value) -> str:
        return escape("" if value is None else str(value))

    observations = "".join(
        "<li>"
        + text(item["type"])
        + ": "
        + text(item.get("query") or item.get("tool_name") or "")
        + ("，状态：" + text(item["status"]) if item.get("status") else "")
        + "</li>"
        for item in data["observations"]
    ) or "<li>无</li>"
    citations = "".join(
        "<article><h3>[{index}] {title}</h3>{quote}"
        "<p>来源：<a rel=\"noreferrer\" href=\"{uri}\">{uri}</a></p>"
        "<small>版本：{version} · 片段：{chunk} · 范围：{start}:{end} · 页码：{page}"
        " · 环境：{environment} · 采样时间：{observed_at}{runtime_identity}</small></article>".format(
            index=text(citation.get("id", index)),
            title=text(citation.get("title") or "来源"),
            quote=_html_excerpt(citation),
            uri=_safe_href(citation.get("uri")),
            version=text(citation.get("version_id")),
            chunk=text(citation.get("chunk_id")),
            start=text(citation.get("start")),
            end=text(citation.get("end")),
            page=text(citation.get("page") or "—"),
            environment=text(citation.get("environment_id")), observed_at=text(citation.get("observed_at")),
            runtime_identity=(" · 工具：" + text(citation.get("tool_name"))
                              + " · 采样编号：" + text(citation["observation_id"]))
                             if citation.get("kind") == "runtime" and citation.get("observation_id") else "",
        )
        for index, citation in enumerate(data["citations"], 1)
    ) or "<p>无已保存引用。</p>"
    error = data.get("error")
    gaps = "".join(f"<li>{text(gap)}</li>" for gap in data.get("gaps", []))
    error_html = (
        "<p>错误："
        + text(error.get("type", "UnknownError"))
        + "："
        + text(error.get("message", "后台运行失败"))
        + "</p>"
        if error
        else ""
    )
    return (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width\"><title>"
        + text(title)
        + "</title><style>body{max-width:860px;margin:40px auto;padding:0 24px;"
        "font:16px/1.8 system-ui;color:#202b36}blockquote{border-left:3px solid #248477;"
        "padding-left:16px;white-space:pre-wrap}article{border-top:1px solid #d9e2ec;padding:16px 0;"
        "overflow-wrap:anywhere}summary{cursor:pointer}"
        "small{color:#52606e}</style></head><body><main><h1>"
        + text(title)
        + "</h1><p>状态："
        + text(data["status"])
        + "<br>生成时间："
        + text(created_at)
        + "</p>"
        + error_html
        + "<h2>问题</h2><p>"
        + text(data["question"] or "（未保存用户问题）")
        + "</p><h2>回答</h2><p>"
        + text(data["answer"] or "（没有已保存的回答正文）").replace("\n", "<br>")
        + "</p>"
        + (f"<h2>回答限制</h2><ul>{gaps}</ul>" if gaps else "")
        + "<h2>运行证据</h2><ul>"
        + observations
        + "</ul><h2>引用</h2>"
        + citations
        + "</main></body></html>"
    )


class SupportReportService:
    def __init__(self, sessions):
        self.sessions = sessions

    @staticmethod
    def _owned_run(
        session, owner_id: str, run_id: str, *, lock: bool = False
    ) -> SupportRun:
        query = (
            select(SupportRun)
            .join(SupportConversation, SupportRun.conversation_id == SupportConversation.id)
            .where(SupportRun.id == run_id, SupportConversation.owner_id == owner_id)
        )
        if lock:
            query = query.with_for_update()
        run = session.scalar(query)
        if run is None:
            raise LookupError("运行不存在")
        return run

    @staticmethod
    def _serialize(report: SupportReport, *, include_body: bool = True) -> dict:
        result = {
            "id": report.id,
            "run_id": report.run_id,
            "version": report.version,
            "operation_key": report.operation_key,
            "data": report.data,
            "created_at": report.created_at.isoformat(),
        }
        if include_body:
            result.update({"markdown": report.markdown, "html": report.html})
        return result

    def create(self, owner_id: str, run_id: str, operation_key: str | None = None) -> dict:
        if operation_key is not None and not operation_key.strip():
            raise ReportConflict("报告幂等键无效")
        with self.sessions.begin() as session:
            run = self._owned_run(session, owner_id, run_id, lock=True)
            if operation_key:
                existing = session.scalar(
                    select(SupportReport).where(
                        SupportReport.run_id == run_id,
                        SupportReport.operation_key == operation_key,
                    )
                )
                if existing is not None:
                    return {**self._serialize(existing), "created": False}
            if run.status not in TERMINAL:
                raise ReportConflict("运行尚未结束")
            conversation = session.get(SupportConversation, run.conversation_id)
            messages = list(
                session.scalars(
                    select(SupportMessage)
                    .where(SupportMessage.run_id == run.id)
                    .order_by(SupportMessage.created_at, SupportMessage.id)
                )
            )
            events = list(
                session.scalars(
                    select(SupportRunEvent)
                    .where(SupportRunEvent.run_id == run.id)
                    .order_by(SupportRunEvent.seq)
                )
            )
            created_at = now().isoformat()
            data = _report_payload(conversation, run, messages, events)
            report = SupportReport(
                run_id=run.id,
                conversation_id=run.conversation_id,
                version=(
                    session.scalar(
                        select(func.max(SupportReport.version)).where(
                            SupportReport.run_id == run.id
                        )
                    )
                    or 0
                )
                + 1,
                operation_key=operation_key,
                data=data,
                markdown=_render_markdown(conversation.title, data, created_at),
                html=_render_html(conversation.title, data, created_at),
            )
            session.add(report)
            session.flush()
            return {**self._serialize(report), "created": True}

    def list_reports(self, owner_id: str, run_id: str) -> list[dict]:
        with self.sessions() as session:
            self._owned_run(session, owner_id, run_id)
            return [
                self._serialize(row, include_body=False)
                for row in session.scalars(
                    select(SupportReport)
                    .where(SupportReport.run_id == run_id)
                    .order_by(SupportReport.version.desc())
                )
            ]

    def get(self, owner_id: str, run_id: str, version: int) -> dict:
        with self.sessions() as session:
            self._owned_run(session, owner_id, run_id)
            report = session.scalar(
                select(SupportReport).where(
                    SupportReport.run_id == run_id,
                    SupportReport.version == version,
                )
            )
            if report is None:
                raise LookupError("报告不存在")
            return self._serialize(report)
