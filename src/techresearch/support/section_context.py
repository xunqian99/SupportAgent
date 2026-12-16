"""Locate context without treating adjacent text as evidence for unrelated values."""

import ast
import re
from dataclasses import dataclass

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


def heading_for(key, entries, delivered, boundaries, *, inline=False):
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
    match = _HEADING.search(source)
    if not match and inline:
        match = _INLINE.search(source)
    if not match or c["start"] + len(source) != c["end"] or c["start"] < 0:
        return None
    last = len(delivered[other]["citation"].get("passages", {}))
    span = passage_span(entry, delivered[other], last, last, grouped=True)
    if not span or match.start("heading") < span[0]:
        return None
    alias, name = match["alias"], match["name"]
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
