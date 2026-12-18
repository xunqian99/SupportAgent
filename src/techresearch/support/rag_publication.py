"""Versioned document evidence binding. No retrieval or model calls."""

import re
from dataclasses import dataclass
from fractions import Fraction

from .default_facts import check_default, parse_record
from .grounded_answer import _TIME, MAX_RECORDS, _displayable, _markers
from .passages import passage_span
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


def _plain_word(text, match):
    return (not text[:match.start()].endswith((".", "/", "\\", "-", "\x60", "_"))
            and not text[match.end():].lstrip().startswith(("=", "(", "/", "\\", "\x60"))
            and text[:match.start()].count("\x60") % 2 == 0)


def _literal_form(statement, text, *, prose_case=False):
    for value in _QUOTED_NAME.findall(statement):
        if not re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", text, re.ASCII):
            return False
    for match in _LITERAL.finditer(statement):
        value = next(part for part in match.groups() if part)
        pattern = re.escape(value)
        # Only unquoted compound words are subject to sentence capitalization.
        # Leave paths, code spans, option spellings and function names exact.
        if not re.search(r"(?<!\w)" + pattern + r"(?!\w)", text, re.ASCII):
            if not (prose_case and match[4] and value[1:].islower() and _plain_word(statement, match)
                    and all(word.isalpha() for word in value.split("-"))):
                return False
            folded = r"(?<!\w)(?i:" + value[0] + ")" + re.escape(value[1:]) + r"(?!\w)"
            if not any(_plain_word(text, m) for m in re.finditer(folded, text, re.ASCII)):
                return False
        if match[2] and not re.search(r"(?<!\w)" + re.escape(value) + r"\s*\(", text, re.ASCII):
            return False
    if _INLINE_HASH.search(statement) and "#" not in text:
        return False
    return True


def _literal_support(statement, text):
    if not _literal_form(statement, text):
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

        return self._proof(items, statement, passages)

    def _proof(self, items, statement, passages):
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


_MILLISECONDS = {"ms": 1, "s": 1000, "min": 60000, "h": 3600000, "d": 86400000}
_ANNOTATION = re.compile(r"(?<![\w.+-])(\d+(?:\.\d+)?)[ \t]*[(（]([^()（）\n\r]{1,48})[)）]", re.ASCII)


def _equivalent_duration(statement, primary):
    """A bare magnitude must have an immediately attached, exact duration."""
    required = _markers(statement)
    missing = required - _identifiers(primary.text)
    if len(missing) != 1:
        return []
    value = next(iter(missing))
    if not isinstance(value, tuple):
        return []
    amount, unit = value
    for match in _ANNOTATION.finditer(primary.text):
        note = match[2].strip()
        if not _TIME.fullmatch(note) or not Fraction(amount) or Fraction(match[1]) != Fraction(amount):
            continue
        equivalent, = _markers(note)
        number, scale = equivalent
        if Fraction(amount) * _MILLISECONDS[unit] != Fraction(number) * _MILLISECONDS[scale]:
            continue
        # A different quantity in a neighboring clause cannot complete a pair.
        if any(isinstance(item, tuple) and item not in (value, equivalent) for item in required):
            continue
        clause = re.split(r"(?<=[.!?])\s+|[;。！？；]|\n\s*\n", primary.text[:match.start()])[-1] + match[0]
        if (required - {value} <= _identifiers(clause)
                and _names_supported(statement, clause, primary.title)
                and _literal_support(statement, _technical_text(clause))):
            return primary.receipts()
    return []


_FIELD = re.compile(r"^[ \t]*([A-Za-z_]\w*)[ \t]*\([^()\n]{1,80}\)[ \t]*[–—:-]", re.ASCII | re.M)
_BOOLEAN = re.compile(r"\b(true|false)\b", re.ASCII | re.I)
_DEFAULT_BOOLEAN = re.compile(r"\b(true|false)\s*\(default(?: value)?\)", re.ASCII | re.I)


def _definition(statement, earlier, later):
    """Use a typed field label, never arbitrary terms from a neighboring fact."""
    before, after = earlier.text, later.text
    label = _FIELD.match(before)
    if not label or _FIELD.search(before + after, label.end()) or _FIELD.match(after.lstrip()):
        return []
    if re.search(r"\n\s*\n|^[ \t]*(?:#|[A-Za-z_]\w*[ \t]*[:=])", (before + after).rstrip(), re.M | re.ASCII):
        return []
    name = label[1]
    required = _markers(statement)
    if (_REQUIRES.search(statement) or any(not isinstance(m, str) or not m.isidentifier() for m in required)
            or not (required - {name}) <= _identifiers(after)):
        return []
    # The cited continuation must independently supply any stated setting.
    # An explicit default may instead come from the definition it continues.
    booleans = {b.lower() for b in _BOOLEAN.findall(statement)}
    if "默认" in statement:
        defaults = list(_DEFAULT_BOOLEAN.finditer(before))
        if len(defaults) != 1 or booleans != {defaults[0][1].lower()}:
            return []
        context = "\n".join((name, defaults[0][0], after))
    else:
        if name not in required or not (booleans or required - {name}):
            return []
        if not booleans <= {b.lower() for b in _BOOLEAN.findall(after)}:
            return []
        context = name + "\n" + after
    if not _names_supported(statement, context, "") or not _literal_support(statement, context):
        return []
    return earlier.receipts() + later.receipts()


class DefinitionAnswer(DocumentAnswer):
    """Preserve v3 checkpoint behavior and validate narrowly scoped extra evidence."""

    def _proof(self, items, statement, passages):
        proof = super()._proof(items, statement, passages)
        if len(items) == 1:
            if proof:
                return proof
            current = passages[0]
            if duration := _equivalent_duration(statement, current):
                return duration
            key, number, _ = items[0]
            if number < 2:
                return []
        else:
            if items[0][0] != items[1][0] or abs(items[0][1] - items[1][1]) != 1:
                return proof
            key, number, _ = max(items, key=lambda item: item[1])
            current = max(passages, key=lambda passage: passage.span["start"])
        entry = self.entries[key]
        sent = self.delivered[key]
        if not passage_span(entry, sent, number - 1, number):
            return proof
        previous = passage_quotes(entry, sent, number - 1)
        if not previous or previous[0]["end"] != current.span["start"]:
            return proof
        earlier = Passage(key, current.version, *previous)
        return _definition(statement, earlier, current) or proof


class FactAnswer(DefinitionAnswer):
    """One pre-publication gate shared by structured, prose and legacy fact lines."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fact_checks = []
        self._line = 0

    def _accept(self, raw):
        self._line += 1
        self._record = None
        line = raw.strip()
        if line.startswith("{"):
            record = parse_record(line)
            if record is None:
                self._audit("unknown", "invalid_record")
                self._reject()
                return None
            self._record = record.fact
            line = record.line()
        return super()._accept(line)

    def _audit(self, verdict, reason, items=()):
        if len(self.fact_checks) < 64:
            self.fact_checks.append({
                "line": self._line, "verdict": verdict, "reason": reason,
                "evidence": [f"{key}.{number}" for key, number, _ in items
                             if re.fullmatch(r"D[1-9][0-9]?", key) and 1 <= number <= 999],
            })

    def _references(self, items, statement):
        self._decision = None
        proof = super()._references(items, statement)
        if self._decision:
            self._audit(*self._decision, items)
        elif proof:
            self._audit("supported", "citation_checks", items)
        else:
            self._audit("unknown", "unsupported_citation", items)
        return proof

    def _proof(self, items, statement, passages):
        # A descriptive line can also carry a verified adjacent definition.
        proof = None if self._record else super()._proof(items, statement, passages)
        scope = list(passages)
        for key, span in proof or ():
            if not any(p.key == key and p.span == span for p in scope):
                scope.append(Passage(key, self.entries[key]["citation"]["source_version_id"], span, None, ""))
        checked = check_default(statement, scope, self._record, proof)
        if checked is not None:
            verdict, reason, receipts = checked
            self._decision = verdict.name.lower(), reason
            return receipts
        return proof
