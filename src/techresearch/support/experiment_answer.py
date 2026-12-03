"""Plain-text answer adapter bound to a verified retrieval snapshot."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

from ..providers import text_chat_messages
from .answer import COMPOSE_SYSTEM
from .citation_format import reference_ids
from .context_budget import ContextBudgetError, canonical_json
from .experiment_budget import BudgetedExperimentProvider, ExperimentCaseBudget
from .experiment_config import _json_value

_USAGE_KEYS = {"prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens"}


def _safe_usage(provider):
    calls = getattr(provider, "calls", None)
    value = None
    if isinstance(calls, list) and calls:
        value = calls[-1].get("usage") if isinstance(calls[-1], dict) else None
    if value is None:
        value = getattr(provider, "usage", None)
    if not isinstance(value, dict):
        return None
    result = {
        key: count for key, count in value.items()
        if key in _USAGE_KEYS and type(count) is int and count >= 0
    }
    return result or None


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


class SupportVerifiedAnswerService:
    """Generate a plain-text answer using only citations from the supplied batch."""

    def __init__(self, *, counter=None):
        self.counter = counter

    @staticmethod
    def _entries(hits, snapshot):
        if type(hits) is not list or type(snapshot) is not dict:
            raise ValueError("冻结回答输入无效")
        versions = {row["source_version_id"]: row for row in snapshot.get("versions", [])
                    if isinstance(row, dict) and isinstance(row.get("source_version_id"), str)}
        entries = []
        for number, hit in enumerate(hits, 1):
            if type(hit) is not dict or type(hit.get("citation")) is not dict:
                raise ValueError("检索引用缺失")
            citation = deepcopy(hit["citation"])
            version_id = citation.get("source_version_id")
            version = versions.get(version_id)
            if version is None:
                raise ValueError("citation_version")
            if (hit.get("source_version_id") != version_id
                    or hit.get("source_id") != version.get("source_id")):
                raise ValueError("citation_source")
            artifacts = version.get("artifacts", {})
            parsed = artifacts.get("parsed", {}) if isinstance(artifacts, dict) else {}
            if (citation.get("artifact_id") != parsed.get("id")
                    or citation.get("chunk_id") != hit.get("chunk_id")):
                raise ValueError("citation_artifact")
            chunk = next((item for item in version.get("chunks", [])
                          if isinstance(item, dict) and item.get("id") == citation.get("chunk_id")), None)
            if chunk is None:
                raise ValueError("citation_chunk")
            start, end, quote = citation.get("start"), citation.get("end"), citation.get("quote")
            page = citation.get("page")
            if (type(start) is not int or isinstance(start, bool) or type(end) is not int
                    or isinstance(end, bool) or start >= end or type(quote) is not str
                    or not quote.strip() or (page is not None and (type(page) is not int or page < 1))):
                raise ValueError("citation_range")
            body = version.get("body")
            if (type(body) is not str or not 0 <= start < end <= len(body) or body[start:end] != quote
                    or start < chunk.get("start", 0) or end > chunk.get("end", 0)
                    or page != chunk.get("page")
                    or type(citation.get("provenance")) is not list
                    or _canonical(citation["provenance"]) != _canonical(chunk.get("provenance", []))
                    or hit.get("text") != quote):
                raise ValueError("citation_position")
            entries.append({"id": f"D{number}", "kind": "document", "citation": citation,
                            "text": quote})
        return entries

    @staticmethod
    def _prompt(question, entries, gaps=None):
        evidence = [{"id": entry["id"], "text": entry["text"], "citation": entry["citation"]}
                    for entry in entries]
        return _canonical({"question": question, "evidence_catalog": evidence, "context_gaps": gaps or []})

    def _context(self, question, entries):
        def request(selected, gaps):
            prompt = self._prompt(question, selected, gaps)
            complete = canonical_json(text_chat_messages(COMPOSE_SYSTEM, prompt))
            count = self.counter.count(complete)
            if type(count) is not int or count < 0:
                raise ValueError("tokenizer_invalid_count")
            return prompt, complete, count

        if request([], [])[2] > 12000:
            raise ContextBudgetError()
        selected, omitted, gaps = list(entries), [], []
        while True:
            prompt, complete, count = request(selected, gaps)
            if count <= 12000:
                return prompt, selected, gaps, {
                    "request_sha256": hashlib.sha256(complete.encode("utf-8")).hexdigest(),
                    "total_sizing_tokens": count, "limit": 12000,
                    "tokenizer_id": self.counter.tokenizer_id,
                    "counting_method": self.counter.counting_method,
                    "kept_citation_ids": [entry["id"] for entry in selected],
                    "omitted_citation_ids": list(reversed(omitted)),
                }
            if not selected:
                raise ContextBudgetError()
            omitted.append(selected.pop()["id"])
            gaps = ["输入预算不足，部分资料未送入模型；引用仅允许保留的目录"]

    async def answer_verified(
        self, question, hits, snapshot, index_snapshot, provider, *, scheme="vector", budget=None, progress=None,
    ):
        row = {} if progress is None else progress
        row.update(status="failed", answer="", citations=[], gaps=[], usage=None)
        try:
            if self.counter is None:
                raise ValueError("tokenizer_not_configured")
            if type(question) is not str or not question.strip():
                raise ValueError("question_invalid")
            _json_value(snapshot)
            _json_value(index_snapshot)
            if (type(index_snapshot) is not dict or type(snapshot) is not dict
                    or not snapshot.get("owner_id")
                    or index_snapshot.get("owner_id") != snapshot["owner_id"]
                    or index_snapshot.get("corpus_snapshot_fingerprint") != snapshot.get("fingerprint")
                    or index_snapshot.get("version_ids") != snapshot.get("version_ids")):
                raise ValueError("scope_drift")
            if type(hits) is not list:
                raise ValueError("citation_hits")
            entries = self._entries(hits[:8], snapshot)
            prompt, entries, gaps, metadata = self._context(question, entries)
            row.update(gaps=gaps, context_metadata=metadata)
            if not entries:
                row.update(status="partial", gaps=[*gaps, "没有可用于回答的已核验证据"])
                return row
            if not isinstance(provider, BudgetedExperimentProvider):
                budget = budget if budget is not None else ExperimentCaseBudget(
                    max_logical_provider_calls=3 if scheme == "hybrid_rerank" else 2,
                )
                provider = BudgetedExperimentProvider(provider, budget)
            if budget is not None:
                budget.check()
            chunks = []
            stream = provider.stream_text(COMPOSE_SYSTEM, prompt)
            try:
                try:
                    async for chunk in stream:
                        if type(chunk) is not str:
                            raise ValueError("stream_text_invalid")
                        chunks.append(chunk)
                        row["answer"] = "".join(chunks)
                finally:
                    await stream.aclose()
            except Exception as exc:
                row["answer"] = "".join(chunks)
                row["usage"] = None
                row["status"] = "partial" if row["answer"] else "failed"
                row["error_type"] = "case_timeout" if isinstance(exc, TimeoutError) else type(exc).__name__
                if row["answer"]:
                    row["gaps"].append("模型回答流中断，正文仅保留已收到部分")
                else:
                    row["gaps"].append("模型回答未完成")
                return row
            answer = "".join(chunks)
            referenced = reference_ids(answer)
            allowed = {entry["id"]: entry for entry in entries}
            if any(ref not in allowed for ref in referenced):
                row["gaps"].append("回答包含不存在或未提供的引用编号")
            elif entries and not referenced:
                row["gaps"].append("回答未引用已提供的证据")
            row["answer"] = answer
            if not answer.strip():
                row["gaps"].append("模型没有返回有效正文")
            row["citations"] = [deepcopy(allowed[ref]["citation"]) for ref in referenced if ref in allowed]
            row["usage"] = _safe_usage(provider)
            row["status"] = "completed" if not row["gaps"] else "partial"
            return row
        except Exception as exc:
            code = str(exc)
            row["error_type"] = code if code.startswith("citation_") or code in {
                "tokenizer_not_configured", "scope_drift", "question_invalid",
            } else type(exc).__name__
            return row
