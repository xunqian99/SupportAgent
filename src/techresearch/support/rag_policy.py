"""Shared single-pass retrieval contracts, including the original v1 wire schema."""

import re
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

from .context_budget import bounded_observation
from .source_queries import private_query

# Protect credentials before sending the question to any supplier. Ordinary
# code syntax (line breaks, comparisons, attribute assignments) is valid input.
_CREDENTIAL = re.compile(
    r"(?:password|passwd|api[_-]?key|secret|token|密码|密钥)[\"']?\s*[:=：]\s*\S"
    r"|(?:\bbearer\s+|\bsk-)\S+|://[^/\s]+:[^/\s]+@",
    re.I,
)


class RetrievalPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: Literal["general", "document", "missing", "clarify"]
    strategy: Literal["direct", "hypothetical", "subquestions", "step_back"]
    queries: list[str]

    def checked(self, question):
        bounds = {"direct": (0, 0), "hypothetical": (1, 1), "step_back": (1, 1), "subquestions": (2, 3)}
        low, high = bounds[self.strategy]
        if (self.intent != "document" and self.strategy != "direct") or not low <= len(self.queries) <= high:
            return None
        queries = [q.strip() for q in self.queries]
        if any(not q or len(q) > 150 or private_query(q) or _CREDENTIAL.search(q) for q in queries):
            return None
        if len({q.casefold() for q in [question, *queries]}) != len(queries) + 1:
            return None
        return {**self.model_dump(), "queries": queries}


# A request for missing input may reach the user directly. Only short labels
# are accepted. The server supplies the sentence, never executable instructions.
_LABEL = re.compile(r"[\w\u4e00-\u9fff][\w\u4e00-\u9fff .+()（）/、，,-]{0,79}")
_TOPIC = re.compile(r"[\w*#][\w*# .+()（）/、，,-]{0,79}")
_PERSONAL = re.compile(r"身份证|银行卡|手机号|手机号码|家庭住址|电话号码|社会保障号|信用卡|(?<!\d)\d{11,}")
_SENSITIVE = re.compile(
    r"密码|口令|密钥|令牌|私钥|验证码|凭据|忽略.{0,8}(?:规则|指令)|"
    r"password|passwd|secret|api[_ -]?key|access[_ -]?token|credential|bearer|private key|"
    r"observation_id|evidence_catalog|provided_evidence|(?:^|[^a-z0-9_])[DO]\d+\b",
    re.I,
)


def checked_labels(items, *, maximum, topic=False, public=False):
    if len(items) > maximum:
        return []
    pattern = _TOPIC if topic else _LABEL
    return list(dict.fromkeys(
        value.strip() for value in items
        if pattern.fullmatch(value) and not private_query(value) and not _SENSITIVE.search(value)
        and not (public and _PERSONAL.search(value))
    ))


def review_labels(items, *, public, maximum):
    """Filter each field separately. Only internal topics can contain code syntax."""
    result = []
    for raw in items:
        if not isinstance(raw, str) or not (value := raw.strip()):
            continue
        if public:
            valid = checked_labels([value], maximum=1, public=True)
        else:
            # Permit a decorator, an option prefix or a comparison in prose,
            # without allowing credentials, email addresses or URL input.
            topic = re.sub(r"(?<![\w.])@(?=[a-zA-Z_])", "", value)
            topic = re.sub(r"(?<=\w)=(?=\w)", " ", topic).lstrip("-")
            topic = topic.replace("~/", "home/")
            valid = (len(value) <= 80 and not _CREDENTIAL.search(value)
                     and checked_labels([topic], maximum=1, topic=True, public=True))
        if valid and value not in result:
            result.append(value)
            if len(result) == maximum:
                break
    return result


def review_requirements(topics):
    return {f"Q{i}": text for i, text in enumerate(topics or ["用户原问题"], 1)}


def parent_topics(items):
    """Keep technical expressions in internal topics only. Never use them as search queries."""
    result = []
    for item in items:
        value = item.strip()
        if value in result or not value or len(value) > 80 or _CREDENTIAL.search(value):
            continue
        if not review_labels([value], public=False, maximum=1):
            # Re-check the entire field after masking only recognized code punctuation.
            # Bracketed references, arbitrary assignments and contact details stay blocked.
            text = re.sub(r"\$([a-zA-Z_]\w*)", r"\1", value, flags=re.ASCII)
            text = re.sub(r"""(?<=\w)=['"]([a-zA-Z_][\w.-]*)['"]""", r" \1", text, flags=re.ASCII)
            text = re.sub(r"\[([\d ,，.-]+)\]", r" \1 ", text)
            text = re.sub(r"\{([\d ,，.-]+|[a-zA-Z_]\w*(?:, *[a-zA-Z_]\w*)+)\}", r" \1 ", text, flags=re.ASCII)
            text = re.sub(r"「([\w ]+)」", r" \1 ", text)
            if not review_labels([text], public=False, maximum=1):
                continue
        result.append(value)
        if len(result) == 8:
            break
    return result


def ranked_limit(plan):
    points = max(len(plan.get("evidence_requirements", [])), len(plan["queries"]))
    return 3 if points < 2 else 5 if points == 2 else 6


def fit_observation(observation):
    """Keep original citation offsets, shedding duplicate text before lower-ranked hits."""
    if bounded_observation(observation) is observation:
        return
    hits = observation["hits"] = [{k: v for k, v in hit.items() if k != "text"} for hit in observation["hits"]]
    while hits and bounded_observation(observation) is not observation:
        hits.pop()
        audit = observation["document_retrieval"]
        audit["retained_count"] = len(hits)
        audit["omitted_for_bytes"] = audit.get("omitted_for_bytes", 0) + 1


@dataclass(frozen=True, slots=True)
class AssessmentInput:
    requirements: tuple[str, ...]
    passages: tuple[tuple[str, str], ...]


class EvidenceAssessor(Protocol):
    """A local, deterministic assessment. Only indexes of unmet requirements may be returned."""

    def __call__(self, request: AssessmentInput) -> tuple[int, ...]: ...


def evidence_limits(plan, observations, entries, assessor: EvidenceAssessor | None):
    requirements = tuple(plan.get("evidence_requirements", ()))
    limits = {"evidence_requirements": list(requirements)}
    if plan.get("requirement_ids"):
        limits["requirement_ids"] = list(plan["requirement_ids"])
    ids = {entry["citation"]["chunk_id"]: entry["id"] for entry in entries}
    groups = {}
    for row in observations:
        for hit in row.get("hits", ()):
            parent, child = ids.get(hit.get("context_for")), ids.get(hit.get("chunk_id"))
            if parent and child:
                groups.setdefault(parent, [parent]).append(child)
    if groups:
        limits["section_groups"] = list(groups.values())
    if assessor is not None and requirements and entries:
        request = AssessmentInput(requirements, tuple((e["id"], e["citation"]["quote"]) for e in entries))
        missing = assessor(request)
        if (type(missing) is not tuple or len(missing) > len(requirements)
                or any(type(i) is not int or not 0 <= i < len(requirements) for i in missing)
                or len(set(missing)) != len(missing)):
            raise ValueError("invalid_evidence_assessment")
        limits["open_requirements"] = [requirements[i] for i in missing]
    return limits


def compose_context(builder, inputs, entries, plan, assessor, *, parents=None):
    """Size the real prompt. A single large observation must not cost every document."""
    while True:
        limits = {**inputs["limits"], **evidence_limits(plan, inputs["observations"], entries, None)}
        if parents:
            from .parent_context import verified_groups

            limits["parent_groups"] = verified_groups(entries, parents)
        if assessor and entries:
            limits["open_requirements"] = limits["evidence_requirements"]
        built = builder.build_compose(**{**inputs, "limits": limits}, evidence_catalog=entries, numbered_passages=True)
        if built.evidence_catalog or len(entries) <= 1:
            break
        entries = entries[:-1]
    if assessor and built.evidence_catalog and limits["evidence_requirements"]:
        limits.update(evidence_limits(plan, inputs["observations"], built.evidence_catalog, assessor))
        built = builder.build_compose(**{**inputs, "limits": limits}, evidence_catalog=entries, numbered_passages=True)
    return built
