"""Lossless passage labels for a single delivered document excerpt."""

import re

MAX_PASSAGE = 300
_BREAK = re.compile(r"(?:\r?\n[ \t]*){2,}")
_BOUNDARIES = (
    re.compile(r"(?:[。！？]|[.!?](?=\s))\s*"),
    re.compile(r"\r?\n"),
    re.compile(r"\s+"),
)


def numbered_passages(text: str) -> dict[str, str]:
    """Group headings with their text. Never normalize whitespace or code points."""
    parts = {}
    start = 0
    while start < len(text):
        end = min(start + MAX_PASSAGE, len(text))
        # Keep paragraph breaks with the preceding passage, including CRLF.
        stop = next(
            (m.end() for m in _BREAK.finditer(text, start, end) if m.end() - start >= 60), None
        )
        if stop is None and end < len(text):
            for pattern in _BOUNDARIES:
                stop = max(
                    (m.end() for m in pattern.finditer(text, start, end) if m.end() - start >= 100),
                    default=None,
                )
                if stop:
                    break
        end = stop or end
        parts[str(len(parts) + 1)] = text[start:end]
        start = end
    return parts


def numbered_entry(entry: dict) -> dict:
    """Send one copy of the text. Full source coordinates stay in the server catalog."""
    source = entry["citation"]
    citation = {
        field: source[field]
        for field in ("source_version_id", "title", "uri", "page")
        if source.get(field) is not None
    }
    citation["passages"] = numbered_passages(source["quote"])
    return {**entry, "citation": citation}


def passage_span(entry: dict, delivered: dict, first: int, last: int) -> tuple[int, int] | None:
    """Bind a one- or two-passage range to the actual prompt and version."""
    if type(first) is not int or type(last) is not int or not 1 <= first <= last <= first + 1:
        return None
    if any(entry.get(k) != delivered.get(k) for k in ("id", "observation_id", "kind")):
        return None
    citation = entry["citation"]
    sent = delivered.get("citation") or {}
    if sent.get("source_version_id") != citation.get("source_version_id"):
        return None
    parts = sent.get("passages")
    if not isinstance(parts, dict) or last > len(parts):
        return None
    # Object key order may differ after checkpoint serialization. Verify each
    # boundary as well as the whole excerpt before using any selected text.
    if parts != numbered_passages(citation["quote"]):
        return None
    start = sum(len(parts[str(n)]) for n in range(1, first))
    end = start + sum(len(parts[str(n)]) for n in range(first, last + 1))
    if len(citation["quote"][start:end].strip()) < 4:
        return None
    return start, end
