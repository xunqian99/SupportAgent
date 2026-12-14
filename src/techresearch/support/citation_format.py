"""Finite citation spellings shared by validation and historical masking."""

import re

_GROUP = r"[DO][0-9]+(?:\s*,\s*[DO][0-9]+)*"
REFERENCE = re.compile(rf"\[({_GROUP})\]|〈({_GROUP})〉|【({_GROUP})】|［({_GROUP})］")


def _identity(match):
    return next(group for group in match.groups() if group is not None)


def reference_spans(text):
    """Each member shares its complete bracket group's original text range."""
    return [(name.strip(), match.start(), match.end()) for match in REFERENCE.finditer(text)
            for name in _identity(match).split(",")]


def reference_ids(text):
    return list(dict.fromkeys(name for name, _, _ in reference_spans(text)))


def checked_quotes(citation, spans):
    """Return unique, verifiable half-open ranges in the original parsed text."""
    text, base = citation.get("quote"), citation.get("start")
    if (citation.get("kind") == "runtime" or not isinstance(text, str)
            or type(base) is not int or base < 0 or not isinstance(spans, list)):
        return []
    checked = []
    for span in spans:
        if not isinstance(span, dict):
            continue
        start, end = span.get("start"), span.get("end")
        if type(start) is not int or type(end) is not int or not base <= start < end <= base + len(text):
            continue
        quote = text[start - base:end - base]
        item = {"quote": quote, "start": start, "end": end}
        if span.get("quote") == quote and item not in checked:
            checked.append(item)
    return checked


def mask_historical_references_v4(text):
    """Read old prompt receipts with their original finite bracket encoding."""
    def replacement(match):
        kinds = {name.strip()[0] for name in _identity(match).split(",")}
        return "〈历史资料引用〉" if kinds == {"D"} else "〈历史采样引用〉" if kinds == {"O"} else "〈历史证据引用〉"

    return REFERENCE.sub(replacement, text)


def mask_historical_references(text):
    # History is not a citation parser: even malformed standalone labels must
    # not acquire a new turn's meaning. Keep code identifiers and UUIDs intact.
    text = mask_historical_references_v4(text)
    return re.sub(r"(?<![A-Za-z0-9_])([DO])[0-9]+(?![A-Za-z0-9_])",
                  lambda match: "〈历史资料引用〉" if match[1] == "D" else "〈历史采样引用〉", text)
