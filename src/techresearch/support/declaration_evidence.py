"""Bounded source declarations used only by the current manual renderer."""

import re
from dataclasses import dataclass

from .semantic_evidence import Fact

_NAME = r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+"
_SECRET = re.compile(
    r"passwd|password|credential|secret|private|token|auth|api_key|access_key", re.I
)
_BREAK = r"(?:\r?\n){2}"
_TOPIC = re.compile(
    r"(?mi)^[^\r\n]+[ \t][¶#][ \t]*\r?$|^\s*(?:example(?:s)?\s*:|[a-z_]\w*\s*=|>>>|[$#])"
)
_HEADING = re.compile(rf"^({_NAME}) [¶#](?=\r?\n)")
_FIELD = re.compile(rf"(?:\A|{_BREAK})(?P<name>{_NAME}){_BREAK}")
_DEFAULT = re.compile(
    rf"^(?:(?P<parent>{_NAME})\s*的\s*)?(?P<name>{_NAME})\s*的?\s*"
    r"(?:默认|缺省)(?:值)?(?:为|是|取)?\s*(?P<action>[\u4e00-\u9fff]{0,6}?)\s*"
    r"(?P<value>\d{1,8}(?:\.\d{1,6})?)\s*(?P<unit>毫秒|秒|分钟|小时|天|次)(?=[，,。；]|$)"
)
_TIME = {
    "millisecond": ("毫秒", "ms"),
    "second": ("秒", "s"),
    "minute": ("分钟", "min"),
    "hour": ("小时", "h"),
    "day": ("天", "d"),
}
_COUNT_ACTIONS = {
    "capture": {"拍摄", "采集", "捕获"},
    "retry": {"重试", "再试"},
    "repeat": {"重复", "反复"},
    "sample": {"抽样", "采样"},
    "run": {"运行", "执行"},
    "poll": {"轮询"},
    "send": {"发送"},
}


def local_header(quote, start, first, last, missing):
    """Ignore examples beyond the selection, never cross them or another declaration."""
    header = _HEADING.match(quote)
    if (
        not header
        or missing != {header[1]}
        or _SECRET.search(header[1])
        or first < header.end()
        or _TOPIC.search(quote[header.end() : last])
        or _FIELD.search(quote[header.end() : last])
    ):
        return None
    return dict(quote=header[0], start=start, end=start + header.end())


@dataclass(frozen=True)
class LocalDefault:
    start: int
    stop: int
    parent: str | None
    marker: tuple[str, str] | None
    fact: Fact
    text: str


def field_default(statement, quote):
    """Return None for unrelated syntax, False for a conflicting local declaration."""
    claim = _DEFAULT.match(statement)
    if not claim:
        return None
    name, parent = claim["name"], claim["parent"]
    fields = [m for m in _FIELD.finditer(quote) if m["name"] == name]
    if not fields:
        return None
    if len(fields) != 1 or _SECRET.search(name + (parent or "")):
        return False
    field = fields[0]
    start = field.start("name")
    if parent:
        title = re.match(r"^([A-Za-z]+(?: [a-zA-Z]+)+) [¶#]\r?\n", quote)
        if not title or title[1].lower().replace(" ", "_") != parent:
            return False
        if _TOPIC.search(quote[title.end() : start]):
            return False
        start = 0
    paragraph = re.split(_BREAK, quote[field.end() :], maxsplit=1)[0].rstrip()
    body = " ".join(paragraph.split())
    if (
        not body.endswith(".")
        or len(re.findall(r"\bdefault\b", body, re.I)) != 1
        or re.search(
            r"\b(?:unless|if|only|except|example|may|might|not|sometimes|usually)\b", body, re.I
        )
        or re.search(r"(?<![a-z0-9_])[a-z]\w*_\w+", body, re.I)
    ):
        return False
    value, unit = claim["value"], claim["unit"]
    number = re.escape(value)
    marker = None
    tail = statement[claim.end() :].strip("。")
    if unit == "次":
        verb = re.search(rf"(?:^|\. )(?:The )?[Dd]efault is to ([a-z]+) {number} times?\.$", body)
        if not verb or claim["action"] and claim["action"] not in _COUNT_ACTIONS.get(verb[1], ()):
            return False
        # Bind only the independent numeric proposition. A consequence in
        # the next clause would require its own evidence.
        if tail:
            if re.search("除非|否则|但|仅|条件|前提|例外|如果|才|除外", tail):
                return False
            statement = statement[: claim.end()]
    else:
        if claim["action"] not in ("", "等", "等待", "间隔"):
            return False
        dimension = re.findall(r"\b(milliseconds?|seconds?|minutes?|hours?|days?)\b", body, re.I)
        if len(dimension) != 1:
            return False
        expected, code = _TIME[dimension[0].lower().removesuffix("s")]
        if unit != expected or not re.search(
            rf"(?:^|\. )(?:The )?[Dd]efault(?: is|:) {number}(?: \([a-zA-Z ]+\))?\.$", body
        ):
            return False
        if tail and not (
            re.fullmatch(
                r"[，,](?:首次|第一次)(?:重试|尝试|执行|采样)?(?:立即|立刻|马上)(?:执行|开始)?",
                tail,
            )
            and re.search(r"\bfirst\b", body, re.I)
            and float(value) == 0
            and re.search(r"\b(?:instantaneous|immediate|immediately)\b", body)
        ):
            return False
        marker = (value, code)
    return LocalDefault(
        start,
        field.end() + len(paragraph),
        parent,
        marker,
        Fact(name, "default", value + (unit if marker else "")),
        statement,
    )


def checked_action(statement, quote):
    """Unify a regular verb with its participle only in a verified modal clause."""
    claim = re.search(r"必须\s*([a-z]{3,24})[，,]\s*只有(?:在)?(?:被)?\s*\1\s*(?:时)?才", statement)
    if not claim or statement.count("必须") != 1 or statement.count("只有") != 1:
        return statement
    verb = claim[1]
    stem = verb[:-1] if verb.endswith("e") else verb
    participle = stem + "ed"
    for sentence in re.split(r"(?<=[.!?])\s+|\n\s*\n", quote):
        source = " ".join(sentence.split())
        if re.search(
            r"\b(?:example|not|never|unless|may|might|optional|if|except|or)\b", source, re.I
        ):
            continue
        if re.fullmatch(
            rf"(?:It|The [a-z]+) (?:is )?[a-z]+ only when {participle}"
            rf"(?: and [a-z ]{{1,60}}, so it| and) must be {participle}\.",
            source,
        ):
            # Preserve all unverified clauses for ordinary scope/condition checks.
            return (
                statement[: claim.start()]
                + f"{verb}，只有被 {participle} 才"
                + statement[claim.end() :]
            )
    return statement
