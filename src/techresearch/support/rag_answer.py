"""Publication for the single-pass document graph. No query or product-specific rules."""

import json
import re

from .grounded_answer import (
    MAX_RECORDS,
    GroundedAnswer,
    _displayable,
    _line_selection,
    _markers,
)
from .passages import passage_span
from .rag_policy import _CREDENTIAL

# Markup, option syntax and identifiers are literal. Ordinary translated
# prose is not a bag of mandatory English keywords.
_HEADING = re.compile(r"(?m)^(?:#{1,6} +[^\n]{1,120}|[^\n]{1,120} [¶#])[ \t]*$")
_NAME = re.compile(r"\b[A-Z][A-Za-z0-9]+\b", re.ASCII)
_LITERAL = re.compile(
    r"\x60([^\x60\n]+)\x60|([a-zA-Z_][\w.]*)\(\)|"
    r"(?<![\w/])(/[\w./-]+)|\b([a-zA-Z]\w*(?:-[a-zA-Z]\w*)+)\b|"
    r"(\d+(?:\.\d+)?\s*[%％])|(--?[\w-]+=[\w.-]+)", re.ASCII,
)
_MODALITY = (
    ("唯一", r"\bonly\b|\bunique\b|唯一"),
    ("默认", r"default|默认|unless specified"),
    ("必须|强制要求|需显式|一定要", r"\bmust\b|\brequired?\b|\bhave to\b|必须|强制|务必|显式指定"),
)


def _technical_text(text):
    # PDF/HTML extraction can split a qualified identifier at the dot.
    return re.sub(r"(?<=[a-zA-Z0-9_]\.)\s*\n\s*(?=[a-zA-Z_])", "", text)


def _supports(statement, excerpt, title, heading):
    body = _technical_text(excerpt)
    missing = _markers(statement) - _markers(body) - _markers(excerpt)
    # An explicit heading can name its definition. Never borrow a value,
    # version, unit or modality from a title or a different paragraph.
    names = {x for x in _markers(heading) if isinstance(x, str) and x.isidentifier()}
    if missing - names:
        return False
    for match in _LITERAL.finditer(statement):
        literal = next(value for value in match.groups() if value)
        if not re.search(r"(?<!\w)" + re.escape(literal) + r"(?!\w)", body, re.ASCII):
            return False
    if any(re.search(word, statement) and not re.search(pattern, body, re.I) for word, pattern in _MODALITY):
        return False
    labels = {s.casefold() for s in re.findall(r"[A-Za-z0-9_]+", f"{body} {title} {heading}")}
    for name in _NAME.findall(statement):
        if name.casefold() not in labels or (name.isupper() and name not in body and name not in heading):
            return False
    return True


def passage_quotes(entry, sent, number):
    """Bind the requested passage and the closest permitted heading to the raw document."""
    span = passage_span(entry, sent, number, number)
    if not span:
        return None
    citation = entry["citation"]
    quote, start = citation["quote"], citation.get("start")
    if type(start) is not int or start < 0 or citation.get("end") != start + len(quote):
        return None
    a, b = span
    excerpt = quote[a:b]
    title = sent["citation"].get("title", "")

    def original(left, right):
        return {"quote": quote[left:right], "start": start + left, "end": start + right}

    heading = next(reversed(list(_HEADING.finditer(quote, 0, a))), None)
    header = original(*heading.span()) if heading and not _HEADING.search(excerpt) else None
    return original(a, b), header, title


def witnesses(entry, sent, number, statement):
    if not (bound := passage_quotes(entry, sent, number)):
        return []
    body, heading, title = bound
    if _supports(statement, body["quote"], title, ""):
        return [body]
    if heading and _supports(statement, body["quote"], title, heading["quote"]):
        return [heading, body]
    return []


class RagAnswer(GroundedAnswer):
    """Reuse stream bounds, advice validation and citation receipts, with one fact path."""

    def _references(self, items, statement):
        if not _displayable(statement):
            return None
        spans = []
        for key, number, _ in items:
            entry = self.entries.get(key)
            if not entry or entry.get("kind") != "document":
                return None
            verified = witnesses(entry, self.delivered.get(key, {}), number, statement)
            if not verified:
                return None
            spans.extend((key, span) for span in verified)
        return spans

    def _fact(self, items, statement):
        spans = self._references(items, statement)
        if not spans:
            return None
        labels = "".join(f"[{key}]" for key in dict.fromkeys(k for k, _ in spans))
        text = f"{statement.rstrip('。')} {labels}。"
        self.witnesses.setdefault(text, spans)
        self.has_evidence = True
        return text

    def _accept(self, raw):
        line = raw.strip()
        if not line:
            return None
        if not self.terminal and line == "END":
            self.terminal = True
            return None
        if self.terminal or len(self.emitted) >= MAX_RECORDS:
            self._reject()
            return None
        item = _line_selection(line)
        if line.startswith("["):
            # Previously supported JSON triples must pass the same numbered checks.
            try:
                parts = json.loads(line)
            except (ValueError, RecursionError):
                parts = None
            if (isinstance(parts, list) and len(parts) == 3 and isinstance(parts[0], str)
                    and parts[0].startswith("D") and type(parts[1]) is int and isinstance(parts[2], str)):
                item = parts
        items = item if isinstance(item, tuple) else (item,)
        first = items[0]
        text = None
        if first and len(first) in (2, 3):
            key, statement = first[0], first[-1]
            if not self._private(statement) and not _CREDENTIAL.search(statement):
                if key in ("LIMIT", "CHECK"):
                    if key != "CHECK" or self.checks < 2:
                        text = self._render(first)
                elif len(first) == 3:
                    text = self._fact(items, statement)
        if not text:
            self._reject()
            return None
        if text in self.emitted:
            return None
        self.checks += int(first[0] == "CHECK")
        return self._publish(text)

    def _publish(self, text):
        prefix = "\n\n" if self.emitted else ""
        self.emitted.add(text)
        return prefix + text
