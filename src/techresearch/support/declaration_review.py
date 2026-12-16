"""Second-chance review restricted to a selected declaration and its own body."""

import re

from .document_windows import _quote, _verified
from .reviewed_claims import unsafe

_DECLARATION = re.compile(
    r"(?m)^(?P<name>[a-zA-Z][a-zA-Z0-9_]{1,70})[ \t]*(?:¶|\s*\([^()]{0,160}\)\s*\[source\]\s*#)"
)
_QUALIFIED = re.compile(r"(?<![\w.])(?:[a-zA-Z]\w*\.)+([a-zA-Z]\w+)(?=\s*\()", re.ASCII)
_BOUND_TIME = re.compile(
    r"(?i)\bDefault:\s*(\d+(?:\.\d+)?)\.\s+"
    r"(?:the\s+)?(?:\w+[ \t]+){0,8}(?:in|of)\s+(milliseconds?|seconds?|minutes?|hours?|days?)\b"
)
_WORD = re.compile(r"(?<![a-zA-Z0-9_])[a-zA-Z][a-zA-Z0-9_]{1,70}(?![a-zA-Z0-9_])")
_TYPE = re.compile(r"(?:Optional|List|list)\[(?:(?:List|list)\[)?[\w.]{1,75}\]\]?", re.ASCII)


def _normalize(statement, source, name, question):
    """Remove an unneeded qualifier, never invent a new subject or change a number."""
    for method in _QUALIFIED.finditer(statement):
        if method[0] not in source:
            if method[0] not in question or method[1] != name:
                return None
            statement = statement.replace(method[0], name)
    if "[" in statement or "]" in statement:
        compact = re.sub(r"\s+", "", source)
        types = _TYPE.findall(statement)
        if not types or any("Returntype" + t not in compact for t in types):
            return None
        other = _TYPE.sub("", statement)
        if "[" in other or "]" in other:
            return None
    words = {s.lower() for s in _WORD.findall(source)}
    for token in _WORD.findall(statement):
        if token.lower() not in words:
            if token != "None" or "Optional" not in source:
                return None
    if re.search(r"\bif\b", source, re.I) and not re.search(
        r"\b(?:only|not|unless|except|otherwise|never)\b", source, re.I
    ):
        statement = re.sub(r"仅在([^，。；]{2,32})时才", r"在\1时会", statement)
    return statement.rstrip(" 。")


_TIME_DECLARATION = re.compile(
    r"(?i)\A[a-z][a-z0-9_]{1,70}[ \t]*¶\s+"
    r"(?:Added in version [0-9.]+\s+)?Default:\s*(?P<value>\d{1,8}(?:\.\d{1,6})?)\.?\s+"
    r"(?:the\s+)?(?:default\s+)?(?:time|timeout|delay|period|duration|interval|limit|wait time)"
    r"\s+in\s+(?P<unit>milliseconds?|seconds?|minutes?|hours?|days?)\b"
)


def _time_source(anchor, statement, name, question):
    """Attach a separated unit only to the unqualified default it defines."""
    match = _TIME_DECLARATION.match(anchor)
    if not match or len(re.findall(r"(?i)\bDefault:", anchor)) != 1:
        return None
    requested = {s for s in _WORD.findall(question) if "_" in s}
    if name not in _WORD.findall(statement) and requested != {name}:
        return None
    if re.search(r"\b(?:only if|except|unless|example)\b", anchor, re.I):
        return None
    # Only the comparison representation changes. Spans retain the exact source.
    end = match.end("value")
    return anchor[:end] + " " + match["unit"] + ".\n\n" + anchor[end:].lstrip(". \n\r")


def recover(item, entries, sent, brief, question, *, metrics=False):
    """Walk only a contiguous run of at most two original, verified passages."""
    parts = item if isinstance(item, tuple) else (item,)
    if not all(
        isinstance(p, list)
        and len(p) == 3
        and isinstance(p[0], str)
        and type(p[1]) is int
        and isinstance(p[2], str)
        for p in parts
    ):
        return None
    key, n, claim = parts[0]
    if not isinstance(brief, dict) or len(claim) > 150 or unsafe(claim):
        return None
    if any(p[:2] != [key, n + i] for i, p in enumerate(parts)):
        return None
    facts = [f for f in brief.get("facts", [])[:6] if isinstance(f, str) and f"[{key}.{n}]" in f]
    if not facts:
        return None
    entry = entries.get(key)
    bounds = [_verified(entry, sent.get(key), p[1]) for p in parts]
    if not all(bounds):
        return None
    c = entry["citation"]
    text = c["quote"]
    terms = set(_WORD.findall(question))
    if (
        len(bounds) == 1
        and text[slice(*bounds[0])].rstrip().endswith("Return type")
        and (following := _verified(entry, sent.get(key), n + 1))
        and not _DECLARATION.match(text, following[0], following[1])
    ):
        bounds.append(following)
    elif n > 1 and len(bounds) == 1 and (previous := _verified(entry, sent.get(key), n - 1)):
        bounds.insert(0, previous)
    start, stop = bounds[0][0], bounds[-1][1]
    declarations = list(_DECLARATION.finditer(text, start, stop))
    selected = []
    for i, m in enumerate(declarations):
        name = m["name"]
        if name not in terms or not any(name in _WORD.findall(f) for f in facts):
            continue
        end = declarations[i + 1].start() if i + 1 < len(declarations) else stop
        if end <= bounds[-1][0] or m.start() >= bounds[-1][1]:
            continue
        anchor = text[m.start() : end]
        timed = _time_source(anchor, claim, name, question) if metrics else None
        types = _TYPE.findall(claim)
        if not timed and name not in _WORD.findall(claim) and not (
            (len(parts) == 2 or types) and set(_WORD.findall(claim)) & set(_WORD.findall(anchor))
        ):
            continue
        if types and "Return type" not in anchor:
            continue
        if len(bounds) == 2 and len(parts) == 1 and m.start() < bounds[1][0] and n > 1:
            if m.end() < bounds[1][0] and not re.search(
                r"\[source\]\s*#\s*$", text[m.start() : bounds[1][0]]
            ):
                continue
        if statement := _normalize(claim, anchor, name, question):
            spans = [
                _quote(c, max(m.start(), a), min(b, end))
                for a, b in bounds
                if b > m.start() and a < end
            ]
            check = timed or _BOUND_TIME.sub(lambda m: f"Default: {m[1]} {m[2]}. " + m[0], anchor, count=1)
            # A qualified element and its short name may both appear in a type explanation.
            for declared in types:
                if leaf := re.search(r"\.([A-Z]\w*)\]+\Z", declared):
                    check += "\n" + leaf[1]
            selected.append(([key, n, statement], check, spans))
    return selected[0] if len(selected) == 1 else None
