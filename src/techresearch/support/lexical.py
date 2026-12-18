"""Language-independent technical names alongside ordinary search terms."""

import hashlib
import re

import jieba

jieba.setLogLevel("ERROR")

# ASCII boundaries deliberately allow a name to sit directly next to CJK text.
_NAME = re.compile(r"(?<!\w)(?:--\w+(?:-\w+)*|[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*)", re.ASCII)
_SYMBOL = re.compile(r"@\{-[1-9]\d{0,5}\}|(?<![\w.-])[A-Z][A-Z0-9]{2,31}(?![\w-]|\.\w)", re.ASCII)


def parent_literals(text: str) -> list[str]:
    """Case-sensitive hints for selection, independent of the persisted lexical index."""
    return list(dict.fromkeys(_SYMBOL.findall(text)))


def passage_literals(text: str, requested) -> set[tuple[str, int]]:
    """Distinguish a synopsis from a passage with repeated exact occurrences."""
    result = set()
    for match in _SYMBOL.finditer(text):
        name = match[0]
        if name in requested:
            result.add((name, 2 if (name, 1) in result else 1))
    return result


def asks_for_notation(text: str) -> bool:
    return bool(re.search(r"简写|短写|缩写|记法|\b(?:shorthand|notation|abbreviation)\b", text, re.I))


def identifiers(text: str) -> list[str]:
    """Keep qualified names, options, snake_case and mixed-case symbols whole."""
    names = {}
    for match in _NAME.finditer(text):
        name = match.group()
        if (name.startswith("--") or "." in name or ("_" in name and name.strip("_"))
                or re.search(r"[a-z][A-Z]", name)):
            names[name.lower()] = None
    return list(names)


def identifier_terms(text: str) -> list[str]:
    # PostgreSQL's simple parser splits punctuation a second time. Each name
    # gets one bounded alphanumeric lexeme, even for a long qualified name.
    return ["sidv1" + hashlib.blake2s(name.encode(), digest_size=16).hexdigest()
            for name in identifiers(text)]


def legacy_terms(value: str) -> str:
    return " ".join(word for word in jieba.cut_for_search(value.lower()) if re.search(r"\w", word))


def tokenize(value: str) -> str:
    return " ".join([legacy_terms(value), *identifier_terms(value)])
