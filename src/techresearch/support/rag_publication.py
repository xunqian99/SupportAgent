"""Evidence binding for v3 document answers. No retrieval or model calls."""

import re
from dataclasses import dataclass

from .grounded_answer import MAX_RECORDS, _displayable, _markers
from .rag_answer import (
    _LITERAL,
    _MODALITY,
    _NAME,
    RagAnswer,
    _technical_text,
    passage_quotes,
)

# Short method names are supported only by actual call syntax. Qualified
# names, command options and text in code spans remain case-sensitive.
_METHOD = re.compile(r"\.([A-Za-z_]\w*)\s*\(", re.ASCII)
_SIGNATURE = re.compile(r"(?:^|\n)([A-Za-z_]\w*\(\))\s*\Z", re.ASCII)
_WORD = re.compile(r"[A-Za-z0-9_]+")
_INLINE_HASH = re.compile(r"(?<=\s)#(?=\s)")
_QUOTED_NAME = re.compile(r"""["'“]([A-Za-z_][A-Za-z0-9_.-]*)["'”]""")
_REQUIRES = re.compile(r"必须|强制要求|需显式|一定要|(?:仍|还)?需(?:要)?(?:用|使用|指定|设置|传入|提供|配置)")
_NEGATED = re.compile(r"\b(?:must not|not required|do not need to)\b|无需|不必|不得|禁止", re.I)


@dataclass(frozen=True)
class Passage:
    key: str
    version: str
    span: dict
    header: dict | None
    title: str

    @property
    def text(self):
        return self.span["quote"]

    def receipts(self, with_heading=False):
        if with_heading and self.header:
            return [(self.key, self.header), (self.key, self.span)]
        return [(self.key, self.span)]


def _literal_support(statement, text):
    for value in _QUOTED_NAME.findall(statement):
        if not re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", text, re.ASCII):
            return False
    for match in _LITERAL.finditer(statement):
        value = next(part for part in match.groups() if part)
        if not re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", text, re.ASCII):
            return False
        if match[2] and not re.search(r"(?<!\w)" + re.escape(value) + r"\s*\(", text, re.ASCII):
            return False
    if _INLINE_HASH.search(statement) and "#" not in text:
        return False
    if _REQUIRES.search(statement):
        flags = {m for m in _markers(statement) if isinstance(m, str) and m.startswith("-")}
        sentences = re.split(r"(?<=[.!?。])\s+|。", text)
        if not any(flags <= _markers(sentence) and not _NEGATED.search(sentence)
                   and re.search(_MODALITY[-1][1], sentence, re.I) for sentence in sentences):
            return False
    return all(not re.search(word, statement) or re.search(pattern, text, re.I)
               for word, pattern in _MODALITY[:-1])


def _identifiers(text):
    return _markers(text) | _markers(_technical_text(text)) | set(_METHOD.findall(text))


def _names_supported(statement, text, title):
    # Fold ordinary acronyms only as complete words. A title cannot supply
    # a state value, a flag, an identifier or the measured quantity.
    words = {w.casefold() for w in _WORD.findall(text)}
    title_words = {w.casefold() for w in _WORD.findall(title)}
    for name in _NAME.findall(statement):
        if name.casefold() not in words and (name.isupper() or name.casefold() not in title_words):
            return False
    return True


def _independent(statement, required, passage):
    missing = required - _identifiers(passage.text)
    if (not missing and _names_supported(statement, passage.text, passage.title)
            and _literal_support(statement, _technical_text(passage.text))):
        return passage.receipts()
    if passage.header:
        title = passage.header["quote"]
        names = {m for m in _markers(title) if isinstance(m, str) and m.isidentifier()}
        # Headings can identify a field or a function, never supply a default,
        # an obligation or a number.
        definition = _technical_text(passage.text)
        if _SIGNATURE.fullmatch(title):
            definition += "\n" + title
        if (missing <= names and _names_supported(statement, passage.text + "\n" + title, passage.title)
                and _literal_support(statement, definition)):
            return passage.receipts(with_heading=True)
    return []


def _joint(statement, required, primary, extra):
    """Two passages can complete an interface description via a common subject.

    A numeric claim, explicit literal or obligation needs its own direct
    passage. Never pool fragments to obtain a missing value or unit.
    """
    if not primary.version or primary.version != extra.version:
        return False
    if any(not isinstance(m, str) or not m.isidentifier() for m in required):
        return False
    if _REQUIRES.search(statement) or any(re.search(word, statement) for word, _ in _MODALITY):
        return False
    a, b = _identifiers(primary.text), _identifiers(extra.text)
    if not required <= a | b or not required.intersection(a, b):
        return False
    body = primary.text + "\n" + extra.text
    return _names_supported(statement, body, "") and _literal_support(statement, body)


class DocumentAnswer(RagAnswer):
    _tail = None

    def _publish(self, text):
        # Stream the first records immediately. At the cap retain one
        # candidate so late primary evidence can replace secondary detail.
        if len(self.emitted) < MAX_RECORDS - 1:
            return super()._publish(text)
        if self._tail == text:
            return None
        if self._tail is not None:
            def rank(line):
                return min((int(key[1:]) for key, _ in self.witnesses.get(line, ())), default=float("inf"))

            self._reject()
            if rank(self._tail) <= rank(text):
                self.witnesses.pop(text, None)
                return None
            self.witnesses.pop(self._tail, None)
        self._tail = text
        return None

    def _flush_records(self):
        if self._tail is not None:
            tail, self._tail = self._tail, None
            return super()._publish(tail)
        return None

    def _references(self, items, statement):
        # Only the display check sees the placeholder. The original text and
        # source coordinates are used for all evidence checks and output.
        if not _displayable(_INLINE_HASH.sub("＃", statement)):
            return None
        passages = []
        for key, number, _ in items:
            entry = self.entries.get(key)
            if not entry or entry.get("kind") != "document":
                return None
            bound = passage_quotes(entry, self.delivered.get(key, {}), number)
            if not bound:
                return None
            span, header, title = bound
            c = entry["citation"]
            # A section may split at the line break after a standalone method
            # signature. Only this immediate, delivered label may supply the name.
            start = span["start"] - c["start"]
            previous = _SIGNATURE.search(c["quote"], 0, start)
            if (previous and previous[1] in statement
                    and not _SIGNATURE.fullmatch(span["quote"].splitlines()[0])):
                header = {"quote": previous[1], "start": c["start"] + previous.start(1),
                          "end": c["start"] + previous.end(1)}
            passages.append(Passage(key, c["source_version_id"], span, header, title))

        required = _markers(statement)
        primary = passages[0]
        proof = _independent(statement, required, primary)
        if len(passages) == 1:
            return proof
        extra = passages[1]
        if proof:
            # Valid but redundant context must not veto a direct citation.
            supplementary = _independent(statement, required, extra)
            return proof + [receipt for receipt in supplementary if receipt not in proof]
        if _joint(statement, required, primary, extra):
            return primary.receipts() + extra.receipts()
        return None
