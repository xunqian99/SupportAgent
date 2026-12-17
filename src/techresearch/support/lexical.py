"""Language-independent technical names alongside ordinary search terms."""

import hashlib
import re

import jieba

jieba.setLogLevel("ERROR")

# ASCII boundaries deliberately allow a name to sit directly next to CJK text.
_NAME = re.compile(r"(?<!\w)(?:--\w+(?:-\w+)*|[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*)", re.ASCII)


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
