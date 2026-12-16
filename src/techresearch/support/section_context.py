"""Locate context without treating adjacent text as evidence for unrelated values."""

import ast
import re
from dataclasses import dataclass

from . import manual_clauses
from .passages import MAX_SELECTION, passage_span

_VALUE = re.compile(
    r"(?<![A-Za-z0-9_])([a-zA-Z][a-zA-Z0-9_]+)\s*=\s*(True|False|None)(?![a-zA-Z0-9_])"
)
_PARTIAL = re.compile(
    r"\b(?:some|certain|a subset of)\b[^.!?]{0,120}\b(?:may|might|can|could)\b", re.I
)


def preserves_scope(statement, quote):
    if "缺省" in statement and not re.search(r"default|默认|缺省|unless specified", quote, re.I):
        return False
    for clause in re.split("[，。；]", statement):
        limit = re.search("仅含|只含|只包含|仅包含|全都|一概", clause)
        if (
            limit
            and not re.search("部分|可能|有些|某些", clause[: limit.start()])
            and _PARTIAL.search(quote)
        ):
            return False
    return True


# Keep the subject and output type together. The translation is deliberately
# closed: no unverified effect or instruction is copied from the draft.
_NOUN = {
    "records": "记录",
    "responses": "响应",
    "results": "结果",
    "messages": "消息",
    "objects": "对象",
    "strings": "字符串",
    "decoded strings": "解码后的字符串",
    "values": "值",
    "rows": "行",
    "files": "文件",
    "events": "事件",
}
_ACTION = {"returned": "返回", "sent": "发送", "provided": "提供", "delivered": "交付"}
_BEHAVIOR = re.compile(
    r"All ([a-z]+) are ([a-z]+) as ([a-zA-Z][a-zA-Z0-9_]*)(?: in [a-zA-Z]+)?\.", re.I
)
_CONVERSION = re.compile(
    r"To (?:receive|obtain|get) ([a-z ]{1,40}), (?:set|use) ([a-zA-Z][a-zA-Z0-9_]+)\s*=\s*(True|False|None)\s*\."
)


def _example_assignment(line, key, value):
    """Recognize a matching keyword in a single example call, without running it."""
    if not re.match(r"^\s*(?:[A-Za-z_]\w*\s*=\s*)?(?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*\(", line):
        return False
    try:
        operation = ast.parse(line.strip()).body
    except (SyntaxError, ValueError, RecursionError):
        return False
    if len(operation) != 1 or not isinstance(operation[0], (ast.Expr, ast.Assign)):
        return False
    call = operation[0].value
    if not isinstance(call, ast.Call):
        return False
    return any(
        pair.arg == key
        and isinstance(pair.value, ast.Constant)
        and pair.value.value is {"True": True, "False": False, "None": None}[value]
        for pair in call.keywords
    )


def literal_behavior(statement, quote, *, expanded=False):
    """Reconstruct two explicit facts instead of inferring a default."""
    if not re.search(r"默认|缺省", statement) or re.search(
        "不|否|未|禁止|除非|如果|仅|必须|只能", statement
    ):
        return statement
    declarations = _VALUE.findall(statement)
    if len(declarations) != 1:
        return statement
    key, value = declarations[0]
    if re.search(r"private|secret|password|token|credential|api_key|auth", key, re.I):
        return statement
    # An example may repeat the prose instruction, but two instructions,
    # conflicting values or a negation are ambiguous.
    declarations = []
    for line in quote.splitlines():
        values = [v for k, v in _VALUE.findall(line) if k == key]
        if values == [value] and _example_assignment(line, key, value):
            continue
        declarations.extend(values)
    if declarations != [value]:
        return statement
    lines = re.split(r"(?<=[.!?])\s+|\n\s*\n", quote.strip())
    for before, after in zip(lines, lines[1:], strict=False):
        before, after = " ".join(before.split()), " ".join(after.split())
        if expanded:
            before = re.sub(r"^The ([a-z]+) are always ", r"All \1 are ", before)
            after = re.sub(r"^For ([a-z ]{1,40}), ", r"To get \1, ", after)
        default = _BEHAVIOR.fullmatch(before)
        conversion = _CONVERSION.fullmatch(after)
        if not default or not conversion or conversion.groups()[1:] != (key, value):
            continue
        subject = _NOUN.get(default[1].lower())
        verb = _ACTION.get(default[2].lower())
        output = _NOUN.get(conversion[1].lower())
        if not subject or not verb or not output or subject not in statement:
            continue
        if default[3] not in re.findall(r"[a-zA-Z][a-zA-Z0-9_]*", statement):
            continue
        return f"所有{subject}以 {default[3]} 形式{verb}，要得到{output}可设置 {key}={value}"
    return statement


# The parser separates headings from their bodies at blank lines. Offsets
# alone cannot tell us whether the bytes between two excerpts were blank.
def verified_breaks(body, version, artifact, chunks):
    ordered = sorted(chunks, key=lambda c: c.start)
    for left, right in zip(ordered, ordered[1:], strict=False):
        if 0 <= left.end < right.start <= len(body) and body[left.end : right.start] in {
            "\n\n",
            "\r\n\r\n",
        }:
            yield (version, artifact, left.end, right.start)


_BREAK = re.compile(r"(?:\r?\n){2}")
_INLINE = re.compile(
    r"(?:^|(?:\r?\n){2})(?P<heading>(?P<alias>-[A-Za-z])(?:[ \t]*[,/][ \t]*|[ \t]+)"
    r"(?P<name>--[a-zA-Z][a-zA-Z0-9_-]{1,60}))\s*\Z"
)
_HEADING = re.compile(
    r"(?:^|(?:\r?\n){2})(?P<heading>(?P<alias>-?[A-Za-z])(?:\r?\n){2}"
    r"(?P<name>(?:--)?[a-zA-Z][a-zA-Z0-9_-]{1,60}))\s*\Z"
)
_NEWTOPIC = re.compile(r"^\s*(?:[-#>$\x60]|[^\n]{1,80}\s[¶#]\s*(?:\n|$))")


@dataclass(frozen=True)
class Heading:
    key: str
    span: dict
    names: frozenset[str]

    def matches(self, text):
        terms = re.findall(r"(?<![A-Za-z0-9_-])-{0,2}[A-Za-z][A-Za-z0-9_-]*", text)
        return bool(self.names.intersection(terms))

    def conflicts(self, statement, question, body):
        # Plain mode names may lack the punctuation of a command flag.
        # Do not give a different named subject this mode's description.
        first = re.match(r"[A-Za-z][A-Za-z0-9_]+", statement)
        if not first or first[0] in self.names:
            return False
        word = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(first[0])}(?![A-Za-z0-9_])")
        return bool(word.search(question) and not word.search(body))


def heading_for(key, entries, delivered, boundaries, *, inline=False, attribute=False, typed_option=False,
                signature=False):
    """Only a named option declaration can supply its own missing option name."""
    selected = entries[key]
    current = selected["citation"]
    if not boundaries or current.get("position_verified") is not True:
        return None
    version, artifact = current.get("source_version_id"), current.get("artifact_id")
    if not version or not artifact or _NEWTOPIC.match(current["quote"]):
        return None
    candidates = []
    for other, entry in entries.items():
        if key == other or entry["kind"] != "document" or other not in delivered:
            continue
        c = entry["citation"]
        if (
            c.get("position_verified") is not True
            or c.get("source_version_id") != version
            or c.get("artifact_id") != artifact
            or c.get("page") != current.get("page")
            or c.get("chunk_id") == current.get("chunk_id")
            or (version, artifact, c.get("end"), current.get("start")) not in boundaries
        ):
            continue
        candidates.append((other, entry))
    if len(candidates) != 1:
        return None
    other, entry = candidates[0]
    c = entry["citation"]
    source = c["quote"]
    pattern = _TYPED_OPTION if typed_option else _ATTRIBUTE if attribute else _HEADING
    if signature:
        pattern = _SIGNATURE
    match = pattern.search(source)
    if not match and inline:
        match = _INLINE.search(source)
    if not match or c["start"] + len(source) != c["end"] or c["start"] < 0:
        return None
    last = len(delivered[other]["citation"].get("passages", {}))
    span = passage_span(entry, delivered[other], last, last, grouped=True)
    if not span or match.start("heading") < span[0]:
        return None
    if signature:
        return _signature_title(other, match, c["start"])
    alias, name = match.groupdict().get("alias", ""), match["name"]
    if alias.startswith("-") != name.startswith("--"):
        return None
    names = frozenset([alias, name] if alias.startswith("-") else [name])

    return Heading(
        other,
        dict(
            quote=match["heading"],
            start=c["start"] + match.start("heading"),
            end=c["start"] + match.end("heading"),
        ),
        names,
    )


def antecedent(entry, delivered, number, witness):
    """Attach an antecedent as a distinct witness. It cannot license new markers."""
    if number <= 1 or not re.match(
        r"\s*(?:This|These|That|Such)\s+(?:is|are|was|were|will)\b", witness["quote"]
    ):
        return None
    span = passage_span(entry, delivered, number - 1, number - 1, grouped=True)
    c = entry["citation"]
    if not span or c["start"] + span[1] != witness["start"]:
        return None
    previous = c["quote"][slice(*span)].rstrip()
    paragraphs = _BREAK.split(previous)
    # An explicit example can sit between a definition and its reference.
    for i, para in enumerate(paragraphs):
        if re.fullmatch(r"Example(?: [a-z ]+)?:", para.strip(), re.I):
            if re.search(r"(?m)^[^\r\n]+ [¶#]\s*$", previous):
                return None
            paragraphs = paragraphs[:i]
            break
    if not paragraphs:
        # An illustrative block sometimes occupies one whole passage.
        # Only step over it if the complete two-passage range is verified.
        previous_span = passage_span(entry, delivered, number - 2, number - 1, grouped=True)
        if not previous_span:
            return None
        previous = c["quote"][previous_span[0] : span[0]].rstrip()
        span = previous_span
        paragraphs = _BREAK.split(previous)
    text = paragraphs[-1]
    if (
        not 12 <= len(text) <= MAX_SELECTION
        or not text.endswith((".", "。"))
        or re.search(r"[$\x60{}¶#]|://|password|secret|token|credential|api_key", text, re.I)
    ):
        return None
    start = c["start"] + span[0] + previous.rindex(text)
    return dict(start=start, end=start + len(text), quote=text)


def exclusive_supported(statement, source):
    """Do not turn a sufficient condition into a necessary one."""
    exclusive = re.search(r"只有([^。]{1,75}?)才", statement)
    if not exclusive:
        return True
    terms = set(re.findall(r"[A-Za-z][A-Za-z0-9_]+", exclusive[1]))
    for sentence in re.split(r"[。;；]|\.(?:\s+|$)", source):
        if not re.search(r"\bonly (?:when|if|for|on|with)\b|只有.+才", sentence, re.I):
            continue
        if terms <= set(re.findall(r"[A-Za-z][A-Za-z0-9_]+", sentence)):
            return True
    return False


# A typed attribute heading must terminate the preceding passage. A mere
# identifier or a mention inside an example does not establish ownership.
_ATTRIBUTE = re.compile(
    r"(?:^|(?:\r?\n){2})(?P<heading>(?:[A-Za-z][A-Za-z0-9_]*\.(?:\r?\n){2})?"
    r"(?P<name>[a-z][a-z0-9]*(?:_[a-z0-9]+)+)(?:[ \t]+|(?:\r?\n){2})[¶#])\s*\Z"
)
_TYPED_OPTION = re.compile(
    r"(?:^|(?:\r?\n){2})(?P<heading>(?P<name>[a-z][a-z0-9]*(?:_[a-z0-9]+)+)"
    r"\s+\(\s*(?:integer|real|string|boolean|enum|float)\s*\)\s+#)\s*\Z"
)
_TYPED = re.compile(r"^(?:A|An) (?:number|boolean|integer|string|float)\.")
_UNITS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}
_ZH = {"秒": 1, "分钟": 60, "小时": 3600, "天": 86400}


def _duration(statement, body):
    """Accept a second representation only with an explicit, exact equivalence."""
    pair = re.search(
        r"\bin (seconds|minutes|hours|days)\b[^.]{0,90}\. By default, this option is set to "
        r"(\d{1,8})\s*, which is (\d{1,8}) (seconds?|minutes?|hours?|days?)\.",
        " ".join(body.split()),
    )
    if not pair:
        return None
    first = int(pair[2]) * _UNITS[pair[1][:-1]]
    second = int(pair[3]) * _UNITS[pair[4].removesuffix("s")]
    if first != second or len(re.findall(r"\bdefault\b", body, re.I)) != 1:
        return None
    amounts = re.findall(r"(\d{1,8})\s*(秒|分钟|小时|天)", statement)
    if not amounts or any(int(n) * _ZH[unit] != first for n, unit in amounts):
        return None
    unit = {"seconds": "s", "minutes": "min", "hours": "h", "days": "d"}[pair[1]]
    return pair[2], unit


_SIGNATURE = re.compile(
    r"(?:^|(?:\r?\n){2})(?P<heading>"
    r"(?P<method>[a-z][a-z0-9_]{1,48})\(\)"
    r"|(?:(?P<alias>-[a-zA-Z]) (?P<choices>\{[a-z][a-z0-9_|-]{1,80}\})(?:\r?\n){2})?"
    r"(?P<flag>--[a-z][a-z0-9_-]{1,48})=(?P<values>\{[a-z][a-z0-9_|-]{1,80}\})"
    r")\s*\Z"
)


def _signature_title(key, match, offset):
    name = match["method"] or match["flag"]
    if re.search(r"password|credential|secret|token|private|api_key", name, re.I):
        return None
    if match["choices"] and match["values"] != match["choices"]:
        return None
    start = offset + match.start("heading")
    span = dict(quote=match["heading"], start=start, end=start + len(match["heading"]))
    return Heading(key, span, frozenset([name]))


def _signature_body(title, statement, body):
    """Only attach a signature to its own first paragraph and explicit enum default."""
    name = next(iter(title.names))
    if re.search(r"(?i)\b(?:example|unless|except)\b|[{}#¶]|://", body):
        return False
    if name.startswith("--"):
        choices = title.span["quote"].split("={")[-1].rstrip("}").split("|")
        defaults = re.findall(r"\b([a-z][a-z0-9_-]*)\s*\((?:the )?default\)", body)
        if len(defaults) != 1 or defaults[0] not in choices or len(set(choices)) < 2:
            return False
        if not all(re.search(rf"\b{re.escape(word)}\b", body) for word in choices):
            return False
        if re.search(r"\b(?:if|not|never|example)\b|--[a-z]", body, re.I):
            return False
        option, value = re.escape(name), re.escape(defaults[0])
        return bool(re.fullmatch(
            rf"(?:省略\s*{option}\s*时(?:采用|使用|取)|{option}\s*默认(?:值)?(?:为|是|采用)?)"
            rf"\s*{value}(?:\s*模式)?(?:，即默认值)?。?", statement,
        ))
    return (
        name + "()" in statement
        and bool(re.match(r"^(?:Returns?|Gets?|Sets?|Creates?|Lists?|Checks?) ", body))
        and not re.search(r"默认|缺省|必须|唯一|始终|只有|[0-9]", statement)
    )


def declaration(key, number, statement, question, entries, delivered, boundaries, *, options=False,
                clauses=False, signatures=False):
    """Pair a proven heading with just its first paragraph, excluding the next topic."""
    entry = entries[key]
    c = entry["citation"]
    packet = delivered.get(key, {})
    if c.get("position_verified") is not True:
        return None
    selection = passage_span(entry, packet, number, number, grouped=True)
    if not selection:
        return None
    start, end = selection
    body = _BREAK.split(c["quote"][start:end], maxsplit=1)[0].rstrip()
    if not body.endswith((".", "。")) or _NEWTOPIC.match(body) or len(body) < 12:
        return None
    typed = bool(_TYPED.match(body))
    if signatures and not typed:
        if number == 1:
            signature = heading_for(key, entries, delivered, boundaries, signature=True)
        else:
            before = passage_span(entry, packet, number - 1, number - 1, grouped=True)
            if not before or before[1] != start:
                return None
            match = _SIGNATURE.search(c["quote"][before[0]:start])
            signature = _signature_title(key, match, c["start"] + before[0]) if match else None
        if signature and signature.matches(question) and signature.matches(statement):
            return (signature, body, None) if _signature_body(signature, statement, body) else None
    described = (
        options and not typed and re.match(r"^(?:Specifies|Sets|Determines|Controls|Defines) ", body)
        and not re.search(r"缺省|[0-9]|[=<>]", statement)
        and (clauses or "默认" not in statement)
    )
    if number == 1:
        title = heading_for(key, entries, delivered, boundaries, attribute=typed, inline=not typed)
        if described and not title:
            title = heading_for(key, entries, delivered, boundaries, typed_option=True)
    else:
        before = passage_span(entry, packet, number - 1, number - 1, grouped=True)
        if not before or before[1] != start:
            return None
        previous = c["quote"][before[0] : start]
        match = (
            _ATTRIBUTE.search(previous)
            if typed
            else _HEADING.search(previous) or _INLINE.search(previous)
        )
        if described and not match:
            match = _TYPED_OPTION.search(previous)
        if not match:
            return None
        names = {match["name"]}
        if not typed and match.re != _TYPED_OPTION:
            if not match["alias"].startswith("-") or not match["name"].startswith("--"):
                return None
            names.add(match["alias"])
        offset = c["start"] + before[0] + match.start("heading")
        title = Heading(
            key,
            dict(quote=match["heading"], start=offset, end=offset + len(match["heading"])),
            frozenset(names),
        )
    if not title or not title.matches(question):
        return None
    if clauses and described and ("该参数" in statement or "默认" in statement):
        if len(title.names) != 1 or not manual_clauses.typed_context(
            statement, question, body, next(iter(title.names))
        ):
            return None
    elif not title.matches(statement):
        return None
    if title.conflicts(statement, question, body):
        return None
    if described and any(
        re.search(r"password|credential|secret|token|private|api_key", name, re.I)
        for name in title.names
    ):
        return None
    duration = None
    if typed:
        name = next(iter(title.names))
        if re.search(r"password|credential|secret|token|private|api_key", name, re.I):
            return None
        if body.startswith("A boolean."):
            states = re.findall(
                rf"(?<![A-Za-z0-9_]){re.escape(name)}\s*=\s*(True|False)(?![A-Za-z0-9_])", statement
            )
            conditions = re.findall(
                r"\bIf this option is set to (True|False)\s*,", " ".join(body.split())
            )
            if len(states) != 1 or states != conditions:
                return None
        elif "默认" not in statement or not (duration := _duration(statement, body)):
            return None
    return title, body, duration
