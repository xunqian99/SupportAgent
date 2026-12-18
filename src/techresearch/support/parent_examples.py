"""Match compact technical examples without changing source text or citation offsets."""

import re

_INT = r"-?[ \t]*\d+"
_ARRAY = rf"\[\s*{_INT}(?:\s*,\s*{_INT})*\s*\]"
_OPERATOR = r"\$[a-zA-Z_][a-zA-Z_0-9]*"
_ROW = re.compile(
    rf"\{{\s*(?P<op>{_OPERATOR})\s*:\s*\[\s*(?P<input>{_ARRAY})\s*,"
    rf"\s*(?P<args>{_INT}(?:\s*,\s*{_INT})*)\s*\]\s*\}}\s*(?P<output>{_ARRAY})"
)
_OUTPUT = re.compile(rf"(?:返回|得到|输出|结果|returns?\b)[\s的数组为是:：]*(?P<output>{_ARRAY})$", re.I)
_INDEX = re.compile(r"^(?:示例|Example)\s*(\d+)\s+")
_SECTION = re.compile(r"(?m)^(?:示例|Example)[ \t]*(\d+)[ \t]*\r?$")
_NAME = re.compile(r"\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+\b", re.ASCII)
_CHOICE = re.compile(r"""(?<![\w.])([a-zA-Z_]\w*)\s*=\s*['"‘“]([a-zA-Z_]\w*)['"’”]""", re.ASCII)
_ENTRY = re.compile(r"""^['"‘“]?([a-zA-Z_]\w*)['"’”]?[ \t]*[:：][ \t]+""", re.ASCII | re.M)
_ENUM = re.compile(r"(?m)^([a-zA-Z_]\w*)[ \t]+\{([^{}\n]+)\}(?:,\s*default [^\n]+)?[ \t]*$", re.ASCII)


def _compact(value):
    return "".join(value.split())


def is_array_result(text, source):
    return bool(_OUTPUT.search(text) and re.search(_OPERATOR, source))


def ordered_match(text, source, question):
    """Return None outside tabular operator examples. Require a single matching row."""
    result = _OUTPUT.search(text)
    if not result or not re.search(_OPERATOR, source):
        return None
    operators = set(re.findall(_OPERATOR, question))
    before = text[:result.start()]
    given = re.findall(_ARRAY, question)
    inputs = re.findall(_ARRAY, before) or given
    if (len(operators) != 1 or len(inputs) > 1 or set(re.findall(_OPERATOR, text)) - operators
            or (given and _compact(inputs[0]) not in map(_compact, given))
            or re.search(r"\d\s*[-+.*/]\s*\d|[−－–—+]|-\s*-", before)):
        return False
    before = re.sub(r"-[ \t]+(?=\d)", "-", before)
    args = re.findall(r"(?<![\w.])-?\d+(?![\w.])", re.sub(_ARRAY, "", before), re.ASCII)
    if not args or len(args) != len(re.findall(r"\d+", re.sub(_ARRAY, "", before))):
        return False
    rows = [m for m in _ROW.finditer(source) if m["op"] in operators
            and (not inputs or _compact(m["input"]) == _compact(inputs[0]))
            and _compact(m["args"]) == ",".join(args)]
    return len(rows) == 1 and _compact(rows[0]["output"]) == _compact(result["output"])


def numbered_example(text, source):
    """An example number must identify the section containing the requested name."""
    label = _INDEX.match(text)
    if not label or not _NAME.search(text):
        return None
    headings = list(_SECTION.finditer(source))
    for i, h in enumerate(headings):
        if h[1] == label[1] and sum(x[1] == h[1] for x in headings) == 1:
            body = source[h.end():headings[i + 1].start() if i + 1 < len(headings) else None]
            if set(_NAME.findall(text)) <= set(_NAME.findall(body)):
                return text[label.end():]
    return ""


def enum_default(text, source):
    """Match a quoted default to the literal on its own parameter declaration."""
    request = re.search(r"""(\w+)\s*默认为\s*['"‘“](\w+)['"’”]""", text, re.ASCII)
    headings = list(_ENUM.finditer(source))
    if request and len(headings) == 1 and headings[0][1] == request[1]:
        value = re.search(r"""default ['"‘“](\w+)['"’”]""", headings[0][0], re.ASCII)
        if value:
            return request[2] == value[1] and not source[:headings[0].start()].strip()
    return None


def implicit_default(text, source):
    return bool(_CHOICE.search(text) and "默认" in text and re.match(r"By default,", source.strip(), re.I)
                and _CHOICE.search(text)[1] not in source)


def enum_entry(text, source):
    choice = _CHOICE.search(text)
    rows = _ENTRY.findall(source.lstrip())
    if choice and rows and _ENTRY.match(source.lstrip()):
        return choice[1] if rows.count(choice[2]) == 1 and len(_CHOICE.findall(text)) == 1 else ""


def enum_origin(text, earlier, name):
    """Walk contiguous rows back to their own declaration, stopping at a section break."""
    key = _CHOICE.search(text)[2]
    seen_intro = False
    for passage in earlier:
        heading = list(_ENUM.finditer(passage.text))
        if heading:
            last = heading[-1]
            if last[1] == name and key in re.findall(r"[a-zA-Z_]\w*", last[2], re.ASCII):
                return passage
            return None
        for line in reversed(passage.text.strip().split("\n\n")):
            if seen_intro:
                return None
            if _ENTRY.match(line):
                continue
            if line.endswith((":", "：", ".")) and "\n" not in line and "_" not in line:
                seen_intro = True
            else:
                return None
    return None


def optional_flag(text, source):
    """Only the exact flag, with its own optional sign and argument, may select a quote."""
    aliases = re.findall(r"(--[a-zA-Z][\w-]*)=(\w+)", text, re.ASCII)
    headings = re.findall(r"(--[a-zA-Z][\w-]*)=\[-\][ \t]*(\w+)", source, re.ASCII)
    return (len(aliases) == 1 and aliases == headings
            and set(re.findall(r"(?<!-)-[a-zA-Z]\b", text, re.ASCII))
            <= set(re.findall(r"(?<!-)-[a-zA-Z](?=\s+\[-\])", source, re.ASCII)))
