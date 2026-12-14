"""Lossless passage labels for a single delivered document excerpt."""

import re

MAX_PASSAGE = 300
MAX_SELECTION = 2 * MAX_PASSAGE
_BREAK = re.compile(r"(?:\r?\n[ \t]*){2,}")
_BOUNDARIES = (
    re.compile(r"(?:[。！？]|[.!?](?=\s))\s*"),
    re.compile(r"\r?\n"),
    re.compile(r"\s+"),
)


def numbered_passages(text: str, *, grouped=False) -> dict[str, str]:
    """Group headings with their text. Never normalize whitespace or code points."""
    parts = {}
    start = 0
    long_form = grouped and len(text) > MAX_SELECTION
    size = MAX_SELECTION if long_form else MAX_PASSAGE
    while start < len(text):
        end = min(start + size, len(text))
        # Keep paragraph breaks with the preceding passage, including CRLF.
        if long_form:
            # Keep short lists and paragraphs together. Leave short excerpts
            # on their original boundaries so isolated facts remain selectable.
            stop = (
                len(text)
                if end == len(text)
                else max(
                    (
                        m.end()
                        for m in _BREAK.finditer(text, start, end)
                        if m.end() - start >= MAX_PASSAGE
                    ),
                    default=None,
                )
            )
        else:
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


def numbered_entry(entry: dict, titles=None, *, grouped=False) -> dict:
    """Send one copy of the text. Full source coordinates stay in the server catalog."""
    source = entry["citation"]
    citation = {
        field: source[field]
        for field in ("source_version_id", "title", "uri", "page")
        if source.get(field) is not None
    }
    if titles and not citation.get("title"):
        identity = (
            entry.get("observation_id"),
            source.get("source_version_id"),
            source.get("chunk_id"),
        )
        title = titles.get(identity)
        if title:
            citation["title"] = title
    parts = numbered_passages(source["quote"], grouped=grouped)
    if titles is not None:
        parts = {f"{entry['id']}.{key}": value for key, value in parts.items()}
    citation["passages"] = parts
    return {**entry, "citation": citation}


def retrieval_titles(observations):
    """Display metadata for an exact hit only. Conflicting labels are not used."""
    titles = {}
    for row in observations:
        if row.get("kind") != "retrieval":
            continue
        for hit in row.get("hits", []):
            if not isinstance(hit, dict) or not isinstance(hit.get("title"), str):
                continue
            citation = hit.get("citation")
            if not isinstance(citation, dict):
                continue
            title = " ".join(hit["title"].split())[:120]
            key = (
                row.get("observation_id"),
                citation.get("source_version_id"),
                citation.get("chunk_id"),
            )
            if title and all(type(value) is str and value for value in key):
                if titles.setdefault(key, title) != title:
                    titles[key] = None
    return titles


def passage_span(
    entry: dict, delivered: dict, first: int, last: int, *, grouped=False
) -> tuple[int, int] | None:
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
    expected = numbered_passages(citation["quote"], grouped=grouped)
    if parts != expected:
        if parts != {f"{entry['id']}.{key}": v for key, v in expected.items()}:
            return None
        parts = expected
    start = sum(len(parts[str(n)]) for n in range(1, first))
    end = start + sum(len(parts[str(n)]) for n in range(first, last + 1))
    if end - start > MAX_SELECTION or len(citation["quote"][start:end].strip()) < 4:
        return None
    return start, end
