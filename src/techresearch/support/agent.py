"""The public action contract and graph entry for SupportAgent conversations.

The model returns only a validated public action. Private chain-of-thought is not
stored or emitted; observations and short operation metadata are the durable
conversation context.
"""

import inspect
from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .evidence_coverage import EvidenceScope

if TYPE_CHECKING:
    from .rag_policy import EvidenceAssessor

MAX_RETRIEVAL_DOCUMENTS = 8


class ReActError(ValueError):
    """A model action violates the agent contract or execution budget."""


class AgentAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["retrieve", "call_tool", "clarify", "finish"]
    query: str | None = Field(default=None, max_length=1000)
    document_limit: int | None = Field(
        default=None, strict=True, ge=1, le=MAX_RETRIEVAL_DOCUMENTS,
        description="仅用于retrieve。省略时默认8，可为后续未覆盖的主题预留文档目录容量。",
    )
    tool_name: Literal["get_service_health", "get_queue_status", "get_worker_status",
                       "check_database_connection", "get_recent_logs", "get_dependency_status"] | None = None
    arguments: dict[str, Any] | None = None
    question: str | None = Field(default=None, max_length=2000)
    answer: str | None = Field(default=None, max_length=12000,
                              description="finish动作的简短事实/缺口摘要；最终正文、篇幅和引用由后续文本流单独生成")
    evidence_scope: EvidenceScope | None = None

    @model_validator(mode="after")
    def fields_match_kind(self):
        required = {
            "retrieve": self.query,
            "call_tool": self.tool_name,
            "clarify": self.question,
            "finish": self.answer,
        }[self.kind]
        if required is None or (isinstance(required, str) and not required.strip()):
            raise ValueError(f"{self.kind} action 缺少必要字段")
        if self.kind == "call_tool" and self.arguments is None:
            raise ValueError("call_tool action 缺少 arguments")
        if self.kind != "retrieve" and self.document_limit is not None:
            raise ValueError("document_limit 仅用于 retrieve action")
        return self


def retrieval_search_options(search, document_limit: int | None, *, scheme: str = "hybrid") -> dict[str, Any]:
    options: dict[str, Any] = {"scheme": scheme}
    if document_limit is None:
        return options
    try:
        parameters = inspect.signature(search).parameters
    except (ValueError, TypeError):
        return options
    parameter = parameters.get("limit")
    supports_limit = parameter is not None and parameter.kind in {
        inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY,
    }
    accepts_keywords = any(item.kind == inspect.Parameter.VAR_KEYWORD for item in parameters.values())
    if supports_limit or accepts_keywords:
        options["limit"] = document_limit
    return options


def validated_retrieval_record(value: Any) -> dict[str, Any] | None:
    """Validate fixed audit fields before using or storing the record."""
    if type(value) is not dict or set(value) - {"omitted_for_bytes"} != {
        "requested_limit", "adapter_limit_keyword", "returned_count", "retained_count",
    }:
        return None
    requested = value["requested_limit"]
    accepts_limit = value["adapter_limit_keyword"]
    returned, retained = value["returned_count"], value["retained_count"]
    if requested is not None and (type(requested) is not int or not 1 <= requested <= MAX_RETRIEVAL_DOCUMENTS):
        return None
    if type(accepts_limit) is not bool or (requested is None and accepts_limit):
        return None
    if type(returned) is not int or returned < 0 or type(retained) is not int:
        return None
    omitted = value.get("omitted_for_bytes", 0)
    if (type(omitted) is not int or omitted < 0 or retained < 0
            or retained + omitted != min(returned, MAX_RETRIEVAL_DOCUMENTS)):
        return None
    return value


def document_retrieval_budget(observations: list[dict]) -> dict[str, Any]:
    """Count distinct retained candidates and reserve slots for uninspected returns."""
    from .answer import MAX_DOCUMENT_CATALOG_ENTRIES, SupportEvidenceCatalog

    identities: set[str] = set()
    returned_count = reserved_count = 0
    for observation in observations:
        if observation.get("kind") != "retrieval":
            continue
        audit = validated_retrieval_record(observation.get("document_retrieval"))
        hits = observation.get("hits")
        if not isinstance(hits, list):
            reserved = audit["returned_count"] if audit is not None else MAX_RETRIEVAL_DOCUMENTS
            returned_count += reserved
            reserved_count += reserved
            continue
        unretained = max(0, audit["returned_count"] - len(hits)) if audit is not None else 0
        returned_count += len(hits) + unretained
        reserved_count += unretained
        for hit in hits:
            citation = hit.get("citation") if isinstance(hit, dict) else None
            if not isinstance(citation, dict):
                reserved_count += 1
                continue
            start, end, quote = citation.get("start"), citation.get("end"), citation.get("quote")
            artifact, page = citation.get("artifact_id"), citation.get("page")
            have_identity = all(
                type(citation.get(key)) is str and citation[key] for key in ("source_version_id", "chunk_id")
            )
            if (
                not have_identity or (artifact is not None and (type(artifact) is not str or not artifact))
                or (page is not None and type(page) is not int) or type(quote) is not str or not quote
                or type(start) is not int or type(end) is not int or start < 0 or end - start != len(quote)
            ):
                reserved_count += 1
                continue
            excerpt = quote[:2000]
            identities.add(SupportEvidenceCatalog._document_identity({
                **citation, "quote": excerpt, "end": start + len(excerpt),
            }))
    used = len(identities) + reserved_count
    return {
        "catalog_limit": MAX_DOCUMENT_CATALOG_ENTRIES,
        "default_per_query_limit": MAX_RETRIEVAL_DOCUMENTS,
        "max_per_query_limit": MAX_RETRIEVAL_DOCUMENTS,
        "returned_candidate_count": returned_count,
        "unique_candidate_slots": used,
        "unverified_reserved_slots": reserved_count,
        "remaining_document_slots": max(0, MAX_DOCUMENT_CATALOG_ENTRIES - used),
    }


def retrieval_limit_gaps(observation: dict) -> list[str]:
    if observation.get("kind") != "retrieval":
        return []
    audit = validated_retrieval_record(observation.get("document_retrieval"))
    hits = observation.get("hits")
    if audit is None or (isinstance(hits, list) and len(hits) != audit["retained_count"]):
        return ["检索文档数量审计不完整，不能确认请求上限已落实"]
    gaps = []
    if not isinstance(hits, list):
        gaps.append("检索观察超过保存上限，文档片段无法核验")
    elif audit.get("omitted_for_bytes"):
        gaps.append("检索观察超过保存上限，已舍弃末尾片段")
    if audit["returned_count"] > (audit["requested_limit"] or MAX_RETRIEVAL_DOCUMENTS):
        gaps.append("检索适配器实际返回超过请求的文档上限，保留真实返回数量及缺口")
    return gaps


@dataclass
class ReActResult:
    status: Literal["completed", "awaiting_input", "partial"]
    answer: str | None = None
    question: str | None = None
    observations: list[dict] = field(default_factory=list)
    steps: int = 0
    tool_calls: int = 0
    gaps: list[str] = field(default_factory=list)
    message_id: str | None = None
    citations: list[dict] = field(default_factory=list)


def _public_citations(hits: list[dict]) -> list[dict]:
    """Keep only bounded provenance needed by the report and the UI."""
    citations = []
    for hit in hits[:MAX_RETRIEVAL_DOCUMENTS]:
        raw = hit.get("citation")
        if not isinstance(raw, dict):
            continue
        citation = {
            key: raw[key]
            for key in (
                "title",
                "uri",
                "version_id",
                "source_version_id",
                "chunk_id",
                "quote",
                "start",
                "end",
                "page",
            )
            if key in raw
        }
        if isinstance(citation.get("quote"), str):
            citation["quote"] = citation["quote"][:2000]
        citations.append(citation)
    return citations


class SupportReActEngine:
    """Run bounded, observation-driven actions against retrieval and MCP."""

    def __init__(
        self,
        provider,
        retrieval,
        tools,
        *,
        owner_id: str,
        allowed_tools: set[str] | None = None,
        event_hook=None,
        counter=None,
        persistence=None,
        coverage_metadata=None,
        retrieval_scheme: Literal["hybrid", "hybrid_rerank", "auto"] = "hybrid",
        query_planning: bool = False,
        partial_guidance: bool = False,
        status_shortcut: bool = False,
        repeat_guard: bool = False,
        grounded_answers: bool = False,
        answer_review: Literal["off", "rules", "model"] = "off",
        evidence_assessor: "EvidenceAssessor | None" = None,
    ):
        self.provider = provider
        self.retrieval = retrieval
        if retrieval_scheme not in ("hybrid", "hybrid_rerank", "auto"):
            raise ReActError("不支持的聊天检索方案")
        self.retrieval_scheme = retrieval_scheme
        self.query_planning = query_planning
        self.partial_guidance = partial_guidance
        self.status_shortcut = status_shortcut
        self.repeat_guard = repeat_guard
        self.grounded_answers = grounded_answers
        if answer_review not in ("off", "rules", "model"):
            raise ReActError("不支持的回答复核方式")
        self.answer_review = answer_review
        self.evidence_assessor = evidence_assessor
        self.tools = tools
        self.owner_id = owner_id
        self.allowed_tools = set(allowed_tools or set())
        self.event_hook = event_hook
        self.counter = counter
        self.persistence = persistence
        self.coverage_metadata = deepcopy(coverage_metadata)
        self.answer_sink = None
        self.dispatcher = None

    def bind_storage(self, sessions, claim):
        from .answer import SupportAnswerSink
        from .calls import SupportCallBudget
        from .runtime import SupportRunRuntime

        if claim.owner_id != self.owner_id:
            raise ReActError("回答运行归属错误")
        self.answer_sink = SupportAnswerSink(sessions, claim)
        if self.dispatcher is None:
            self.bind_call_budget(SupportCallBudget(SupportRunRuntime(sessions)), claim)

    def bind_call_budget(self, budget, claim):
        from .dispatch import CallDispatcher

        self.dispatcher = CallDispatcher(budget, claim)
        if hasattr(self.tools, "bind_dispatch"):
            self.tools.bind_dispatch(self.dispatcher)

    def call_profile(self):
        config = getattr(self.provider, "config", None)
        return {"adapter": type(self.provider).__qualname__, **{
            key: getattr(config, key, None) for key in (
                "chat_model", "embedding_model", "embedding_dimensions", "rerank_model", "model_base_url",
                "support_compose_thinking", "support_decision_json_schema",
            )
        }}

    async def _emit(self, kind: str, payload: dict, event_hook=None):
        hook = event_hook if event_hook is not None else self.event_hook
        if hook is None:
            return
        result = hook(kind, payload)
        if inspect.isawaitable(result):
            await result

    async def run(
        self,
        question: str,
        *,
        messages: list[dict] | None = None,
        max_steps: int = 12,
        max_tool_calls: int = 20,
        cancel_event=None,
        event_hook=None,
        confirmed_context: dict | None = None,
        context_revision: int = 0,
        provided_evidence: dict | None = None,
    ) -> ReActResult:
        from .graph import build_support_graph

        if self.answer_sink is None and self.persistence is not None:
            self.bind_storage(self.persistence.sessions, self.persistence.claim)
        if self.dispatcher is not None:
            accepted = await self.dispatcher.snapshot()
            max_steps = min(max_steps, accepted["max_decisions"])
            max_tool_calls = min(max_tool_calls, accepted["max_tool_calls"])
        initial = {
            "question": question, "messages": messages or [],
            "confirmed_context": confirmed_context or {}, "context_revision": context_revision,
            "max_steps": max_steps, "max_tool_calls": max_tool_calls,
        }
        if provided_evidence is not None:
            initial["provided_evidence"] = provided_evidence
        if self.persistence is not None:
            state = await self.persistence.invoke(self, initial, event_hook=event_hook, cancel_event=cancel_event)
        else:
            graph = build_support_graph(self, event_hook=event_hook, cancel_event=cancel_event)
            state = await graph.ainvoke(initial, {"recursion_limit": 150})
        return ReActResult(**state["result"])
