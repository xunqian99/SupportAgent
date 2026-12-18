"""Match local document conditions before offering a claim for semantic review."""
import re

from .default_facts import _DEFAULT, _value

_OPTION = re.compile(r"(?m)^[ \t]*(-{1,2}[A-Za-z][\w-]*)[ \t]*\r?$", re.ASCII)
_COMMAND = re.compile(r"(?<![\w-])[A-Z]\w*-[A-Z]\w*(?![\w-])", re.ASCII)
_PRONOUN = re.compile(r"\bthis\s+(?:cmdlet|command)\b|[此该]\s*(?:cmdlet|命令)", re.I | re.ASCII)
_BREAK = re.compile(r"(?m)^(?:#|[^\n]{1,90}[#¶]$|参数属性|参数集|示例|Examples?\b|Syntax\b|语法)")


def option_span(claim, text):
    """A verbatim sentence can inherit only the nearest matching, in-scope option."""
    options = list(_OPTION.finditer(text))
    if not options:
        return None
    option = options[-1]
    if _BREAK.search(text[option.end():]):
        return None
    token = re.escape(option[1])
    if not option[1].startswith("--"):
        token = "-?" + re.escape(option[1][1:])
    if re.search(r"(?<![\w-])" + token + r"(?![\w-])", claim, re.ASCII):
        return option.span(1)
    return None


def command_origin(claim, previous, main):
    """One consecutive passage may name a command or option but never supply a scalar."""
    commands = set(_COMMAND.findall(claim))
    if len(commands) != 1 or _COMMAND.search(main) or _OPTION.search(main) or _BREAK.match(main.strip()):
        return False
    if set(_COMMAND.findall(previous)) != commands:
        return False
    if match := option_span(claim, previous):
        return bool(_COMMAND.search(previous[match[1]:]))
    return bool(_PRONOUN.search(main) and re.search(r"\bcmdlet\b|命令", previous, re.I | re.ASCII)
                and not _OPTION.search(previous) and not _BREAK.search(previous.strip()))


def local_default(text, subject):
    """Only a literal default sentence immediately under one option heading may assign a value."""
    options = list(_OPTION.finditer(text))
    if len(options) != 1 or options[0][1].lstrip("-") != subject:
        return None
    block = text[options[0].end():].strip()
    if "\n" in block or len(_DEFAULT.findall(block)) != 1:
        return None
    for sentence in re.split(r"。|(?<=\.)\s+", block):
        match = re.fullmatch(r"(?:默认值[为是]|(?:The )?default value is)\s*(-?\d+(?:\.\d+)?)\.?",
                             sentence.strip(), re.I)
        if match:
            if re.search(r"仅在|仅限|如果|除非|版本|\b(if|only|when|unless|version)\b",
                         block[:block.index(sentence)], re.I | re.ASCII):
                return None
            return _value(match[1])
    return None


_INTERVAL = re.compile(r"\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\]")
_RANGE_NAME = re.compile(r"(?:参数\s*)?(\w+)\s*(?:被)?(?:限制在|限定在|范围是|范围为|的范围为)", re.ASCII)
_FILL = re.compile(r"\b(?:never|not|cannot|doesn't)\s+(?:be\s+)?fill(?:s|ed)?\s+with\s+zeros?\b", re.I)


def condition_error(claim, source):
    if re.search(r"(?:用|以)\s*(?:零|0)\s*填充", claim) and _FILL.search(source):
        return "conflicting_fill"
    match = _INTERVAL.search(claim)
    if match and re.search(r"范围|区间|\brange\b", claim, re.I):
        name = _RANGE_NAME.search(claim[:match.start()])
        for sentence in re.split(r"[。\n]|(?<=\.)\s+", source):
            if match.groups() in _INTERVAL.findall(sentence):
                if not name or re.search(r"\b" + re.escape(name[1]) + r"\b", sentence, re.ASCII):
                    return None
        return "conflicting_range"
    return None


# Only the indexed, two-sided expression is rendered as plain text. A third
# operator, markup or arbitrary code is still rejected by the display filter.
_INDEX = r"[a-zA-Z_]\w*\[\s*\w+\s*(?:-\s*\d+)?\s*\]"
_CHAIN = re.compile(rf"(?<![\w.])({_INDEX})\s*(<=|<|≤)\s*(\w+)\s*(<=|<|≤)\s*({_INDEX})", re.ASCII)
_CHOICE = re.compile(r"""(\w+)\s*=\s*['"‘“](\w+)['"’”]""", re.ASCII)


def has_chain(text):
    return bool(_CHAIN.search(text))


def without_chain(text):
    return _CHAIN.sub("", text)


def display_chain(text):
    return _CHAIN.sub(lambda m: m[0].replace("<=", "≤").replace("<", "小于"), text)


def chain_label(text, passages):
    choices = _CHOICE.findall(text)
    if len(choices) != 1:
        return False
    name, value = choices[0]
    return any(re.search(r"\b" + re.escape(name) + r"\b", p.text, re.ASCII)
               and re.search(r"\b" + re.escape(value) + r"\b", p.text, re.ASCII) for p in passages)


def matched_chain(text, passages):
    chains = list(_CHAIN.finditer(text))
    choices = _CHOICE.findall(text)
    rest = without_chain(text)
    if len(chains) != 1 or len(choices) != 1 or re.search("[<>≤≥]", rest):
        return False
    if re.match(r"\s*[+*/=\[\]-]", text[chains[0].end():]):
        return False
    _, value = choices[0]
    pattern = re.compile(r"^\s*['‘]?" + re.escape(value) + r"['’]?\s+(" + _CHAIN.pattern + r")\s*$", re.ASCII)
    rows = [m[1] for p in passages for line in p.text.splitlines() if (m := pattern.fullmatch(line))]

    def compact(s):
        return re.sub(r"\s+", "", s).replace("≤", "<=")

    return len(rows) == 1 and compact(rows[0]) == compact(chains[0][0])


def optional_result(claim, source):
    """Require one named result and its own explicit boolean condition in the same entry."""
    field = re.match(r"^(\w+)\s+[\w ]+, optional\s*\n", source.strip(), re.ASCII)
    flags = re.findall(r"\bOnly provided if (\w+) is (True|False)\.", source, re.ASCII)
    if not field or len(flags) != 1 or source.count(", optional") != 1:
        return False
    flag, value = flags[0]
    return (set(re.findall(r"\b\w+_\w+\b", claim, re.ASCII)) == {field[1], flag}
            and bool(re.search(r"\b" + re.escape(flag) + r"\s*(?:为|=|is)\s*" + value + r"\b", claim, re.ASCII)))


def range_sentence(claim, source, sentences):
    """Prefer the intact interval statement over borrowing a value from the formula below."""
    match = re.fullmatch(r"(\w+\.\w+)\s*的(?:参数)?\s*(\w+)\s*被?限制在范围\s*" + _INTERVAL.pattern + r"\s*内",
                         claim, re.ASCII)
    if not match or not re.search(r"\b" + re.escape(match[1]) + r"\s*\(", source, re.ASCII):
        return None
    hits = [s for s in sentences if _INTERVAL.findall(s.text) == [match.groups()[2:]]
            and re.match(r"参数\s*" + re.escape(match[2]) + r"\s*被?限制在范围", s.text)]
    return hits[0] if len(hits) == 1 else None


def named_choice(claim, title, sentence):
    """A preceding command option and an explicit default allow quoting only the default sentence."""
    names = set(_COMMAND.findall(claim))
    options = re.findall(r"(?<![\w-])-[A-Z]\w+", claim, re.ASCII)
    choice = re.search(r"默认(?:使用|值[是为])\s*([A-Z][A-Z0-9]+)\s*$", claim, re.ASCII)
    return (len(names) == len(options) == 1 and names == set(_COMMAND.findall(title)) and choice is not None
            and re.search(r"默认值[是为]\s*" + re.escape(choice[1]) + r"[。.]$", sentence)
            and not _COMMAND.search(sentence))
