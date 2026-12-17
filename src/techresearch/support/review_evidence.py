"""Bounded document-only claims and their immutable, prompt-local evidence."""

import re
from dataclasses import dataclass, replace
from fractions import Fraction

from .citation_format import checked_quotes
from .default_facts import _DEFAULT, DefaultRecord, check_default, parse_record
from .grounded_answer import _TIME, MAX_LINE, _displayable, _line_selection, _markers
from .rag_answer import _technical_text, passage_quotes
from .rag_policy import _CREDENTIAL
from .rag_publication import _INLINE_HASH, _MILLISECONDS, Passage, _literal_form
from .semantic_evidence import Verdict

_PREFIX = re.compile(r"^\[(Q[1-8](?:\s*[,，]\s*Q[1-8])*)\]\s*")
_LABEL = re.compile(r"D[1-9]\d?\.[1-9]\d{0,2}")
_LABEL_PAIR = re.compile(rf"\[({_LABEL.pattern})\s*[,，]\s*({_LABEL.pattern})\](?=[。.]?$)")
# A signature can span several numbered paragraphs. Only a complete header
# (with closing parenthesis) can identify the subject of a scalar.
_DEFINITION = re.compile(
    r"(?:^|\n\s*\n)[ \t]*(?:#{1,6} +)?(?P<name>[A-Za-z_][\w.-]*)"
    r"(?:\s*\([^()]{0,500}\)\s*(?:\[source\]\s*)?[#¶]|\s+[¶#]|(?=\s*\([^()\n]{1,80}\)\s*[–—:]))",
    re.ASCII,
)
_OPEN = re.compile(r"(?:^|\n\s*\n)([A-Za-z_][\w.]*)\s*\([^()]{0,500}\Z", re.ASCII)
_OPTION = re.compile(r"(?m)^[ \t]*(--[A-Za-z][\w-]*)(?:=\S*)?[ \t]*\r?$", re.ASCII)
_BOUNDARY = re.compile(r"(?<=[。！？])|(?<=[.!?])(?=\s|$)|\r?\n\s*\r?\n")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)*")
_QUANTITY = re.compile(
    r"(?<![\w.])(-?\d+(?:\.\d+)?)[ \t]*(%|％|(?:[kmgtpKMGTP]i?)?[bB]|bytes?|bits?|字节|比特)(?!\w)",
    re.ASCII,
)
# Normalize prose numbers for comparison only. Never change source text or coordinates.
_ZERO = re.compile(r"\bzero\b|(?<![零一二三四五六七八九十])零(?![零一二三四五六七八九十])", re.I | re.ASCII)
_BOOL = re.compile(r"\b(?:true|false)\b", re.ASCII | re.I)
_ASSIGNMENT = re.compile(r"(?<![\w.])([a-zA-Z_][\w.]*)[ \t]*=[ \t]*", re.ASCII)
_CALL = re.compile(r"\b([a-zA-Z_]\w*)\s*\(", re.ASCII)
_NEW_SECTION = re.compile(r"^(?:#{1,6}\s|[^\n]{1,100}[¶#]\s*(?:\n|$)|--[a-zA-Z])")
# A bare name with optional bare modifiers. No attributes, code, closing tags or links.
_NOTATION = re.compile(r"<[^\W\d][\w.-]{0,63}(?: (?!on)[^\W\d][\w.-]{0,31}){0,3}>", re.I)


@dataclass(frozen=True)
class Claim:
    line: int
    text: str
    labels: tuple[str, ...]
    topics: tuple[str, ...]
    record: DefaultRecord | None
    raw: str
    notation: tuple[str, ...] = ()

    @property
    def display(self):
        # Keep the original syntax for literal, scalar and source checks.
        if not self.notation:
            return self.text
        return _NOTATION.sub(lambda m: "〈" + m[0][1:-1] + "〉", self.text)

    @property
    def id(self):
        return f"C{self.line}"


class ClaimParser:
    """Read v5 facts with optional requirement hints. Hints are never citations."""

    def __init__(self, requirements, *, allow_notation=False):
        self.requirements = requirements
        self.allow_notation = allow_notation

    def parse(self, number, line):
        if len(line) > MAX_LINE:
            return None
        topics = ()
        if prefix := _PREFIX.match(line):
            topics = tuple(dict.fromkeys(re.split(r"\s*[,，]\s*", prefix[1])))
            if any(q not in self.requirements for q in topics):
                return None
            line = line[prefix.end():]
        record = parse_record(line) if line.startswith("{") else None
        if line.startswith("{") and not record:
            return None
        parts = _line_selection(record.line() if record else _LABEL_PAIR.sub(r"[\1][\2]", line))
        items = parts if isinstance(parts, tuple) else (parts,)
        if not all(item and len(item) == 3 and type(item[1]) is int for item in items):
            return None
        labels = tuple(f"{key}.{n}" for key, n, _ in items)
        if not all(_LABEL.fullmatch(k) for k in labels) or len(set(labels)) != len(labels):
            return None
        text = items[0][2].strip().rstrip("。")
        notation = tuple(_NOTATION.findall(text)) if self.allow_notation and not record else ()
        claim = Claim(number, text, labels, topics, record, line, notation)
        if not _displayable(_INLINE_HASH.sub("＃", claim.display)) or _CREDENTIAL.search(text) or _PREFIX.match(text):
            return None
        return claim


@dataclass(frozen=True)
class BoundClaim:
    claim: Claim
    primary: tuple[Passage, ...]
    context: tuple[Passage, ...]
    subject: str | None
    extract: Passage | None = None
    background: tuple[Passage, ...] = ()
    adaptive: bool = False

    @property
    def receipts(self):
        return [(p.key, p.span) for p in (*self.context, *self.primary)]


def _slice(p, start, end):
    offset = p.span["start"]
    return Passage(p.key, p.version, dict(quote=p.text[start:end], start=offset + start, end=offset + end), None, "")


def _sentences(p, first):
    """Only intact sentences within a direct passage may be selected verbatim."""
    start = 0
    for boundary in _BOUNDARY.finditer(p.text):
        part = p.text[start:boundary.start()]
        text = part.strip()
        if (text and text.endswith((".", "!", "?", "。", "！", "？")) and (start or first)
                and not re.search(r"(?:\b[A-Za-z]|\be\.g|\bi\.e|\betc)\.$", text, re.I)
                and _displayable(_INLINE_HASH.sub("＃", " ".join(text.split()))) and not _CREDENTIAL.search(text)):
            a = start + len(part) - len(part.lstrip())
            yield _slice(p, a, a + len(text))
        start = boundary.end()


class EvidenceBinder:
    """Index only intervals verified against the exact numbered generation input."""

    def __init__(self, entries, delivered, boundaries, private, parent_groups=None):
        self.entries = entries
        self.private = private
        self.parts = {}
        self.names = {}
        self.previous = {}
        self.boundaries = set(boundaries)
        self.parents = {k: group for group in parent_groups or () for k in group}
        self.adaptive = parent_groups is not None
        for key, entry in entries.items():
            c = entry.get("citation", {})
            if entry.get("kind") != "document" or not c.get("source_version_id"):
                continue
            sent = delivered.get(key, {})
            for n in range(1, len(sent.get("citation", {}).get("passages", {})) + 1):
                bound = passage_quotes(entry, sent, n)
                if not bound:
                    continue
                p = Passage(key, c["source_version_id"], *bound)
                if _CREDENTIAL.search(p.text) or private(p.text):
                    continue
                label = f"{key}.{n}"
                self.parts[label] = p
                self.names[(p.key, p.span["start"])] = label
        ends = {(p.version, self._artifact(p), p.span["end"]): p for p in self.parts.values()}
        for label, p in self.parts.items():
            pos = p.span["start"]
            for gap in (0, 2, 4):
                anchor = (p.version, self._artifact(p), pos - gap)
                if gap and (*anchor, pos) not in self.boundaries:
                    continue
                prev = ends.get(anchor)
                if prev and (prev.key == p.key or self._artifact(p)):
                    self.previous[label] = prev
                    break

    def _artifact(self, p):
        return self.entries[p.key]["citation"].get("artifact_id")

    def bind(self, claim):
        if self.private(claim.text) or not all(label in self.parts for label in claim.labels):
            return None
        primary = tuple(self.parts[k] for k in claim.labels)
        if len({(p.version, self._artifact(p)) for p in primary}) != 1:
            return None
        if self.adaptive:
            if any(not any(term in p.text for p in primary) for term in claim.notation):
                return None
            first = primary[0]
            # Previous and following siblings may explain conditions, but are
            # never selectable quotes or a substitute for a numeric witness.
            scope = self.parents.get(first.key, (first.key,))
            background = tuple(p for key in scope for p in self.parts.values()
                               if p.key == key and p not in primary and p.version == first.version
                               and self._artifact(p) == self._artifact(first))
            if len(primary) == 1 and (antecedent := _antecedent(claim, first, background)):
                subject, intro = antecedent
                return BoundClaim(claim, primary, (intro,), subject,
                                  background=tuple(p for p in background if p != intro), adaptive=True)
            return BoundClaim(claim, primary, (), None, background=background, adaptive=True)
        # Look up the nearest definition. A later heading in the same passage
        # must not change the subject of an earlier continuation.
        chain = [primary[0]]
        for _ in range(4):
            prev = self.previous.get(self.names[chain[0].key, chain[0].span["start"]])
            if not prev:
                break
            chain.insert(0, prev)
        body = ""
        positions = []
        for p in chain:
            if positions and positions[-1][1].key != p.key:
                body += "\n\n"
            positions.append((len(body), p))
            body += p.text
        start_of_primary = positions[-1][0]
        options = [m for m in _OPTION.finditer(body) if m.start(1) <= start_of_primary]
        headers = list(_DEFINITION.finditer(body))
        if options and not any(options[-1].start() < h.start() <= start_of_primary for h in headers):
            option = options[-1]
            # Only the heading itself can supply a missing command flag. Never
            # include another option's prose or example as supporting context.
            if option[1] in _markers(claim.text) and option.start() < start_of_primary:
                for start, p in positions[:-1]:
                    if start <= option.start(1) < start + len(p.text) and p not in primary:
                        heading = _slice(p, option.start(1) - start, option.end(1) - start)
                        return BoundClaim(claim, primary, (heading,), None)
        context, name = [], None
        match = _OPEN.search(body) or (headers[-1] if headers else None)
        if match and match.start(1) >= positions[max(0, len(chain) - 3)][0]:
            name = match[1] if match.re is _DEFINITION else None
            for start, p in positions[:-1]:
                if start + len(p.text) > match.start(1) and p not in primary:
                    context.append(_slice(p, max(0, match.start(1) - start), len(p.text)))
        if not context and not name and not _NEW_SECTION.match(primary[0].text.lstrip()):
            # An antecedent can be separated from its description by the numbering
            # boundary. Keep the nearest paragraph, stopping at any new definition.
            for p in reversed(chain[:-1]):
                if p.key != primary[0].key or p in primary or _OPTION.search(p.text):
                    break
                if _DEFINITION.search(p.text) or _NEW_SECTION.match(p.text.lstrip()):
                    break
                context.insert(0, p)
                # A technical subject may be introduced before the immediately
                # preceding paragraph, while a direct value must stay in primary.
                if len(context) == 3 or not _missing_subjects(claim.text, primary[0].text):
                    break
        return BoundClaim(claim, primary, tuple(context), name)

    def sentences(self, claim):
        for p in claim.primary:
            previous = self.previous.get(self.names[p.key, p.span["start"]])
            first = (previous.text.rstrip().endswith((".", "!", "?", "。", "！", "？", "¶", "#"))
                     or previous.text.endswith("\n\n")) if previous else p.span["start"] == 0
            for part in _sentences(p, first):
                if not self.private(part.text):
                    yield part

    def quote_heading(self, sentence, bound):
        """Keep a unique field heading with its sentence, never a generated subject."""
        for p in bound.primary:
            if (p.key != sentence.key or p.span["start"] > sentence.span["start"]
                    or p.span["end"] < sentence.span["end"]):
                continue
            headings = list(_DEFINITION.finditer(p.text))
            if len(headings) != 1:
                return None
            heading = headings[0]
            if (p.span["start"] + heading.end() <= sentence.span["start"]
                    and heading[1] in _fields(bound.claim.text) and heading[1] not in _fields(sentence.text)
                    and _displayable(heading[1]) and not self.private(heading[1])):
                return _slice(p, *heading.span(1))
        return None

    def verified(self, receipts):
        return bool(receipts) and all(
            key in self.entries and checked_quotes(self.entries[key]["citation"], [span]) == [span]
            for key, span in receipts
        )


def _scalars(text):
    values = set()

    def quantity(match):
        number, unit = match.groups()
        if unit in {"%", "％"}:
            values.add(("percent", Fraction(number)))
        else:
            unit = {"bytes": "B", "byte": "B", "字节": "B", "bits": "b", "bit": "b", "比特": "b"}.get(unit, unit)
            scale = 1024 if "i" in unit else 1000
            power = 1 + "KMGTP".index(unit[0].upper()) if len(unit) > 1 else 0
            values.add(("bits", Fraction(number) * scale**power * (8 if unit.endswith("B") else 1)))
        return " "

    for item in _markers(_QUANTITY.sub(quantity, _ZERO.sub("0", text))):
        if isinstance(item, tuple):
            values.add(("duration", Fraction(item[0]) * _MILLISECONDS[item[1]]))
        elif _NUMBER.fullmatch(item):
            values.add(("literal", item))
    return values | {("boolean", flag.lower()) for flag in _BOOL.findall(text)}


def _fields(text):
    return {m for m in _markers(_technical_text(text)) if isinstance(m, str) and ("_" in m or "." in m)
            and not _NUMBER.fullmatch(m)}


def _missing_subjects(text, source):
    return _fields(text) - _fields(source)


def _antecedent(claim, main, background):
    """Bind the subject of a repeated boolean condition within a verified child.

    Both spans must independently witness the same value. A missing or
    contradictory value in the direct evidence is never repaired here.
    """
    fields = _fields(claim.text)
    if len(fields) != 1 or _fields(main.text) or not _BOOL.search(claim.text):
        return None
    values = _scalars(claim.text)
    if len(values) != 1 or values != _scalars(main.text):
        return None
    intro = next((p for p in background if p.key == main.key and p.span["end"] == main.span["start"]), None)
    if not intro or _fields(intro.text) != fields or _scalars(intro.text) != values:
        return None
    if any(pattern.search(p.text) for p in (intro, main) for pattern in (_ASSIGNMENT, _DEFINITION, _OPTION)):
        return None
    return next(iter(fields)), intro


def _assignments(text):
    """Read name=value literals without conflating adjacent arguments in a call."""
    pairs = set()
    for match in _ASSIGNMENT.finditer(text):
        start = match.end()
        value = (_TIME.match(text, start) or _QUANTITY.match(text, start)
                 or _BOOL.match(text, start) or _NUMBER.match(text, start))
        if value and not re.match(r"\w|\.\w", text[value.end():], re.ASCII):
            pairs.update((match[1], scalar) for scalar in _scalars(value[0]))
    return pairs


def _code_witness(bound, values, subjects):
    """A single directly cited line must contain the whole named assignment."""
    requested = _assignments(bound.claim.text)
    first, *others = bound.primary
    if not requested:
        # Natural language may describe a single named argument. If that
        # argument has an explicit literal, another parameter cannot supply it.
        pairs = _assignments(first.text)
        names = {name for name, _ in pairs} & subjects
        if len(names) == 1 and not values <= {v for name, v in pairs if name in names}:
            return False
        return None
    passages = [first]
    if others:
        other = others[0]
        if (other.key == first.key and first.span["end"] == other.span["start"]
                and not _DEFINITION.search(other.text) and not _OPTION.search(other.text)
                and not _NEW_SECTION.match(other.text.lstrip())):
            passages.append(other)
    assigned = set()
    for p in passages:
        for line in p.text.splitlines():
            pairs = _assignments(line)
            assigned.update(pairs)
            if (requested <= pairs and values == {v for _, v in requested}
                    and subjects <= _fields(line) | set(_CALL.findall(line))):
                return True
    # Prose may still specify a value without using assignment syntax.
    return False if assigned and not requested <= assigned else None


class StructuralValidator:
    """Enforce typed facts and literals before any semantic decision."""

    @staticmethod
    def extract_default(bound, binder):
        """When a declaration cannot be proved, offer only the intact source sentence.

        Never endorse the generated assignment. The source itself must name the
        default and match its scalar, including any version or duration.
        """
        c, main = bound.claim, bound.primary[0]
        if len(bound.primary) != 1 or len(_DEFAULT.findall(main.text)) != 1:
            return None
        scalars = _scalars(c.text)
        if not scalars or not _literal_form(c.text, main.text):
            return None
        matches = [p for p in binder.sentences(bound)
                   if _DEFAULT.search(p.text) and _scalars(p.text) == scalars]
        if len(matches) != 1:
            return None
        sentence = matches[0]
        headings = list(_DEFINITION.finditer(main.text))
        fields = _fields(c.text)
        if c.record:
            fields.add(c.record.fact.subject)
        # Resolve an implicit "this setting" only inside a single unambiguous definition.
        subject = ""
        if fields and not fields <= _fields(sentence.text):
            if (len(headings) != 1 or fields != {headings[0][1]}
                    or main.span["start"] + headings[0].end() > sentence.span["start"]
                    or _fields(main.text[headings[0].start(1):]) - fields):
                return None
            subject = headings[0][1] + " "
        elif len(headings) > 1:
            return None
        text = subject + "原文写道“" + " ".join(sentence.text.split()) + "”"
        if not _displayable(text) or binder.private(text):
            return None
        return replace(bound, claim=replace(c, text=text), extract=sentence)

    @staticmethod
    def reject_reason(bound):
        c, main = bound.claim, bound.primary[0]
        checked = check_default(c.text, bound.primary, c.record.fact if c.record else None, bound.receipts)
        if checked and checked[0] is not Verdict.SUPPORTED:
            return checked[1]
        passages = bound.primary if bound.adaptive else (*bound.context, *bound.primary)
        source = _technical_text("\n".join(p.text for p in passages))
        if not _literal_form(c.text, source, prose_case=bound.adaptive):
            return "literal_mismatch"
        flags = {m for m in _markers(c.text) if isinstance(m, str) and m.startswith("-") and not _NUMBER.fullmatch(m)}
        if not flags <= _markers(source):
            return "option_mismatch"
        if checked:
            return None
        values = _scalars(c.text)
        if not values:
            return None
        # Do not borrow a number from an adjacent heading, secondary citation or another field.
        subjects = _fields(c.text)
        if (witness := _code_witness(bound, values, subjects)) is not None:
            return None if witness else "scalar_mismatch"
        # A pronoun may refer to a named predicate in another sentence. Do
        # not require the name and the boolean to be in the same sentence.
        # An explicit assignment or multiple subjects must remain unambiguous.
        if (bound.adaptive and len(subjects) == 1 and _fields(main.text) == subjects
                and not _assignments(main.text) and not _DEFINITION.search(main.text)
                and all(kind == "boolean" for kind, _ in values) and values <= _scalars(main.text)):
            return None
        # A scalar cannot borrow the identifier of a separate definition within the same passage.
        sections = list(_DEFINITION.finditer(main.text))
        if bound.subject and not sections:
            subjects.discard(bound.subject)
        elif not sections and len(subjects) == 1 and not _fields(main.text):
            # A predicate can be named once and described by its return values
            # later. Do not combine conflicting subjects or inherit any value.
            inherited = set().union(*(_fields(p.text) for p in bound.context))
            if (all(kind == "boolean" for kind, _ in values) and subjects <= inherited
                    and {s for s in inherited if "_" in s} == subjects):
                subjects = set()
        ranges = sorted({0, *(m.start("name") for m in sections), len(main.text)})
        for a, b in zip(ranges, ranges[1:], strict=False):
            fragment = main.text[a:b]
            if not values <= _scalars(fragment):
                continue
            if not subjects:
                return None
            if not subjects <= _markers(_technical_text(fragment)):
                continue
            # A paragraph can describe two unrelated settings on separate lines.
            for sentence in re.split(r"(?<=[.!?;。；])\s+|\n\s*\n", fragment):
                if values <= _scalars(sentence) and subjects <= _markers(_technical_text(sentence)):
                    return None
            if any(m.start(1) == a and subjects == {m[1]} for m in sections):
                return None
        return "scalar_mismatch"
