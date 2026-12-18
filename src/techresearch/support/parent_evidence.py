"""Restricted evidence patterns for the opt-in parent review path."""
import re

from .default_facts import _DEFAULT, _value

# Match a complete comparison, never a tag or a substring of a longer expression.
_NAME = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*"
_OPERATORS = {
    "<": "小于", "<=": "小于等于", "≤": "小于等于",
    ">": "大于", ">=": "大于等于", "≥": "大于等于",
    "less than": "小于", "less than or equal to": "小于等于",
    "greater than": "大于", "greater than or equal to": "大于等于",
}
_OPERATOR_WORDS = r"(?:less than or equal to|greater than or equal to|less than|greater than)"
_COMPARISON = re.compile(
    rf"(?<![\w./<>=+-])({_NAME})[ \t]*(?:is[ \t]+)?(<=|>=|[<>≤≥]|[小大]于(?:等于)?|{_OPERATOR_WORDS})[ \t]*"
    rf"(-?(?:{_NAME}|\d+(?:\.\d+)?))(?![\w<>]|\.\w)", re.ASCII,
)
_MARKUP = re.compile(r"&(?:lt|gt|#(?:0*6[02]|x0*3[ce]));", re.I)
_UI_LABEL = re.compile(r'[“"]([^“”"\n]{1,32})[”"](?=面板|菜单|选项卡|按钮|标签页)')


def comparisons(text):
    return {(m[1], _OPERATORS.get(m[2], m[2]), m[3]) for m in _COMPARISON.finditer(text)}


def comparison_display(text):
    return _COMPARISON.sub(lambda m: f"{m[1]} {_OPERATORS.get(m[2], m[2])} {m[3]}", text)


def comparison_error(text, primary):
    if _MARKUP.search(text):
        return "unsafe_comparison"
    claimed = comparisons(text)
    if not claimed:
        return None
    if any(re.match(r"\s*(?:[+*/<>=-]|[.]\w)", text[m.end():]) for m in _COMPARISON.finditer(text)):
        return "unsupported_comparison"
    original = {(m[1], _OPERATORS.get(m[2], m[2]), m[3]) for m in _COMPARISON.finditer(primary)
                if not re.match(r"[ \t]*[+*/=-]", primary[m.end():])}
    if claimed <= original:
        return None
    if any(lhs == other and rhs == value for lhs, _, rhs in claimed - original for other, _, value in original):
        return "conflicting_comparison"
    return "unsupported_comparison"


def preserves_labels(text, sentence):
    return all(label in sentence for label in _UI_LABEL.findall(text))


# The title only vetoes mismatches. The declaration must itself be present in
# a delivered interval. No shared title or similar embedding proves identity.
_PROPERTY = re.compile(r"\b[a-z]+(?:-[a-z]+)+\b", re.ASCII)
_INTRO = re.compile(
    r"^(?:(?:Description|Values|描述|值)\s+)?(?:The )?"
    r"([a-z]+(?:-[a-z]+)+)\s*(?:property\b|属性)", re.ASCII,
)
_SIGNATURE = re.compile(
    r"(?m)^[ \t]*((?:[A-Za-z_]\w*\.[ \t]*)+)([A-Za-z_]\w*)[ \t]*"
    r"\((?:[^()\n]|\([^()\n]*\))*\)[ \t]*\r?$", re.ASCII,
)
_BOUNDARY = re.compile(r"(?m)^(?:#{1,6} |[A-Za-z_][\w.]*[ \t]*\(|--\w|[^\n]{1,100}[¶#]\s*$)", re.ASCII)
_QUALIFIED = re.compile(r"\b([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)\(\)", re.ASCII)
_CONDITION = re.compile(r"\b(?:if|when|since|only|unless|except|version|until)\b|[若如仅当则]|版本|条件|除非", re.I | re.ASCII)
_NUMBER = r"(-?\d{1,18}(?:\.\d{1,12})?)"
_PARAM_DEFAULT = re.compile(
    rf"(?:^|[，,]\s*)(?:默认值为\s*|defaults to\s+){_NUMBER}[。.]?$", re.I | re.ASCII,
)
_PROPERTY_DEFAULT = re.compile(rf"(?:^|[.。]\s+)(?:Defaults to |默认值为\s*){_NUMBER}[。.]?$", re.ASCII)


def property_origin(main, background, name):
    if not _PROPERTY.fullmatch(name) or not re.match(re.escape(name) + r"(?:\s|$)", main.title):
        return None
    matches = []
    for part in background:
        if part.key != main.key or (part.span["end"] != main.span["start"]
                                   and main.span["end"] != part.span["start"]):
            continue
        intro = _INTRO.match(part.text.lstrip())
        if intro:
            if intro[1] != name:
                return None
            matches.append(part)
    return matches[0] if len(matches) == 1 else None


def property_subject(text):
    names = set(_PROPERTY.findall(text))
    return next(iter(names)) if len(names) == 1 else None


def qualified_subject(text):
    names = _QUALIFIED.findall(text)
    return names[0] if len(names) == 1 else None


def signature_text(text):
    # For matching only. The prompt and all citation offsets use the original bytes.
    return _SIGNATURE.sub(lambda m: re.sub(r"\.[ \t]+", ".", m[0]), text)


def function_origin(main, background, name):
    """Cross an overlapping child boundary only with a complete, contiguous definition."""
    start = main.span["start"]
    prior = sorted((p for p in background if p.span["start"] < start),
                   key=lambda p: p.span["start"], reverse=True)
    # Stop at another signature or an incomplete/unseen interval. An overlapping
    # excerpt can bridge two adjacent chunks but may not change any text.
    prefix = ""
    for part in prior:
        a, b = part.span["start"], part.span["end"]
        if b < start or a >= start:
            continue
        overlap = min(b - start, len(prefix) + len(main.text))
        if part.text[start-a:start-a+overlap] != (prefix + main.text)[:overlap]:
            return None
        prefix = part.text[:start-a] + prefix
        start = a
        if len(prefix) > 1600:
            break
        signatures = list(_SIGNATURE.finditer(prefix))
        if signatures:
            sig = signatures[-1]
            expected = re.sub(r"[ \t]", "", sig[1]) + sig[2] if "." in name else sig[2]
            if (len(signatures) != 1 or expected != name or sig.end() > len(part.text)
                    or _BOUNDARY.search(prefix[sig.end():]) or _SIGNATURE.search(main.text)
                    or _BOUNDARY.search(main.text)):
                return None
            return part
    return None


def numeric_declaration(main, background, subject):
    """Recognize only an isolated, unconditional numeric definition of this subject."""
    text = main.text.strip()
    if len(_DEFAULT.findall(text)) != 1:
        return None
    sections = list(re.finditer(r"(?m)^([A-Za-z_]\w*)[ \t]+(?:可选|Optional)[ \t]*\r?$", text, re.ASCII))
    if sections:
        if len(sections) != 1 or sections[0][1] != subject:
            return None
        tail = text[sections[0].end():].strip()
        if (not tail or "\n" in tail or _CONDITION.search(tail)
                or re.search(r"[A-Za-z_]\w*[_-]\w*|[A-Za-z_]\w*\s*的", tail, re.ASCII)):
            return None
        if match := _PARAM_DEFAULT.search(tail):
            if re.search(r"[A-Za-z0-9_]", tail[:match.start()]):
                return None
            return _value(match[1]), None
        return None
    if (text.startswith("<number>") and not _CONDITION.search(text)
            and not _PROPERTY.search(text) and not re.search(r"\n\s*\n", text[len("<number>"):].strip())
            and (match := _PROPERTY_DEFAULT.search(text))
            and (origin := property_origin(main, background, subject))):
        return _value(match[1]), origin
    return None


_BOOL_HEAD = re.compile(
    r"bool\s+([A-Za-z_]\w*)\s*=\s*(true|false)\s*(?:🔗)?\s+"
    r"void\s+set_(\w+)\s*\(\s*\w+\s*:\s*bool\s*\)", re.ASCII,
)
_GETTER = re.compile(r"\s*bool\s+(?:is|get)_(\w+)\s*\(\s*\)\s*", re.ASCII)


def boolean_origin(main, background, name, flag):
    """Only an explicit branch can prove behavior. The initializer is not a condition."""
    intro = next((p for p in background if p.key == main.key and p.span["end"] == main.span["start"]), None)
    if not intro:
        return None
    header = intro.text.strip()
    prop = _BOOL_HEAD.match(header)
    if not prop or prop[1] != name or not (prop[3] == name or prop[3].startswith(name + "_")):
        return None
    tail = header[prop.end():].strip()
    getter = _GETTER.match(tail or main.text)
    if not getter or (tail and getter.end() != len(tail)):
        return None
    if getter[1] != prop[3]:
        # A predicate getter may inflect the verb, but cannot change or insert qualifiers.
        verb, _, suffix = name.partition("_")
        if not verb or not suffix or prop[3] != name or getter[1] not in {
            verb + "ed_" + suffix, verb + verb[-1] + "ed_" + suffix,
        }:
            return None
    effect = main.text if tail else main.text[getter.end():]
    paragraph = re.split(r"\r?\n\s*\r?\n", effect.strip(), maxsplit=1)[0]
    paragraph = re.split(r"(?<=。)另见\s|(?<=\.) See also ", paragraph, maxsplit=1)[0]
    condition = re.match(r"(?:If\s+|如果为\s*)(true|false)\s*[,，]", paragraph)
    if not condition or re.search(r"\b\w+_\w+\b", paragraph, re.ASCII):
        return None
    if flag == condition[1] or re.search(r"。否则|[.] Otherwise,\s", paragraph):
        return intro
    return None


def boolean_branches(text, main, declaration):
    """An explicit property and paired accessors can identify an intact two-way condition."""
    if main.key != declaration.key or declaration.span["end"] != main.span["start"]:
        return None
    prop = _BOOL_HEAD.fullmatch(declaration.text.strip())
    if not prop or not re.search(r"\b" + re.escape(prop[1]) + r"\b", text, re.ASCII):
        return None
    pattern = (r"\s*bool\s+get_" + re.escape(prop[3]) + r"\s*\(\s*\)\s+"
               r"(If " + prop[2] + r"\s*,[^.!?\n]+,\s+(?:and\s+)?[^.!?\n]+ otherwise\.)\s*")
    if match := re.fullmatch(pattern, main.text):
        return prop[1], match.span(1)
    return None
