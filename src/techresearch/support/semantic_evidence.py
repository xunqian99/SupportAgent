"""Local, bounded semantic checks for manual claims, independent of the answer protocol."""

import re
from dataclasses import dataclass
from enum import Enum, auto


class Verdict(Enum):
    SUPPORTED = auto()
    CONFLICT = auto()
    UNKNOWN = auto()


@dataclass(frozen=True)
class Fact:
    subject: str
    relation: str
    value: str
    target: str = ""

    def check(self, evidence):
        values = {
            f.value
            for f in evidence
            if (f.subject, f.relation, f.target) == (self.subject, self.relation, self.target)
        }
        if not values:
            return Verdict.UNKNOWN
        return Verdict.SUPPORTED if values == {self.value} else Verdict.CONFLICT


_NAME = r"[a-z][a-z0-9_]{1,63}"
_HEADER = re.compile(rf"(?m)^({_NAME}) [¶#][ \t]*\r?$")
_PRIVATE = re.compile(
    r"password|passwd|secret|token|credential|private|api_key|auth|access_key", re.I
)
_SCALAR = r"None|True|False|Enabled|Disabled|No limit|[0-9]{1,8}"
_DEFAULT = re.compile(
    rf"(?:Added in version \d+(?:\.\d+){{1,3}}\.\n\n)?Default(?: is|:)[ \t]+"
    rf"({_SCALAR})(?: by default)?[ \t]*\.?[ \t]*(?=$|\n\n|\nType:)",
    re.I,
)
_ASSIGNMENT = re.compile(
    rf"(?<![A-Za-z0-9_])({_NAME})\s*的?(?:默认|缺省)(?:值)?(?:为|是|取)?\s*"
    rf"({_SCALAR}|无上限|开启|关闭|启用|禁用)(?=\s*(?:[，。；,、]|$))",
    re.I,
)
_ALIASES = {
    "无上限": "no limit",
    "开启": "true",
    "启用": "true",
    "关闭": "false",
    "禁用": "false",
    "enabled": "true",
    "disabled": "false",
}
_UNITS = {"kilobytes": "千字节", "megabytes": "兆字节", "gigabytes": "吉字节"}
_MEASUREMENT = re.compile(
    r"^Maximum amount of (resident memory|memory), in (kilobytes|megabytes|gigabytes)"
    r"(?: \(([1-9]\d{0,9}) bytes\))?, that may be consumed by a (?:worker|process) "
    r"before it (?:will be|is) replaced(?: by a new (?:worker|process))?\.$",
    re.I,
)
_MODE = re.compile(r"^The default is to send (uncompressed|compressed) messages\.$", re.I)


def sections(quote):
    headings = list(_HEADER.finditer(quote))
    for i, header in enumerate(headings):
        end = headings[i + 1].start() if i + 1 < len(headings) else len(quote)
        if not _PRIVATE.search(header[1]):
            yield header[1], quote[header.end() : end].strip()


def facts(subject, body):
    """Extract complete declarations only. Arbitrary strings and code never become values."""
    body = body.replace("\r\n", "\n")
    if (value := _DEFAULT.match(body)) and not re.search(
        r"(?im)^Default:|^Only (?:for|when)\b", body[value.end() :]
    ):
        scalar = value[1].lower()
        yield Fact(subject, "default", _ALIASES.get(scalar, scalar))
    for sentence in re.split(r"(?<=\.)\s+|\n\s*\n", body):
        sentence = " ".join(sentence.split())
        if mode := _MODE.fullmatch(sentence):
            yield Fact(subject, "compression", mode[1].lower())
        if measure := _MEASUREMENT.fullmatch(sentence):
            name, unit, size = measure.groups()
            target = "常驻内存" if name.lower().startswith("resident") else "内存"
            description = f"{target}用量，单位为{_UNITS[unit.lower()]}"
            if size:
                description += f"（{size} 字节）"
            yield Fact(subject, "threshold", description)


def assignments(text):
    for name, value in _ASSIGNMENT.findall(text):
        yield Fact(name, "default", _ALIASES.get(value.lower(), value.lower()))


_TIME_UNITS = {"millisecond": "毫秒", "second": "秒", "minute": "分钟", "hour": "小时", "day": "天"}
_DURATION = re.compile(
    rf"({_NAME})\s*的?(?:默认|缺省)(?:值)?(?:为|是|取)?\s*(\d{{1,8}})\s*(毫秒|秒|分钟|小时|天)"
)
_DURATION_SOURCE = re.compile(
    rf"({_NAME}) defaults to (\d{{1,8}}) (millisecond|second|minute|hour|day)s?"
)
_DURATION_FOR = re.compile(
    rf"The default is (\d{{1,8}}) (millisecond|second|minute|hour|day)s? for ({_NAME})"
)
_DURATION_SECTION = re.compile(
    r"Default: (?:Expire after )?(\d{1,8}) (millisecond|second|minute|hour|day)s?\.(?=\s|$)"
)
_SUPPORT = re.compile(rf"({_NAME})\s*(不)?支持\s*({_NAME})")
_SUPPORT_SOURCE = re.compile(rf"({_NAME}) (supports|does not support) ({_NAME})")


def _relations(sentence):
    # Only unconditional clauses enter this index. Possibility and examples
    # must not be promoted to capabilities by dropping an auxiliary verb.
    if m := _SUPPORT_SOURCE.fullmatch(sentence):
        yield Fact(m[1], "supports", "no" if m[2].startswith("does") else "yes", m[3])
    elif m := _SUPPORT.fullmatch(sentence):
        yield Fact(m[1], "supports", "no" if m[2] else "yes", m[3])
    elif m := _DURATION_SOURCE.fullmatch(sentence):
        yield Fact(m[1], "duration", m[2] + _TIME_UNITS[m[3]])
    elif m := _DURATION_FOR.fullmatch(sentence):
        yield Fact(m[3], "duration", m[1] + _TIME_UNITS[m[2]])
    elif m := _DURATION.fullmatch(sentence):
        yield Fact(m[1], "duration", m[2] + m[3])


def _valid_relations(text, quote):
    claims = [f for part in re.split("[，。；]", text) for f in _relations(part.strip())]
    if not claims:
        return True
    evidence = [
        f
        for part in re.split(r"[。；;]|\.(?=\s|$)", quote)
        for f in _relations(" ".join(part.split()))
    ]
    for subject, body in sections(quote):
        if m := _DURATION_SECTION.match(body):
            evidence.append(Fact(subject, "duration", m[1] + _TIME_UNITS[m[2]]))
    return all(claim.check(evidence) is Verdict.SUPPORTED for claim in claims)


def _valid_defaults(text, quote):
    claims = list(assignments(text))
    units = [u for u in _UNITS.values() if u in text]
    if not claims and not units:
        return True
    sections_here = list(sections(quote))
    declarations = [f for name, body in sections_here for f in facts(name, body)]
    if units and "内存" in text:
        sizes = re.findall(r"(\d+)\s*字节", text)
        for fact in declarations:
            if fact.relation == "threshold" and fact.subject in text:
                if not all(unit in fact.value for unit in units):
                    return False
                if sizes and sizes != re.findall(r"(\d+) 字节", fact.value):
                    return False
    for claim in claims:
        result = claim.check(declarations)
        if result is Verdict.CONFLICT:
            return False
        if result is Verdict.UNKNOWN:
            # Never borrow another section's value. Free prose still goes through
            # the established source and condition checks.
            if declarations or any(
                name == claim.subject and re.search(r"(?im)^Default:", body)
                for name, body in sections_here
            ):
                return False
    return True


def required(text, quote):
    """An assertion of necessity needs affirmative modality on the same subject."""
    if not re.search(r"是.{0,24}(?:前提|必要条件)|不可或缺|必须|强制要求", text):
        return True
    subjects = set(re.findall(r"[A-Za-z][A-Za-z0-9_]*", re.split("[，。；]", text)[0]))
    for sentence in re.split(r"(?<=[.!?。])\s*|[\n;；]", quote):
        if subjects and not subjects.intersection(re.findall(r"[A-Za-z][A-Za-z0-9_]*", sentence)):
            continue
        if re.search(
            r"\b(?:not|never|optional|may|might|unless|if)\b|无需|不必|并非|可选", sentence, re.I
        ):
            continue
        if re.search(
            r"\b(?:must|required|requires|necessary|prerequisite|mandatory)\b|必须|必要条件|强制",
            sentence,
            re.I,
        ):
            return True
    return False


_FALLBACK = re.compile(
    r"(.+?)[，,]?(?:未设(?:置)?|未指定)时?(?:取|使用|采用)\s*([a-z][a-z0-9]*_[a-z0-9_]+)"
)
_IF_UNSET = re.compile(
    r"\bif you (?:do not|don['’]t) set (?:the )?([^,.]{1,100}), "
    r"(?:these|they|it) will be taken from (?:the )?([a-z0-9_ ]+) settings?\.",
    re.I,
)


def _valid_fallback(text, quote):
    claim = _FALLBACK.search(text)
    if not claim:
        return True
    condition = _IF_UNSET.search(" ".join(quote.split()))
    if not condition:
        return False
    # A later example may contain unrelated identifiers. Scope the assignment
    # to the actual condition and pair multiple fields in source order.
    field = re.split(r"用|定义|的|配置", claim[1])[-1]
    names = re.findall(
        r"[a-z][a-z0-9_]*",
        field.replace("交换机类型", "exchange_type").replace("交换机", "exchange"),
    )
    source = re.split(r" or | and ", condition[1].removesuffix(" values for a key"))
    targets = condition[2].split(" and ")
    return (
        len(names) == 1
        and len(source) == len(targets)
        and (names[0], claim[2]) in zip((s.replace(" ", "_") for s in source), targets, strict=True)
    )


# The condition belongs to the event in the same sentence. A minimum of one,
# a quorum, and all participants are different requirements.
_PARTICIPANTS = {"servers": "服务器", "nodes": "节点", "replicas": "副本"}
_UNTIL = re.compile(
    r"\b(?:a |the )?(?:data-modifying )?transaction is not considered committed until "
    r"all (servers|nodes|replicas) have committed (?:the transaction|it)\.",
    re.I,
)
_WAIT = re.compile(
    r"(?P<scope>同步(?:复制|方案)?中?)?事务(?:须|必须|需等到|只有在|要等)?"
    r"(?:所有|全部)(服务器|节点|副本)(?:都|均)?(?:已)?提交后才(?:视为|算作?|被认为)已提交"
)


def normalize_wait(text, quote):
    """Normalize just the matched predicate, without weakening any other modal."""
    match = _WAIT.match(text)
    if not match:
        return text
    sentences = re.split(r"(?<=\.)\s+", " ".join(quote.split()))
    for index, sentence in enumerate(sentences):
        condition = _UNTIL.search(sentence)
        if not condition or _PARTICIPANTS[condition[1].lower()] != match[2]:
            continue
        if condition.start() and not re.fullmatch(
            r"(?:some solutions are synchronous, meaning that |in synchronous (?:replication|mode), )",
            sentence[: condition.start()],
            re.I,
        ):
            continue
        if match["scope"] and not re.search(r"\bsynchronous\b", sentence, re.I):
            continue
        tail = text[match.end() :].rstrip("。")
        if tail and not (
            re.fullmatch("，(?:故障)?切换不丢(?:失)?数据", tail)
            and index + 1 < len(sentences)
            and re.match(
                r"This guarantees that a failover will not lose any data(?: and |[.])",
                sentences[index + 1],
            )
        ):
            return None
        return (match["scope"] or "") + f"事务在所有{match[2]}都提交后才视为已提交" + tail
    return None


def valid(text, quote, *, parsed=False):
    if quote.lstrip().startswith("$") and re.search("列出|返回|显示|获取|查看", text):
        description = re.sub(r"(?m)^\s*\$[^\n]*", "", quote)
        if not re.search(
            r"\b(?:lists?|returns?|displays?|shows?)\b|列出|返回|显示", description, re.I
        ):
            return False
    return (
        (parsed or _valid_relations(text, quote))
        and _valid_defaults(text, quote)
        and (parsed or required(text, quote))
        and _valid_fallback(text, quote)
    )


def command_intro(text, before, selected):
    """A command example may follow the definition of its output."""
    if not selected.lstrip().startswith("$") or not re.search("列出|返回|显示|获取|查看", text):
        return False
    end = re.search(rf"\busing the ({_NAME}) (?:control )?command:\s*$", " ".join(before.split()))
    if not end or re.search(r"\b(?:cannot|not|never)\b", before, re.I):
        return False
    return all(end[1] in re.findall(_NAME, s) for s in (text, selected.splitlines()[0]))
