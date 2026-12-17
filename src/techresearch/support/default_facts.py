"""Typed defaults from the draft and independently from cited declarations."""

import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .semantic_evidence import Fact, Verdict

# Default values use a small typed vocabulary. Never coerce 0/1 into booleans.
_NAME = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*|-\w+)*"
_NUMBER = r"-?[0-9]{1,18}(?:\.[0-9]{1,12})?"
_LABEL = re.compile(r"D[1-9][0-9]?\.[1-9][0-9]{0,2}")
_BOOLEAN = {
    "true": "true", "enabled": "true", "on": "true", "启用": "true", "打开": "true", "开启": "true",
    "false": "false", "disabled": "false", "off": "false", "禁用": "false", "关闭": "false",
    "未开启": "false", "未启用": "false", "不开启": "false", "不启用": "false",
}
_UNITS = {
    "ms": ("毫秒", "ms", "millisecond", "milliseconds"),
    "s": ("秒", "s", "sec", "second", "seconds"),
    "min": ("分钟", "min", "minute", "minutes"),
    "h": ("小时", "h", "hour", "hours"),
    "d": ("天", "d", "day", "days"),
}
_UNIT = {alias: unit for unit, words in _UNITS.items() for alias in words}
_LITERAL = re.compile(rf"({_NUMBER})[ \t]*([a-zA-Z]+|毫秒|秒|分钟|小时|天)?")
_DEFAULT = re.compile(r"\bdefaults?\b|默认|缺省", re.I | re.ASCII)
_FLAGS = re.compile(r"\b(?:true|false|enabled|disabled|on|off)\b|启用|开启|打开|禁用|关闭", re.I | re.ASCII)
_HEADING = re.compile(rf"(?:#{{1,6}}\s+({_NAME})|({_NAME})\s+[¶#])", re.ASCII)
_FIELD = re.compile(rf"({_NAME})\s*\([^()\n]{{1,80}}\)\s*[–—:-]\s*(.*)", re.ASCII)
# The whole declaration, including the identifier, must match one of these
# forms. An example's assignment and a conditional "if true" are not defaults.
_NAMED = re.compile(
    rf"(?P<name>{_NAME})\s*(?:的?(?:默认|缺省)(?:值)?(?:为|是|取)?|"
    r"(?:defaults? to|(?:has )?a default of|default(?: value)?(?: is)?|is)\b)"
    r"\s*[:：=]?\s*(?P<scalar>.+)", re.ASCII | re.I,
)
_PREFIX = re.compile(rf"(?:the )?default (?:value (?:of|for) )?({_NAME}) is (.+)", re.ASCII | re.I)
_LOCAL = re.compile(r"(?:default(?: value)?(?: is)?\b|(?:默认|缺省)(?:值)?(?:为|是)?)\s*[:：=]?\s*(.+)",
                    re.ASCII | re.I)
_SUFFIX = re.compile(r"(.+?)\s+by default", re.ASCII | re.I)
_INLINE = re.compile(r"(?:^|[.!?]\s+)(?:if\s+)?(true|false)\s*\(default(?: value)?\)(?=,|\.|$)", re.ASCII | re.I)
_LIMIT = re.compile(r"(?:^|[.。]\s*)(?:only (?:for|when)\b|仅限|仅在)", re.ASCII | re.I | re.M)
_DESCRIBED = re.compile(r"By default,\s+([\w -]+) is (\w+)\.?", re.ASCII | re.I)
_QUALIFIER = re.compile(r"\b(?:if|when|since|only|unless|except|version|in|on|for|until)\b|仅|版本|条件", re.I)


def _value(raw):
    raw = raw.strip().strip("\x60").lower()
    if raw in _BOOLEAN:
        return _BOOLEAN[raw]
    if raw in ("null", "none"):
        return "none"
    if match := _LITERAL.fullmatch(raw):
        amount = Decimal(match[1])
        number = format(amount, "f")
        if "." in number:
            number = number.rstrip("0").rstrip(".")
        if not amount:
            number = "0"
        if not match[2]:
            return number
        if match[2] in _UNIT:
            return number + " " + _UNIT[match[2]]
    return None


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate keys")
    return dict(pairs)


@dataclass(frozen=True)
class DefaultRecord:
    fact: Fact
    labels: tuple[str, ...]

    def line(self):
        value, _, unit = self.fact.value.partition(" ")
        display = "None" if value == "none" else value
        if unit:
            display += " " + _UNITS[unit][0]
        return f"{self.fact.subject} 默认值为 {display} " + "".join(f"[{key}]" for key in self.labels)


def parse_record(line):
    """The model selects a fact. It cannot supply the verification text or the rendered claim."""
    try:
        obj = json.loads(line, object_pairs_hook=_unique, parse_float=Decimal)
    except (ValueError, InvalidOperation, RecursionError):
        return None
    if not isinstance(obj, dict) or set(obj) - {"subject", "relation", "value", "unit", "evidence"}:
        return None
    name = obj.get("subject")
    if (obj.get("relation") != "default_value" or "value" not in obj or not isinstance(name, str)
            or len(name) > 96 or not re.fullmatch(_NAME, name, re.ASCII)):
        return None
    labels = obj.get("evidence")
    if isinstance(labels, str):
        labels = [labels]
    if (not isinstance(labels, list) or not 1 <= len(labels) <= 2
            or not all(isinstance(s, str) and _LABEL.fullmatch(s) for s in labels)
            or len(set(labels)) != len(labels)):
        return None
    raw = obj["value"]
    if type(raw) in (Decimal, int):
        if "unit" in obj and (not isinstance(obj["unit"], str) or obj["unit"] not in _UNITS):
            return None
        # Bound exponent expansion before converting to decimal notation.
        if isinstance(raw, Decimal) and (raw.adjusted() >= 18 or raw.as_tuple().exponent < -12):
            return None
        value = _value(format(raw, "f" if isinstance(raw, Decimal) else "d") + obj.get("unit", ""))
    elif (raw is None or type(raw) is bool) and "unit" not in obj:
        value = _value(str(raw))
    else:
        return None
    if value is None:
        return None
    return DefaultRecord(Fact(name, "default", value), tuple(labels))


def _statement(text, heading=None):
    """Extract a single declaration with an explicit subject or a scoped heading."""
    text = text.strip().rstrip("。.").replace("\x60", "").strip()
    if not _DEFAULT.search(text):
        return None
    if match := _PREFIX.fullmatch(text):
        name, raw = match.groups()
    elif heading and (match := _LOCAL.fullmatch(text)):
        name, raw = heading, match[1]
    elif match := _NAMED.fullmatch(text):
        name, raw = match.groups()
    else:
        return None
    if suffix := _SUFFIX.fullmatch(raw):
        raw = suffix[1]
    if value := _value(raw):
        return Fact(name, "default", value)
    return None


def _declaration(text, heading):
    if fact := _statement(text, heading):
        return fact
    if qualifier := _QUALIFIER.search(text):
        if limited := _statement(text[:qualifier.start()].rstrip(" ("), heading):
            return Fact(limited.subject, "conditional_default", limited.value)
    return None


def declarations(passage):
    """Only use the selected body and its verified heading, never the catalog title."""
    header = passage.header["quote"] if passage.header else ""
    lines = [s.strip().replace("\x60", "") for s in (header + "\n" + passage.text).splitlines() if s.strip()]
    heading = None
    for index, line in enumerate(lines):
        if m := _HEADING.fullmatch(line):
            heading = m[1] or m[2]
            continue
        if line in ("¶", "#") and index and re.fullmatch(_NAME, lines[index - 1], re.ASCII):
            heading = lines[index - 1]
            continue
        if re.fullmatch(r"Added in version \d+(?:\.\d+)+\.", line, re.I):
            continue
        field_label = _FIELD.fullmatch(line)
        if field_label:
            heading, line = field_label.groups()
        if heading:
            for value in _INLINE.findall(line):
                yield Fact(heading, "default", value.lower())
        if field_label and not _DEFAULT.search(line):
            continue
        if re.match(r"^#|.* [¶#]$", line):
            heading = None
            continue
        first, *rest = re.split(r"(?<=\.)\s+|。", line)
        if heading and (m := _DESCRIBED.fullmatch(first)) and (value := _value(m[2])):
            # A named subject takes precedence over the surrounding heading.
            if re.fullmatch(_NAME, m[1], re.ASCII):
                yield Fact(m[1], "default", value)
            elif m[1].split()[0] == heading.split("_")[-1]:
                yield Fact(heading, "default", value)
            continue
        # Some HTML signatures split the qualifier and field into separate
        # lines. Bind the following description to that exact member only.
        if index >= 2 and lines[index - 2].endswith(".") and (m := _PREFIX.fullmatch(first.rstrip("."))):
            parent, field = lines[index - 2][:-1], lines[index - 1]
            if (re.fullmatch(_NAME, parent, re.ASCII) and re.fullmatch(_NAME, field, re.ASCII)
                    and field.split("_")[-1] == m[1] and (value := _value(m[2]))):
                yield Fact(field, "default", value)
                yield Fact(f"{parent}.{field}", "default", value)
                continue
        # A parenthetical explanation cannot override the declared scalar.
        if not _QUALIFIER.search(first):
            first = re.sub(r"(?<=\s)\([^()]+\)\.?$", "", first).strip()
        if fact := _declaration(first, heading):
            yield fact
            for part in rest:
                if other := _declaration(part, heading):
                    yield other
        elif not _LOCAL.fullmatch(first):
            heading = None


def _described_boolean(statement, passages):
    """Resolve an implicit subject only within one unambiguous definition."""
    markers = list(_DEFAULT.finditer(statement))
    if len(markers) != 1:
        return None
    mark = markers[0]
    left = statement[:mark.start()].strip()
    right = re.split(r"[，,；;。]", statement[mark.end():], maxsplit=1)[0]
    annotated = left.endswith(("（", "("))
    if annotated:
        value = _value(left[:-1].strip().removeprefix("为").strip())
    else:
        value = _value(re.sub(r"^(?:值)?(?:为|是)?\s*", "", right))
    if value not in {"true", "false"}:
        return None
    facts = {f for passage in passages for f in declarations(passage)}
    if len({f.subject for f in facts}) != 1:
        return None
    subject = next(iter(facts)).subject
    if not annotated and not re.search(r"(?<![\w.-])" + re.escape(subject) + r"(?![\w.-])", statement, re.ASCII):
        return None
    return Fact(subject, "default", value)


def _prose_claim(statement, passages):
    """Additional prose must not introduce a second or unparsed scalar assignment."""
    candidates = []
    for part in re.split(r"[，,；;。]", statement):
        if not (marker := _DEFAULT.search(part)):
            continue
        if fact := _statement(re.split(r"[（(]", part, maxsplit=1)[0]):
            candidates.append(fact)
            continue
        tail = part[marker.end():].lstrip()
        scalar = re.search(r"\d|\b(?:none|null)\b", tail, re.ASCII | re.I)
        # A description of default behavior can contain a measurement
        # without assigning that measurement to a configuration field.
        assignment = tail.startswith(("值", "为", "是", "取", ":", "：", "=")) or marker[0].isascii()
        if _FLAGS.search(part) or (scalar and (candidates or (assignment and _NAMED.fullmatch(part.strip())))):
            candidates.append(None)
    if len(candidates) > 1:
        return None, "multiple_defaults"
    if candidates:
        if candidates[0]:
            return candidates[0], None
        if _FLAGS.search(statement) and (fact := _described_boolean(statement, passages)):
            return fact, None
        return None, "unverified_default"
    return None, None


def check_default(statement, passages, claim=None, prose_proof=None):
    """Return None for ordinary prose. All recognized defaults use the same fact check."""
    if not _DEFAULT.search(statement):
        return None
    claim = claim or _statement(statement)
    descriptive = claim is None
    if not claim:
        claim, reason = _prose_claim(statement, passages)
        if reason:
            return Verdict.UNKNOWN, reason, []
        if not claim:
            return None
    primary = passages[0]
    if not primary.version or any(p.version != primary.version for p in passages):
        return Verdict.UNKNOWN, "different_versions", []
    proofs = []
    bound = False
    for passage in passages:
        facts = list(declarations(passage))
        if any(f.subject == claim.subject and f.relation == "conditional_default" for f in facts):
            return Verdict.UNKNOWN, "conditional_default", []
        decision = claim.check(facts)
        if decision is Verdict.CONFLICT:
            return decision, "conflicting_default", []
        if decision is Verdict.SUPPORTED:
            if _LIMIT.search(passage.text):
                return Verdict.UNKNOWN, "conditional_default", []
            # Only an original heading or an already checked continuation
            # can bridge a split. A second document cannot replace D1.
            if passage.key == primary.key:
                heading = passage.header
                bound |= (passage is primary
                          or bool(heading and primary.span["start"] <= heading["start"]
                                  and heading["end"] <= primary.span["end"])
                          or (descriptive and (passage.key, passage.span) in (prose_proof or ())))
            proofs.extend(passage.receipts(with_heading=bool(passage.header)))
    if not bound:
        return Verdict.UNKNOWN, "missing_declaration", []
    if descriptive:
        if not prose_proof:
            return Verdict.UNKNOWN, "unsupported_citation", []
        proofs = list(prose_proof) + [p for p in proofs if p not in prose_proof]
    return Verdict.SUPPORTED, "verified_default", proofs
