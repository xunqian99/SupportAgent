"""Bounded document-only claims and their immutable, prompt-local evidence."""

import re
from dataclasses import dataclass, replace
from fractions import Fraction

from . import parent_conditions, parent_equivalence, parent_evidence, parent_examples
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
_ZERO = re.compile(r"\bzeros?\b|(?<![零一二三四五六七八九十])零(?![零一二三四五六七八九十])", re.I | re.ASCII)
_BOOL = re.compile(r"\b(?:true|false)\b", re.ASCII | re.I)
_ASSIGNMENT = re.compile(r"(?<![\w.])([a-zA-Z_][\w.]*)[ \t]*=[ \t]*", re.ASCII)
_CALL = re.compile(r"\b([a-zA-Z_]\w*)\s*\(", re.ASCII)
_METHOD_NAME = re.compile(r"(?<![\w.])([A-Za-z_]\w*)\(\)", re.ASCII)
_METHOD_CALL = re.compile(r"\b([A-Za-z_]\w*)(?:\(|[ \t]+\(\s*\))", re.ASCII)
_RETURN = re.compile(r"(?m)^(?:Return value|返回值)[ \t]*\r?\n")
_SYNTAX = re.compile(r"(?m)^(?:Syntax|语法)[ \t]*\r?\n\s*([A-Za-z_]\w*)\(", re.ASCII)
_SNAKE_NAME = re.compile(r"\b[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+\b", re.ASCII)
_API_HEADER = re.compile(
    r"(?m)^(?P<name>[a-zA-Z_]\w*(?:\.[ \t]*[a-zA-Z_]\w*)*)[ \t]*"
    r"\((?P<args>[^()\n]{0,300})\)[ \t]*(?:\[source\])?[ \t]*\r?$", re.ASCII,
)
_TYPED_CALL = re.compile(
    r"\b(?P<name>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\s*\("
    r"(?P<args>[^()\n]*\b(?:float|double|int|integer|number|list|array|any|bool|boolean)\s+\w+[^()\n]*)\)",
    re.I | re.ASCII,
)
_EFFECT = re.compile(r"^(?:这(?:样|种情况)?(?:就|也)?可能|因此可能|从而可能|This (?:may|might|could)\b)", re.I)
_BOOL_PARAMETER = re.compile(
    r"(?m)^([A-Za-z_]\w*)[ \t]+bool(?: or list of bool)?,[ \t]+default (True|False)[ \t]*\r?$", re.ASCII,
)
_RESULT = r"(?:-?\d+(?:\.\d+)?|\{[ \t\d.,-]+\})"
_EXAMPLE = re.compile(
    r"(?:(?:不指定|指定)\s*[a-zA-Z_]\w*\s*(?:为\s*-?\d+\s*)?时[，,]\s*)?"
    r"(?:文档)?(?:示例\s*)?(?P<call>(?P<name>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)"
    r"\([ \t\d.,{}-]{1,100}(?:[a-zA-Z_]\w*\.[a-zA-Z_]\w*)?\))\s*"
    r"(?:向[上下]舍入到[一二两三四五六七八九十]位小数)?(?:的输出为|返回|的结果为|的结果是|的输出是)\s*"
    r"(?P<result>" + _RESULT + r")",
    re.ASCII,
)
_PREDICATE = re.compile(r"\b(function|callback|predicate)\b", re.ASCII | re.I)
_NEW_SECTION = re.compile(r"^(?:#{1,6}\s|[^\n]{1,100}[¶#]\s*(?:\n|$)|--[a-zA-Z])")
# A bare name with optional bare modifiers. No attributes, code, closing tags or links.
_NOTATION = re.compile(r"<[^\W\d][\w.-]{0,63}(?: (?!on)[^\W\d][\w.-]{0,31}){0,3}>", re.I)

# Source-only recovery may display documentation placeholders, but it must
# never pass raw angle brackets into the public answer. The citation keeps
# the original bytes and remains the source of truth.
_SOURCE_CONNECTIVE = re.compile(
    r"^(?:otherwise\b|if so\b|in that case\b|then\b|this\b|it\b|these\b|those\b|"
    r"否则|在这种情况下|此时|该项|它(?:们)?)(?:[,:，：]|\s|$)", re.I,
)
_SOURCE_CONNECTIVE_ANY = re.compile(
    r"(?:^|[.!?]\s+)(?:otherwise\b|if so\b|in that case\b|then\b|this\b|it\b|these\b|those\b|"
    r"否则|在这种情况下|此时|该项|它(?:们)?)(?:[,:，：]|\s|$)", re.I,
)
_UNCERTAIN = re.compile(
    r"\b(?:may|might|could|possibly|potentially|can)\b|可能(?:会|导致|发生|使|被)?|"
    r"有可能|或许|不一定|取决于|视情况", re.I,
)
_CERTAIN = re.compile(
    r"\b(?:will|always|must|guarantee(?:d)?|necessarily)\b|必然|一定|肯定|"
    r"始终|总是|必定|保证|确保|会(?:导致|使|被|发生)|就会|只会|每次", re.I,
)


@dataclass(frozen=True)
class Claim:
    line: int
    text: str
    labels: tuple[str, ...]
    topics: tuple[str, ...]
    record: DefaultRecord | None
    raw: str
    notation: tuple[str, ...] = ()
    comparison: bool = False

    @property
    def display(self):
        # Keep the original syntax for literal, scalar and source checks.
        text = _NOTATION.sub(lambda m: "〈" + m[0][1:-1] + "〉", self.text) if self.notation else self.text
        return parent_evidence.comparison_display(parent_conditions.display_chain(text)) if self.comparison else text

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
        comparison = self.allow_notation and not record and (
            parent_conditions.has_chain(text) or bool(parent_evidence.comparisons(text))
        )
        claim = Claim(number, text, labels, topics, record, line, notation, comparison)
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
    added_origin: bool = False
    typed_default: bool = False
    boolean_effect: bool = False
    review_only: bool = False

    @property
    def receipts(self):
        if self.adaptive and self.extract and self.claim.text == _verbatim_display(self.extract):
            return self.extract.receipts()
        return [(p.key, p.span) for p in (*self.context, *self.primary)]


def _verbatim(sentence):
    return "原文写道“" + " ".join(sentence.text.split()) + "”"


def _verbatim_display(sentence):
    """Render a source quote with inert documentation placeholders.

    The receipt still points to the original text. Converting only the
    notation understood by the claim parser keeps examples such as
    ``<variable>`` readable without allowing raw markup into the answer.
    """
    text = " ".join(sentence.text.split())
    pieces = []
    end = 0
    for match in _NOTATION.finditer(text):
        pieces.append(text[end:match.start()])
        pieces.append("〈" + match[0][1:-1] + "〉")
        end = match.end()
    pieces.append(text[end:])
    return "原文写道“" + "".join(pieces) + "”"


def _slice(p, start, end):
    offset = p.span["start"]
    return Passage(p.key, p.version, dict(quote=p.text[start:end], start=offset + start, end=offset + end), None, "")


def _source_fragments(p):
    """Return intact, punctuation-terminated source fragments.

    Delivered passages often begin in the middle of a documentation block.
    A fragment before the first paragraph boundary is therefore ignored when
    it has no sentence terminator. Later complete sentences remain eligible,
    including sentences containing documentation placeholders.
    """
    start = 0
    for boundary in _BOUNDARY.finditer(p.text):
        part = p.text[start:boundary.start()]
        text = part.strip()
        if (text and text.endswith((".", "!", "?", "。", "！", "？"))
                and len(text) >= 8
                and not _CREDENTIAL.search(text)):
            a = start + len(part) - len(part.lstrip())
            yield _slice(p, a, a + len(text))
        start = boundary.end()


def _source_candidates(p):
    """Add a complete preceding sentence for connective-only clauses."""
    fragments = list(_source_fragments(p))
    if len(fragments) > 1:
        start = fragments[0].span["start"] - p.span["start"]
        end = fragments[-1].span["end"] - p.span["start"]
        combined = _slice(p, start, end)
        if len(_verbatim_display(combined)) <= 420:
            yield combined
    for index, current in enumerate(fragments):
        if index and _SOURCE_CONNECTIVE.match(current.text.strip()):
            previous = fragments[index - 1]
            start = previous.span["start"] - p.span["start"]
            end = current.span["end"] - p.span["start"]
            combined = _slice(p, start, end)
            if len(_verbatim_display(combined)) <= 420:
                yield combined
        yield current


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
        self.question = ""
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
            if len(primary) == 1 and (intro := _method_intro(claim, first, background)):
                return BoundClaim(claim, primary, (intro,), None,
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

    def bind_for_review(self, claim):
        """Bind a notation-mismatched claim without endorsing its wording.

        A translated placeholder such as ``<commit>`` versus ``<提交>`` can
        make the normal binder reject an otherwise valid citation. This path
        keeps the exact delivered passage available for source-only review.
        It never publishes the original claim text and is used only when a
        complete source sentence can be recovered below.
        """
        if (not self.adaptive or self.private(claim.text)
                or not claim.notation or not all(label in self.parts for label in claim.labels)):
            return None
        primary = tuple(self.parts[k] for k in claim.labels)
        if len({(p.version, self._artifact(p)) for p in primary}) != 1:
            return None
        if all(any(term in p.text for p in primary) for term in claim.notation):
            return None
        first = primary[0]
        # A placeholder translation is reviewable only when the surrounding
        # claim still shares enough subject vocabulary with the cited passage.
        # With just “使用 <x>” there is no evidence that ``<x>`` and the
        # source placeholder refer to the same parameter.
        claim_core = _NOTATION.sub(" ", claim.text)
        source_core = " ".join(p.text for p in primary)
        claim_words = set(re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", claim_core, re.ASCII))
        source_words = set(re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", source_core, re.ASCII))
        ascii_overlap = claim_words & source_words
        claim_cjk = set(re.findall(r"[\u3400-\u9fff]{2,}", re.sub(r"\s+", "", claim_core)))
        source_cjk = re.sub(r"\s+", "", source_core)
        cjk_overlap = {part for part in claim_cjk if part in source_cjk}
        if len(ascii_overlap) < 2 and not any(len(word) >= 6 for word in ascii_overlap) \
                and len(cjk_overlap) < 2:
            return None
        scope = self.parents.get(first.key, (first.key,))
        background = tuple(p for key in scope for p in self.parts.values()
                           if p.key == key and p not in primary and p.version == first.version
                           and self._artifact(p) == self._artifact(first))
        return BoundClaim(claim, primary, (), None, background=background, adaptive=True, review_only=True)

    def sentences(self, claim):
        if claim.extract:
            if not self.private(claim.extract.text) and not claim.extract.text.rstrip().endswith(("...", "…")):
                yield claim.extract
            return
        # A signature attached to prove the name cannot replace the return value.
        for p in claim.primary[:1] if claim.added_origin else claim.primary:
            previous = self.previous.get(self.names[p.key, p.span["start"]])
            first = (previous.text.rstrip().endswith((".", "!", "?", "。", "！", "？", "¶", "#"))
                     or previous.text.endswith("\n\n")) if previous else p.span["start"] == 0
            for part in _sentences(p, first):
                if self.adaptive and part.text.endswith(("...", "…")):
                    continue
                if not self.private(part.text):
                    yield part

    def quote_heading(self, sentence, bound):
        """Keep a unique field heading with its sentence, never a generated subject."""
        for p in bound.primary:
            if (p.key != sentence.key or p.span["start"] > sentence.span["start"]
                    or p.span["end"] < sentence.span["end"]):
                continue
            if self.adaptive:
                prefix = p.text[:sentence.span["start"] - p.span["start"]]
                if span := parent_conditions.option_span(bound.claim.text, prefix):
                    return _slice(p, *span)
                if bound.added_origin and not prefix.strip():
                    earlier = bound.primary[-1]
                    if earlier.key == p.key and earlier.span["end"] == p.span["start"]:
                        if span := parent_conditions.option_span(bound.claim.text, earlier.text):
                            return _slice(earlier, *span)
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


def _method_intro(claim, main, background):
    """Only an immediately preceding, unambiguous method call can name prose below it."""
    names = set(_SNAKE_NAME.findall(claim.text))
    if (len(names) != 1 or _fields(claim.text) != names or _SNAKE_NAME.search(main.text) or _CALL.search(main.text)
            or _scalars(claim.text) or _NEW_SECTION.match(main.text.lstrip())):
        return None
    intro = next((p for p in background if p.key == main.key and p.span["end"] == main.span["start"]), None)
    if (intro and set(_CALL.findall(intro.text)) == names
            and set(_SNAKE_NAME.findall(intro.text)) == names and not _ASSIGNMENT.search(intro.text)):
        return intro
    return None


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


def _source_only(bound, binder, sentence):
    text = _verbatim_display(sentence)
    # The final Chinese period precedes our own closing quote. Check the
    # complete payload without treating that quote as a second sentence.
    display_check = text[:-2] + "”" if text.endswith("。”") else text
    if len(text) > 220 or not _displayable(display_check) or binder.private(text):
        return None
    return replace(bound, claim=replace(bound.claim, text=text, notation=()), extract=sentence, review_only=True)


def _example_source(bound, binder):
    """Match the actual call and ordered output, never a bag of numbers."""
    match = _EXAMPLE.fullmatch(bound.claim.text)
    if not match or match["name"] not in _fields(binder.question):
        return None
    parts = sorted(bound.primary, key=lambda p: p.span["start"])
    first = parts[0]
    if len(parts) == 2 and (first.key != parts[1].key or first.span["end"] != parts[1].span["start"]):
        return None
    body = "".join(p.text for p in parts)
    pattern = (r"(?m)^" + re.escape(match["call"]) + r"\s+(?:(?:Output|输出)\s+)?"
               + re.escape(match["result"]) + r"[ \t]*\r?$")
    found = list(re.finditer(pattern, body))
    if len(found) != 1:
        return None
    start, end = found[0].span()
    pos = first.span["start"]
    source = replace(first, span=dict(quote=body[start:end], start=pos+start, end=pos+end))
    if binder.verified(source.receipts()):
        return _source_only(bound, binder, source)
    return None


def _qualified_effect(bound, binder):
    """Keep the antecedent of a qualified consequence in the same paragraph."""
    main, = bound.primary
    parts = list(_source_fragments(main))
    matches = []
    for prior, effect in zip(parts, parts[1:], strict=False):
        if not _EFFECT.match(effect.text):
            continue
        gap = main.text[prior.span["end"] - main.span["start"]:effect.span["start"] - main.span["start"]]
        if gap.strip() or "\n" in gap:
            continue
        if not all(_source_only(bound, binder, p) for p in (prior, effect)):
            continue
        if not all(_topic_overlap(bound.claim.text, p.text) for p in (prior, effect)):
            continue
        span = _slice(main, prior.span["start"] - main.span["start"], effect.span["end"] - main.span["start"])
        text = _verbatim_display(span)
        if len(text) <= 220 and not binder.private(text) and binder.verified(span.receipts()):
            matches.append(replace(bound, claim=replace(bound.claim, text=text, notation=()), extract=span))
    return matches[0] if len(matches) == 1 else None


def _topic_overlap(claim, source):
    def terms(value):
        return set(re.findall(r"(?=([\u3400-\u9fff]{2}))", value)) - {
            "可能", "因此", "情况", "导致", "可以", "发生", "如果", "用户", "一个",
        }

    def words(value):
        return set(re.findall(r"[A-Za-z_]{4,}", value.lower())) - {
            "this", "that", "will", "when", "could", "might", "always", "must", "with", "result",
        }

    return len(terms(claim) & terms(source)) >= 2 or bool(words(claim) & words(source))


def _source_score(claim, sentence):
    """Rank source sentences without inventing a cross-language dictionary."""
    source = sentence.text
    score = 0
    # Chinese documentation often inserts spaces around inline code.  Compare
    # contiguous CJK runs after removing those spaces so a complete sentence
    # about the requested subject outranks a nearby example or explanation.
    claim_cjk = re.sub(r"\s+", "", claim.text)
    source_cjk = re.sub(r"\s+", "", source)
    for phrase in re.findall(r"[\u3400-\u9fff]{2,}", claim_cjk):
        if phrase in source_cjk:
            score += min(8, max(2, len(phrase) // 2))
    for token in set(_SNAKE_NAME.findall(claim.text)) | set(_CALL.findall(claim.text)):
        if token in source:
            score += 8
    for token in _markers(claim.text):
        if isinstance(token, str) and token in source:
            score += 5
    for kind, value in _scalars(claim.text):
        if kind == "boolean" and re.search(r"\b(?:true|false|on|off)\b", source, re.I):
            score += 3
        elif kind != "boolean" and str(value) in source:
            score += 4
    if re.search(r"默认|default", claim.text, re.I) and re.search(r"默认|default", source, re.I):
        score += 3
    for word in re.findall(r"[A-Za-z][A-Za-z0-9_]{2,}", claim.text):
        if re.search(r"\b" + re.escape(word) + r"\b", source, re.I):
            score += 2
    if _SOURCE_CONNECTIVE.match(source.strip()):
        score -= 3
    return score


def _source_scalars(text):
    values = _scalars(text)
    values |= {("boolean", {"on": "true", "off": "false"}[flag.lower()])
               for flag in re.findall(r"\b(?:on|off)\b", text, re.I)}
    return values


def _reviewable_context(bound, binder, reason):
    """Keep a composite claim reviewable when a delivered sibling supplies one marker.

    A source paragraph can put an option heading or an example in an adjacent
    delivered passage.  The original wording remains provisional and must still
    pass semantic review.  Only two bounded shapes are accepted here.  A pair of
    options must be tied to a sentence saying that both are used together, and a
    missing number must be an explicit ``n becomes n`` example attached to an
    ``Otherwise`` sentence.  This avoids treating arbitrary context as a value.
    """
    if (not bound or not bound.adaptive or len(bound.primary) != 1
            or reason not in {"option_mismatch", "scalar_mismatch"}):
        return None
    main = bound.primary[0]
    source_markers = {m for m in _markers(main.text) if isinstance(m, str)}
    requested_markers = {m for m in _markers(bound.claim.text) if isinstance(m, str)}
    missing = requested_markers - source_markers
    if not missing or len(missing) > 2:
        return None
    def same(p):
        return (p.version, binder._artifact(p)) == (main.version, binder._artifact(main))
    candidates = [p for p in bound.background if same(p) and not binder.private(p.text)]
    selected = []
    for marker in sorted(missing):
        if (reason == "scalar_mismatch"
                and re.fullmatch(r"-?\d+(?:\.\d+)*", marker)):
            matches = [p for p in candidates
                       if marker in _markers(p.text)
                       and re.search(r"(?<![\w.])" + re.escape(marker)
                                     + r"\s*(?:becomes|变成|为)\s*" + re.escape(marker)
                                     + r"(?![\w.])", p.text, re.I)]
        else:
            matches = [p for p in candidates if marker in _markers(p.text)]
        if len(matches) != 1:
            return None
        selected.append(matches[0])
    option_shape = (reason == "option_mismatch" and all(m.startswith("-") for m in missing)
                    and re.search(r"(?:two|both|两个|两)\s*(?:options|选项)[^.!?。！？]{0,40}"
                                  r"(?:together|simult|同时|一起)",
                                  main.text, re.I))
    number_shape = False
    if reason == "scalar_mismatch" and all(re.fullmatch(r"-?\d+(?:\.\d+)*", m) for m in missing):
        number_shape = bool(_SOURCE_CONNECTIVE_ANY.search(main.text)) and all(
            re.search(r"(?<![\w.])" + re.escape(marker) +
                      r"\s*(?:becomes|变成|为)\s*" + re.escape(marker) + r"(?![\w.])",
                      passage.text, re.I)
            for marker, passage in zip(sorted(missing), selected, strict=True)
        )
    if not (option_shape or number_shape):
        return None
    return replace(bound, context=tuple(selected),
                   background=tuple(p for p in bound.background if p not in selected),
                   review_only=True)


def _source_fallback(bound, binder, reason):
    """Offer one exact local source span to the semantic reviewer.

    The generated claim is discarded. The reviewer receives a verbatim span
    from the same delivered passage, with a preceding sentence added only for
    clauses such as ``Otherwise`` that have no standalone meaning.
    """
    if (not bound or not bound.adaptive or len(bound.primary) != 1
            or reason not in {"identifier_mismatch", "literal_mismatch", "option_mismatch",
                              "scalar_mismatch", "missing_declaration", "unverified_default",
                              "certainty_mismatch", "invalid_binding"}):
        return None
    if composite := _reviewable_context(bound, binder, reason):
        return composite
    if reason == "certainty_mismatch" and (effect := _qualified_effect(bound, binder)):
        return effect
    candidates = []
    for candidate in _source_candidates(bound.primary[0]):
        if len(_verbatim_display(candidate)) > 220:
            continue
        if binder.private(candidate.text):
            continue
        candidates.append(candidate)
    if not candidates:
        return None
    scored = []
    requested = _scalars(bound.claim.text)
    names = set(_SNAKE_NAME.findall(bound.claim.text))
    fields = _fields(bound.claim.text)
    title_names = set(_SNAKE_NAME.findall(bound.primary[0].title))
    markers = {m for m in _markers(bound.claim.text) if isinstance(m, str)}
    # A scalar in a neighboring sentence cannot repair a contradictory value
    # in the directly cited passage.  The one allowed exception is handled by
    # _reviewable_context for an explicit connective such as ``Otherwise``.
    if reason == "scalar_mismatch" and requested:
        direct_values = _source_scalars(bound.primary[0].text)
        for kind, value in requested:
            same_kind = {v for k, v in direct_values if k == kind}
            if len(same_kind) > 1 or (same_kind and value not in same_kind):
                return None
    for candidate in candidates:
        score = _source_score(bound.claim, candidate)
        source_names = set(_SNAKE_NAME.findall(candidate.text))
        source_markers = {m for m in _markers(candidate.text) if isinstance(m, str)}
        source_values = _source_scalars(candidate.text)
        if fields and not fields <= (_fields(candidate.text) | _fields(bound.primary[0].text)
                                    | _fields(bound.primary[0].title)):
            continue
        if reason == "option_mismatch":
            source_options = set(re.findall(r"\{\+\\?\|-\}([A-Za-z])", bound.primary[0].text))
            claim_options = set(re.findall(r"[+-]([A-Za-z])", bound.claim.text))
            if source_options and claim_options and source_options != claim_options:
                continue
            # A shared generic word such as “property” is insufficient to
            # transfer a flag's meaning from a neighboring option paragraph.
            if score < 4:
                continue
            filler = {"属性", "选项", "参数", "设置", "清除", "表示", "开关", "默认", "启用", "禁用"}
            def cjk_bigrams(text):
                normalized = re.sub(r"\s+", "", text)
                return {normalized[i:i + 2] for i in range(len(normalized) - 1)
                        if re.fullmatch(r"[\u3400-\u9fff]{2}", normalized[i:i + 2])}
            claim_terms = cjk_bigrams(bound.claim.text) - filler
            source_terms = cjk_bigrams(bound.primary[0].text) - filler
            ascii_terms = set(re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", bound.claim.text, re.ASCII))
            source_ascii = set(re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}",
                                          bound.primary[0].text, re.ASCII))
            if not (claim_terms & source_terms or ascii_terms & source_ascii):
                continue
        contextual = bool(_SOURCE_CONNECTIVE_ANY.search(candidate.text))
        default_anchor = (re.search(r"默认|default", bound.claim.text, re.I)
                          and re.search(
                              r"默认(?:值|启用|开启|关闭|为|是)|defaults? to\b|"
                              r"default (?:value|is|enabled|disabled)\b|by default\b|enabled by default",
                              candidate.text, re.I,
                          ))
        if not (names or markers or requested or default_anchor or reason == "certainty_mismatch"):
            continue
        if names:
            available = source_names | title_names
            overlap = names & available
            if len(names) >= 2 and len(overlap) < 2:
                continue
            if len(names) == 1 and not overlap and not default_anchor and score < 8 \
                    and reason != "literal_mismatch":
                continue
            if not source_names <= names:
                continue
        # Hyphenated, slash-prefixed and backtick-delimited identifiers are
        # code literals.  A case or spelling change is not a semantic variant.
        code_literals = set(re.findall(
            r"(?<![A-Za-z0-9])(?:--|/|`)?[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9_-]+)+(?:`)?",
            bound.claim.text,
        ))
        if code_literals:
            literal_ok = True
            literal_source = candidate.text + " " + bound.primary[0].title
            for token in code_literals:
                if token in literal_source:
                    continue
                # Lower-case prose such as “read-only mode” may correspond to
                # a capitalized sentence-initial source word.  Flags, paths and
                # backtick-delimited code keep exact spelling and case.
                prose_case = (
                    token == token.lower()
                    and not token.startswith(("--", "/", "`"))
                    and "`" not in token
                    and token.lower() in literal_source.lower()
                )
                if not prose_case:
                    literal_ok = False
                    break
            if not literal_ok:
                continue
        title_markers = {m for m in _markers(bound.primary[0].title) if isinstance(m, str)}
        title_recovery = bool(markers & title_markers and source_markers)
        if markers and not (markers & source_markers):
            if not (title_recovery or score >= 2
                    or reason == "certainty_mismatch"):
                continue
        if reason == "literal_mismatch" and markers and not markers <= source_markers:
            continue
        if bound.claim.record:
            subject = bound.claim.record.fact.subject
            if subject not in candidate.text:
                continue
        if requested and not contextual:
            source_bools = {v for k, v in source_values if k == "boolean"}
            if (len(source_bools) > 1 and not default_anchor) or (
                    any(kind == "boolean" for kind, _ in requested)
                    and not source_bools and not default_anchor):
                continue
            if any(kind != "boolean" and not {v for k, v in source_values if k == kind}
                   for kind, _ in requested):
                continue
        # A local quote cannot repair a conflicting literal. The only
        # exception is a connective block such as "Otherwise" where the
        # preceding range explains an out-of-range example.
        if requested and not _SOURCE_CONNECTIVE_ANY.search(candidate.text):
            bad = False
            for kind, value in requested:
                if kind == "boolean":
                    source_bools = {v for k, v in source_values if k == "boolean"}
                    if source_bools and value not in source_bools:
                        bad = True
                elif source_values and (kind, value) not in source_values:
                    same_kind = {v for k, v in source_values if k == kind}
                    if same_kind:
                        bad = True
            if bad:
                continue
        if reason == "certainty_mismatch":
            if not _topic_overlap(bound.claim.text, candidate.text):
                continue
            if _UNCERTAIN.search(candidate.text):
                score += 5
        # Certainty repair is useful only when the candidate is about the same
        # subject.  A long parent passage may contain an unrelated “may” and
        # must not replace a nearby “always” claim with that sentence.
        if (title_recovery and source_markers) or score >= 2 or (
                reason == "certainty_mismatch" and score >= 4):
            scored.append((score, candidate))
    scored.sort(key=lambda item: (-item[0], item[1].span["start"]))
    for _, candidate in scored:
        if result := _source_only(bound, binder, candidate):
            return result
    return None


def _version_note(bound, binder):
    """Only offer an exact versioned sentence in the named document, never the draft itself."""
    claim, main = bound.claim, bound.primary[0]
    version = re.compile(r"(?<![\d.])\d+(?:\.\d+){1,3}(?!\d|\.\d)")
    versions = set(version.findall(claim.text))
    if len(versions) != 1 or claim.record or not main.title:
        return None
    names = re.findall(r"\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+\b", claim.text, re.ASCII)
    title = re.sub(r"[\s.]+", ".", main.title.casefold())
    if len(names) != 1 or not re.search(r"(?<!\w)" + re.escape(names[0].casefold()) + r"(?!\w)", title):
        return None
    for sentence in binder.sentences(bound):
        if (re.match(r"Changed in version|Starting with (?:release|version)|New in version|从\s*\d|自\s*\d",
                     sentence.text, re.I) and versions == set(version.findall(sentence.text))
                and _scalars(claim.text) <= _scalars(sentence.text)):
            return _source_only(bound, binder, sentence)
    return None


def _earlier(bound):
    """Only consecutive numbered passages of this delivered child may supply a label."""
    current = bound.primary[0]
    for _ in range(5):
        earlier = [p for p in bound.background if p.key == current.key and p.span["end"] == current.span["start"]]
        if len(earlier) != 1:
            break
        current = earlier[0]
        yield current


def _adjacent_origin(bound, question):
    c, main = bound.claim, bound.primary[0]
    previous = next(_earlier(bound), None)
    if (not previous or _ASSIGNMENT.search(c.text) or _DEFAULT.search(c.text)
            or _NEW_SECTION.match(main.text.strip()) or "\n\n" in main.text.strip()):
        return None
    heading = previous.text.strip().split("\n\n")[-1]
    typed = re.fullmatch(r"([a-zA-Z_]\w*\.[a-zA-Z_]\w*)\s*\([^()\n]+\)\s+as\s+\w+", heading, re.ASCII)
    if (typed and _fields(c.text) == {typed[1]} <= _fields(question)
            and _scalars(c.text) == _scalars(main.text) and not _fields(main.text)
            and not _CALL.search(main.text) and re.search(r"\breturns?\b|返回", main.text)
            and len(_BOUNDARY.findall(main.text.strip())) == 1):
        return previous, typed[1]
    if _scalars(c.text):
        return None
    missing = set(_SNAKE_NAME.findall(c.text)) - set(_SNAKE_NAME.findall(main.text))
    option = re.fullmatch(r"(\w+)\s+[a-zA-Z ,_-]{1,96}, optional", heading, re.ASCII)
    if (option and missing == {option[1]} <= set(_SNAKE_NAME.findall(question))
            and re.search(r"\bIf not specified\b|未指定", main.text, re.I)):
        return previous, option[1]
    methods = set(_METHOD_NAME.findall(c.text)) - set(_METHOD_CALL.findall(main.text))
    if (len(methods) == 1 and set(_METHOD_CALL.findall(heading)) == methods
            and re.search(r"\bmethod\b|方法", heading, re.I)
            and re.search(r"\bthis method\b|此方法|^此事件|^该方法", main.text.strip(), re.I)):
        name = next(iter(methods))
        if re.search(r"(?<![\w.])" + re.escape(name) + r"\b", question, re.ASCII):
            return previous, name + "()"
    return None


def _bool_example(bound, question):
    c, main = bound.claim, bound.primary[0]
    pairs = _assignments(c.text)
    if (len(pairs) != 1 or len(_ASSIGNMENT.findall(c.text)) != 1 or _scalars(main.text)
            or not main.text.strip().endswith((":", "：")) or _DEFAULT.search(c.text)):
        return None
    name, value = next(iter(pairs))
    if (value[0] != "boolean" or _scalars(c.text) != {value}
            or not re.search(r"\b" + re.escape(name) + r"\s+(?:parameter\b|参数)", main.text, re.ASCII)):
        return None
    for part in bound.background:
        if part.key != main.key or main.span["end"] != part.span["start"]:
            continue
        line = part.text.strip().splitlines()[0]
        calls = _CALL.findall(line)
        if (len(calls) == 1 and re.search(r"\b" + re.escape(calls[0]) + r"\b", question, re.ASCII)
                and _assignments(line) == pairs and _ASSIGNMENT.findall(line) == [name]
                and re.match(r"(?:>>> )?(?:\w+\s*\.\s*)*\w+\s*\(\s*\w+\s*=\s*(?:True|False)\s*\)", line)):
            return part
    return None


class StructuralValidator:
    """Enforce typed facts and literals before any semantic decision."""

    @staticmethod
    def _attach(bound, binder, part):
        label = binder.names[part.key, part.span["start"]]
        return replace(bound, claim=replace(bound.claim, labels=(*bound.claim.labels, label)),
                       primary=(*bound.primary, part), added_origin=True,
                       background=tuple(p for p in bound.background if p != part))

    @staticmethod
    def source_fallback(bound, binder, reason):
        return _source_fallback(bound, binder, reason)

    @classmethod
    def _api_claim(cls, bound, binder, reason):
        """Use only complete delivered signatures. Never copy values from another method."""
        c, main = bound.claim, bound.primary[0]
        if c.record or reason not in {"scalar_mismatch", "literal_mismatch", "identifier_mismatch"}:
            return None
        if reason == "literal_mismatch" and not _scalars(c.text):
            # A translated API heading sometimes splits the class and method
            # with a colon. Use its complete source sentence, never a guessed name.
            heading = re.search(r"(?m)^([A-Za-z_]\w*)：([A-Za-z_]\w*)\(\) 方法\s*\n", main.text, re.ASCII)
            if heading and _fields(c.text) == {f"{heading[1]}.{heading[2]}"} <= _fields(binder.question):
                prefix = f"{heading[1]} 接口的 {heading[2]}() 方法"
                sentences = [part for part in binder.sentences(bound) if part.text.startswith(prefix)]
                if (len(sentences) == 1 and _topic_overlap(c.text, sentences[0].text)
                        and main.text[heading.end():].startswith(sentences[0].text)):
                    return _source_only(bound, binder, sentences[0])
        headers = list(_API_HEADER.finditer(main.text))
        if headers:
            if len(headers) != 1 or reason != "scalar_mismatch" or _ASSIGNMENT.search(c.text):
                return None
            header = headers[0]
            name = re.sub(r"[ \t]", "", header["name"])
            body = main.text[header.end():].strip()
            if ("." not in name or _fields(c.text) != {name} or name not in _fields(binder.question)
                    or "\n" in body or not re.match(r"Returns?\b|返回", body) or len(_BOUNDARY.findall(body)) != 1
                    or not _scalars(c.text) or _scalars(c.text) != _scalars(body)
                    or _fields(body) or not _literal_form(c.text, parent_evidence.signature_text(main.text))):
                return None
            return replace(bound, review_only=True)

        # Traverse only consecutive numbered passages of this child. A new
        # declaration ends the search, including a declaration for another API.
        previous = main
        index = int(c.labels[0].split(".")[1])
        for step in range(min(6, index - 1)):
            part = binder.parts.get(f"{main.key}.{index - 1 - step}")
            if (not part or part.span["end"] != previous.span["start"]
                    or part not in (*bound.context, *bound.background)):
                return None
            previous = part
            headers = list(_API_HEADER.finditer(part.text))
            if not headers:
                if step == 0 and reason == "scalar_mismatch":
                    sig = re.search(r"(?m)^(\w+\.\w+)\([^()\n]*\) as logical\s*\Z", part.text, re.ASCII)
                    if (sig and _fields(c.text) == {sig[1]} <= _fields(binder.question)
                            and not _fields(main.text) and not _ASSIGNMENT.search(c.text)
                            and _scalars(c.text) == {("boolean", "true"), ("boolean", "false")}
                            and _scalars(main.text) == _scalars(c.text) and not _scalars(part.text)):
                        return cls._attach(bound, binder, part)
                if not _ASSIGNMENT.search(c.text) or _NEW_SECTION.match(part.text.strip()):
                    return None
                continue
            names = {h["name"] for h in headers}
            if len(names) != 1:
                return None
            name = names.pop()
            if "." in name:
                full_name = re.sub(r"[ \t]", "", name)
                name = full_name.rsplit(".", 1)[1]
                if full_name not in _fields(binder.question) or _fields(c.text) != {name}:
                    return None
            if (step == 0 and name.startswith("a") and re.fullmatch(
                    r"\s*Asynchronous version\s*:\s*" + re.escape(name) + r"\(\)\s*",
                    part.text[headers[-1].end():]) and name[1:] in _SNAKE_NAME.findall(c.text)):
                continue
            if (part.text[headers[-1].end():].strip()
                    or not re.search(r"\b" + re.escape(name) + r"\b", binder.question, re.ASCII)):
                return None
            if assignments := _assignments(c.text):
                if (len(assignments) != 1 or _CALL.findall(c.text) != [name]
                        or not assignments <= _assignments(headers[-1]["args"])
                        or len(_ASSIGNMENT.findall(c.text)) != 1
                        or _ASSIGNMENT.findall(headers[-1]["args"]).count(next(iter(assignments))[0]) != 1
                        or not _DEFAULT.search(c.text)):
                    return None
                # Quote just the explicit default outcome. Extra generated
                # conditions cannot be carried over into the published text.
                values = _scalars(c.text) - {value for _, value in assignments}
                first = next(binder.sentences(bound), None)
                if (values and first and re.match(r"By default\b|默认", first.text, re.I)
                        and values == _scalars(first.text) and not _fields(first.text)):
                    return _source_only(bound, binder, first)
                return None
            if (step > 1 or _scalars(c.text) or _ASSIGNMENT.search(c.text)
                    or name not in _SNAKE_NAME.findall(c.text) or _SNAKE_NAME.search(main.text)
                    or not re.match(r"(?:Decorator\b|Returns?\b|返回|装饰器)", main.text.strip())):
                return None
            pair = cls._attach(replace(bound, context=()), binder, part)
            if not cls.reject_reason(pair):
                return pair
            return None
        return None

    @classmethod
    def resolve(cls, bound, binder, reason):
        """Only recover missing witnesses. Conflicts and invalid bindings stay blocked."""
        if reason == "missing_chain_label":
            prior = next(_earlier(bound), None)
            if prior and parent_conditions.chain_label(bound.claim.text, [prior]):
                paired = cls._attach(bound, binder, prior)
                return paired, cls.reject_reason(paired)
            return bound, reason
        if reason == "ordered_example":
            if parent_examples.ordered_match(bound.claim.text, bound.primary[0].text, binder.question):
                return replace(bound, review_only=True), None
            return bound, reason
        if reason == "numbered_example":
            rest = parent_examples.numbered_example(bound.claim.text, bound.primary[0].text)
            if rest and not _scalars(rest) and not cls.reject_reason(replace(bound, claim=replace(bound.claim, text=rest))):
                return replace(bound, review_only=True), None
            return bound, reason
        if reason == "unverified_example":
            if extracted := _example_source(bound, binder):
                return extracted, None
            return bound, reason
        if not bound or not bound.adaptive or len(bound.primary) != 1:
            return bound, reason
        c, main = bound.claim, bound.primary[0]
        if reason in {"identifier_mismatch", "literal_mismatch", "scalar_mismatch"}:
            if note := _version_note(bound, binder):
                return note, None
        if reason == "signature_mismatch" and not c.record and not _TYPED_CALL.search(main.text):
            for part in _earlier(bound):
                if _TYPED_CALL.search(part.text):
                    paired = cls._attach(bound, binder, part)
                    if not cls.reject_reason(paired):
                        return paired, None
                    break
                if _DEFINITION.search(part.text) or _OPTION.search(part.text) or _API_HEADER.search(part.text):
                    break
        if reason == "scalar_mismatch" and not c.record and not _DEFAULT.search(c.text):
            if source := parent_conditions.range_sentence(c.text, main.text, binder.sentences(bound)):
                if quote := _source_only(bound, binder, source):
                    return quote, None
        if reason == "missing_declaration" and c.record:
            fact = c.record.fact
            value = parent_conditions.local_default(main.text, fact.subject)
            if value is not None:
                if value != fact.value:
                    return bound, "conflicting_default"
                return replace(bound, typed_default=True), None
        if reason in {"literal_mismatch", "option_mismatch"} and not c.record and not _scalars(c.text):
            prior = next(_earlier(bound), None)
            if (prior and parent_conditions.command_origin(c.text, prior.text, main.text)
                    and _topic_overlap(c.text, main.text.split("\n\n", 1)[0])):
                paired = cls._attach(bound, binder, prior)
                if not cls.reject_reason(paired):
                    return paired, None
            if prior and parent_conditions.option_span(c.text, prior.text) and not _OPTION.search(main.text):
                for part in binder.sentences(bound):
                    if (parent_conditions.named_choice(c.text, main.title, part.text)
                            and (quoted := _source_only(bound, binder, part))):
                        return quoted, None
        if (reason == "scalar_mismatch" and not c.record and len(_scalars(c.text)) == 1
                and parent_conditions.optional_result(c.text, main.text) and _literal_form(c.text, main.text)):
            return replace(bound, review_only=True), None
        if reason == "implicit_default":
            sentences = list(binder.sentences(bound))
            if (len(sentences) == 1 and _scalars(c.text) <= _scalars(sentences[0].text)
                    and (quote := _source_only(bound, binder, sentences[0]))):
                return quote, None
            return bound, reason
        if reason == "identifier_mismatch" and parent_examples.enum_default(c.text, main.text):
            if (not _scalars(c.text) and _fields(c.text) <= _fields(binder.question)
                    and (quote := _source_only(bound, binder, main))):
                return quote, None
        if reason == "enum_entry":
            name = parent_examples.enum_entry(c.text, main.text)
            origin = parent_examples.enum_origin(c.text, _earlier(bound), name) if name else None
            if origin and not _scalars(c.text) and not _DEFAULT.search(c.text):
                paired = cls._attach(bound, binder, origin)
                if not cls.reject_reason(paired):
                    return paired, None
            return bound, reason
        if not c.record and not bound.context:
            if reason in {"literal_mismatch", "option_mismatch"} and parent_examples.optional_flag(c.text, main.text):
                sentences = list(binder.sentences(bound))
                if sentences and len(sentences) <= 3 and not _scalars(c.text):
                    end = sentences[min(1, len(sentences)-1)].span["end"] - main.span["start"]
                    if quote := _source_only(bound, binder, _slice(main, 0, end)):
                        return quote, None
            if reason == "certainty_mismatch" and "自动" in c.text and not _scalars(c.text) and not _fields(c.text):
                sentences = list(binder.sentences(bound))
                if (len(sentences) == 2 and _UNCERTAIN.search(sentences[0].text)
                        and re.search(r"\bautomatically\b|自动", sentences[1].text)
                        and not _UNCERTAIN.search(sentences[1].text) and not _SOURCE_CONNECTIVE.match(sentences[1].text)
                        and (quote := _source_only(bound, binder, sentences[1]))):
                    return quote, None
            if reason == "scalar_mismatch" and (example := _bool_example(bound, binder.question)):
                paired = cls._attach(bound, binder, example)
                if not cls.reject_reason(paired):
                    return paired, None
            if reason in {"literal_mismatch", "identifier_mismatch", "scalar_mismatch"}:
                if origin := _adjacent_origin(bound, binder.question):
                    part, name = origin
                    rest = replace(c, text=c.text.replace(name, " "))
                    if not cls.reject_reason(replace(bound, claim=rest)):
                        return cls._attach(bound, binder, part), None
        if api := cls._api_claim(bound, binder, reason):
            return api, None
        if bound.context:
            return bound, reason
        if reason == "missing_declaration" and c.record:
            fact = c.record.fact
            params = list(_BOOL_PARAMETER.finditer(main.text))
            if (len(params) == 1 and len(_DEFAULT.findall(main.text)) == 1 and params[0][1] == fact.subject
                    and not main.text[:params[0].start()].strip()
                    and not re.search(r"(?im)^(?:only (?:when|for)|仅限|仅在|except|unless)\b", main.text)):
                if params[0][2].lower() != fact.value:
                    return bound, "conflicting_default"
                return replace(bound, typed_default=True), None
            value = parent_equivalence.php_default(main, fact.subject)
            if value is not None:
                if value != fact.value:
                    return bound, "conflicting_default"
                return replace(bound, typed_default=True), None
            if len(_DEFAULT.findall(main.text)) == 1:
                for part in binder.sentences(bound):
                    if parent_equivalence.omitted_default(fact, part.text) and (quoted := _source_only(bound, binder, part)):
                        return quoted, None
        if not c.record and not _ASSIGNMENT.search(c.text):
            if reason == "unverified_default" and not _scalars(c.text):
                if parent_equivalence.command_default(c.text, main):
                    return replace(bound, review_only=True), None
                first = next(binder.sentences(bound), None)
                if first and parent_equivalence.command_purpose(c.text, main, first.text):
                    if quoted := _source_only(bound, binder, first):
                        return quoted, None
            if reason == "option_mismatch" and parent_equivalence.paired_option(c.text, main):
                return replace(bound, review_only=True), None
            if reason == "scalar_mismatch" and parent_equivalence.scalar_equivalent(c.text, main, binder.question):
                return replace(bound, review_only=True), None
            if reason == "scalar_mismatch":
                if composite := _reviewable_context(bound, binder, reason):
                    return composite, None
                matches = [p for p in binder.sentences(bound) if parent_equivalence.argument_sentence(c.text, p.text)]
                if len(matches) == 1 and (quoted := _source_only(bound, binder, matches[0])):
                    return quoted, None
            if reason in {"identifier_mismatch", "literal_mismatch", "scalar_mismatch"}:
                if change := parent_equivalence.changelog(c.text, main):
                    name, end = change
                    row = replace(main, span=_slice(main, 0, end).span)
                    if intro := parent_equivalence.php_origin(row, bound.background, name):
                        return cls._attach(bound, binder, intro), None
                missing = set(_SNAKE_NAME.findall(c.text)) - set(_SNAKE_NAME.findall(main.text))
                if len(missing) == 1:
                    name = next(iter(missing))
                    intro = parent_equivalence.php_origin(main, bound.background, name)
                    rest = re.sub(r"\b" + re.escape(name) + r"\b(?:\(\))?", " ", c.text, flags=re.ASCII)
                    if intro and not cls.reject_reason(replace(bound, claim=replace(c, text=rest))):
                        return cls._attach(bound, binder, intro), None
                    # Without the declaration, offer only the complete direct quotation.
                    if (reason == "identifier_mismatch" and main.title == "PHP " + name
                            and set(_SNAKE_NAME.findall(binder.question)) == {name}
                            and "返回" in c.text and not _scalars(c.text)
                            and not _SNAKE_NAME.search(main.text) and not _CALL.search(main.text)):
                        sentences = list(binder.sentences(bound))
                        if len(sentences) == 1 and re.fullmatch(
                            r"(?:Takes [^.\n]+ and returns|Returns) [^.\n]+\.", sentences[0].text
                        ) and (quoted := _source_only(bound, binder, sentences[0])):
                            return quoted, None
        if reason == "identifier_mismatch" and not c.record:
            names = set(_SNAKE_NAME.findall(c.text))
            flags = _BOOL.findall(c.text)
            if len(names) == len(flags) == 1 and not _ASSIGNMENT.search(c.text):
                name, flag = next(iter(names)), flags[0].lower()
                if (_scalars(c.text) == {("boolean", flag)}
                        and re.search(r"\b" + re.escape(name) + r"\s*(?:为|关闭（|开启（|is\s+)\s*" + flag,
                                      c.text, re.ASCII)
                        and _literal_form(c.text, main.text)
                        and (intro := parent_evidence.boolean_origin(main, bound.background, name, flag))):
                    return replace(cls._attach(bound, binder, intro), boolean_effect=True), None
        if reason == "missing_declaration" and c.record:
            fact = c.record.fact
            declar = parent_evidence.numeric_declaration(main, bound.background, fact.subject)
            if declar:
                value, part = declar
                if value != fact.value:
                    return bound, "conflicting_default"
                if part:
                    bound = cls._attach(bound, binder, part)
                return replace(bound, typed_default=True), None
        if c.record or reason not in {"literal_mismatch", "identifier_mismatch"} or _DEFAULT.search(c.text):
            return bound, reason
        if reason == "literal_mismatch":
            if paired := cls.bind_return(bound, binder):
                return paired, cls.reject_reason(paired)
            if name := parent_evidence.qualified_subject(c.text):
                part = parent_evidence.function_origin(main, bound.background, name)
            else:
                name = parent_evidence.property_subject(c.text)
                part = parent_evidence.property_origin(main, bound.background, name) if name else None
        else:
            names = set(_SNAKE_NAME.findall(c.text))
            if len(names) != 1 or _SNAKE_NAME.search(main.text):
                return bound, reason
            name = next(iter(names))
            part = parent_evidence.function_origin(main, bound.background, name)
        if not part or _scalars(c.text) or _ASSIGNMENT.search(c.text):
            return bound, reason
        rest = replace(c, text=c.text.replace(name, " "))
        if cls.reject_reason(replace(bound, claim=rest)):
            return bound, reason
        paired = cls._attach(bound, binder, part)
        return paired, cls.reject_reason(paired)

    @staticmethod
    def bind_return(bound, binder):
        """Use the syntax declaration, or the adjacent introduction for return sections."""
        c, main = bound.claim, bound.primary[0]
        if (not bound.adaptive or len(bound.primary) != 1 or c.record or bound.context
                or _DEFAULT.search(c.text) or _scalars(c.text)):
            return None
        call = _METHOD_NAME.search(c.text)
        if (not call or _CALL.findall(c.text) != [call[1]] or _CALL.findall(main.title) != [call[1]]
                or set(_METHOD_CALL.findall(main.text)) - {call[1]} or len(_RETURN.findall(main.text)) > 1):
            return None
        # Only the method name may be missing. No argument, option or other
        # literal can borrow evidence from the signature.
        rest = replace(c, text=c.text[:call.start()] + c.text[call.end():])
        if StructuralValidator.reject_reason(replace(bound, claim=rest)):
            return None
        end = main.span["start"]
        for n in range(int(c.labels[0].split(".")[1]) - 1, 0, -1):
            label = f"{main.key}.{n}"
            part = binder.parts.get(label)
            if not part or part.span["end"] != end or _RETURN.search(part.text):
                return None
            end = part.span["start"]
            calls = set(_METHOD_CALL.findall(part.text))
            if calls - {call[1]}:
                return None
            syntax = _SYNTAX.search(part.text)
            if not calls or not (syntax or (_RETURN.match(main.text) and part.span["end"] == main.span["start"])):
                continue
            return StructuralValidator._attach(bound, binder, part)
        return None

    @staticmethod
    def extract_callback(bound, binder):
        """Show both complete sentences, never infer sufficiency from a return value."""
        c, main = bound.claim, bound.primary[0]
        if bound.adaptive and len(bound.primary) == 2 and not c.record and _BOOL.search(c.text):
            branches = parent_evidence.boolean_branches(c.text, *bound.primary)
            if branches:
                name, offsets = branches
                original = _slice(main, *offsets)
                text = name + " " + _verbatim(original)
                if _displayable(text) and not binder.private(text):
                    return replace(bound, claim=replace(c, text=text, notation=()), extract=original)
        if not bound.adaptive or len(bound.primary) != 1 or c.record or _DEFAULT.search(c.text):
            return None
        names, values = _fields(c.text), _scalars(c.text)
        if (len(names) != 1 or len(values) != 1 or _assignments(c.text) or _assignments(main.text)
                or _DEFINITION.search(main.text) or len(_BOOL.findall(main.text)) != 1):
            return None
        kind, flag = next(iter(values))
        if kind != "boolean":
            return None
        start = main.span["start"]
        boundary = (main.version, binder.entries[main.key]["citation"].get("artifact_id"))
        verified = any((*boundary, start - gap, start) in binder.boundaries for gap in (2, 4))
        parts = list(_sentences(main, True) if verified else binder.sentences(bound))
        if len(parts) != 2:
            return None
        first, second = parts
        roles = _PREDICATE.findall(first.text)
        if (len(roles) != 1 or len(_PREDICATE.findall(second.text)) != 1
                or set(_SNAKE_NAME.findall(first.text)) != names
                or not re.search(r"\b" + re.escape(next(iter(names))) + r"\s+" + roles[0] + r"\b", first.text)
                or not re.search(r"\bthe\s+" + roles[0] + r"\s+returns\s+" + flag + r"\b",
                                 second.text, re.ASCII | re.I)):
            return None
        a, b = first.span["start"] - main.span["start"], second.span["end"] - main.span["start"]
        if main.text.strip() != main.text[a:b] or re.search(r"\n\s*\n", main.text[a:b]):
            return None
        return _source_only(bound, binder, _slice(main, a, b))

    @staticmethod
    def extract_method(bound, binder):
        """Replace a mixed claim with the only directly cited sentence naming the call."""
        c = bound.claim
        if len(bound.primary) != 1 or c.record or _scalars(c.text) or _DEFAULT.search(c.text):
            return None
        calls = set(_CALL.findall(bound.primary[0].text)) & set(_SNAKE_NAME.findall(c.text))
        if len(calls) != 1:
            return None
        sentences = [p for p in binder.sentences(bound) if set(_CALL.findall(p.text)) == calls]
        if len(sentences) != 1:
            return None
        return _source_only(bound, binder, sentences[0])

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
        text = subject + _verbatim(sentence)
        if not _displayable(text) or binder.private(text):
            return None
        return replace(bound, claim=replace(c, text=text), extract=sentence)

    @staticmethod
    def reject_reason(bound):
        c, main = bound.claim, bound.primary[0]
        if bound.adaptive and not c.record and _EXAMPLE.fullmatch(c.text):
            return "unverified_example"
        if bound.adaptive and not c.record:
            if parent_examples.is_array_result(c.text, main.text):
                return "ordered_example"
            if parent_examples.enum_default(c.text, main.text) is False:
                return "conflicting_default"
            if len(bound.primary) == 1 and parent_examples.implicit_default(c.text, main.text):
                return "implicit_default"
            if parent_examples.numbered_example(c.text, main.text) is not None:
                return "numbered_example"
            entry = parent_examples.enum_entry(c.text, main.text)
            if entry == "":
                return "conflicting_enum"
            if len(bound.primary) == 1 and entry:
                return "enum_entry"
        if bound.adaptive:
            if error := parent_conditions.condition_error(c.text, main.text):
                return error
            if parent_conditions.has_chain(c.text):
                if not parent_conditions.matched_chain(c.text, bound.primary):
                    return "conflicting_comparison"
                if not parent_conditions.chain_label(c.text, bound.primary):
                    return "missing_chain_label"
            elif error := parent_evidence.comparison_error(c.text, main.text):
                return error
        checked = check_default(c.text, bound.primary, c.record.fact if c.record else None, bound.receipts)
        if checked and checked[0] is not Verdict.SUPPORTED:
            return checked[1]
        passages = bound.primary if bound.adaptive else (*bound.context, *bound.primary)
        # A wrapped qualified name may cross a line, never a paragraph break.
        if bound.adaptive:
            paragraphs = (part for p in passages for part in re.split(r"\r?\n[ \t]*\r?\n", p.text))
            source = "\n\n".join(map(_technical_text, paragraphs))
            if bound.added_origin:
                source = parent_evidence.signature_text(source)
            for typed in _TYPED_CALL.finditer(c.text):
                signature = re.sub(r"\s+", "", typed[0])
                if not any(re.sub(r"\s+", "", m[0]) == signature for m in _TYPED_CALL.finditer(source)):
                    return "signature_mismatch"
        else:
            source = _technical_text("\n".join(p.text for p in passages))
        if (_UNCERTAIN.search(source) and _CERTAIN.search(c.text)
                and not _UNCERTAIN.search(c.text)):
            return "certainty_mismatch"
        if not _literal_form(c.text, source, prose_case=bound.adaptive):
            return "literal_mismatch"
        flags = {m for m in _markers(c.text) if isinstance(m, str) and m.startswith("-") and not _NUMBER.fullmatch(m)}
        if not flags <= _markers(source):
            return "option_mismatch"
        if bound.adaptive:
            cited = set(_SNAKE_NAME.findall(source))
            for p in bound.context:
                cited.update(_SNAKE_NAME.findall(p.text))
            if set(_SNAKE_NAME.findall(c.text)) - cited:
                return "identifier_mismatch"
        if checked:
            return None
        if bound.adaptive and parent_conditions.has_chain(c.text):
            # Index offsets were checked in order on their own row.
            return None if not _scalars(parent_conditions.without_chain(c.text)) else "scalar_mismatch"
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
