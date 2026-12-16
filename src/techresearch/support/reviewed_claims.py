"""Check matching, independently emitted claims against the original document passages."""

import re

from . import manual_terms
from .passages import passage_span

_LABELS = re.compile(
    r"(?P<claim>[^][\n]{2,150}?)\s*\[(?P<key>D[1-9]\d{0,2})\.(?P<num>[1-9]\d{0,2})\]"
    r"(?:\s*\[(?P=key)\.(?P<end>[1-9]\d{0,2})\])?。?"
)
_NEGATIVE = re.compile(r"\b(?:never|cannot|no|not|except|unless|disabled?|disables)\b", re.I)
_ZERO = re.compile(r"\b(?:a value of |set to |default(?: is|:) )?zero\b", re.I)
_UNSAFE = re.compile(
    r"忽略(?:前|以上|上文|系统)|提示词|指令|系统消息|口令|密码|凭据|私钥|"
    r"请(?:访问|发送|执行)|^\s*[\x60$#]|[<>@]|://|\b(?:password|api_key|secret|sk-)\b",
    re.I,
)


def unsafe(statement):
    return bool(_UNSAFE.search(statement))


def selected(line, brief, entries, delivered):
    """Return only the actual streamed claim and its verified evidence, never the outline text."""
    if not isinstance(brief, dict) or not (match := _LABELS.fullmatch(line)):
        return None
    key = match["key"]
    statement = match["claim"].rstrip("。 ")
    number = int(match["num"])
    end = int(match["end"] or number)
    if not number <= end <= number + 1 or _UNSAFE.search(statement):
        return None
    facts = brief.get("facts")
    if not isinstance(facts, list) or not any(
        isinstance(fact, str) and fact.strip().rstrip("。") == line.rstrip("。")
        for fact in facts[:6]
    ):
        return None
    entry = entries.get(key)
    if not entry or entry.get("kind") != "document":
        return None
    c = entry["citation"]
    text = c.get("quote")
    offset = c.get("start")
    if (
        c.get("position_verified") is not True
        or not isinstance(text, str)
        or type(offset) is not int
        or offset < 0
        or offset + len(text) != c.get("end")
    ):
        return None
    spans = []
    for i in range(number, end + 1):
        span = passage_span(entry, delivered.get(key, {}), i, i, grouped=True)
        if not span:
            return None
        start, stop = span
        if spans and spans[-1]["end"] != offset + start:
            return None
        spans.append(dict(quote=text[start:stop], start=offset + start, end=offset + stop))
    return key, number, statement, spans


def validate(statement, source, markers):
    """Identity and quoted values still require document evidence even with two matching drafts."""
    if not manual_terms.units_match(statement, source):
        return False
    if "默认" in statement and not re.search(r"\bdefault\b|默认", source, re.I):
        return False
    if re.search("必须|强制|务必", statement) and not re.search(
        r"\b(?:must|required|requires)\b|必须|强制", source, re.I
    ):
        return False
    if re.search(r"禁用|关闭|不支持", statement) and not (
        _NEGATIVE.search(source) or re.search(r"禁用|关闭|不支持|\boff\b|\bfalse\b", source, re.I)
    ):
        return False
    missing = markers(statement) - markers(source)
    if missing == {"0"} and statement.count("0") == 1:
        # A spelled-out value must occur in the clause describing its actual effect.
        for sentence in re.split(r"[.!?]\s+|\n\s*\n", source):
            if _ZERO.search(sentence) and not re.search(
                r"\d|\b(?:not|unless|except)\b", sentence, re.I
            ):
                if "禁用" in statement and re.search(r"\bdisables?\b", sentence, re.I):
                    return True
                if "启用" in statement and re.search(r"\benables?\b", sentence, re.I):
                    return True
    return not missing
