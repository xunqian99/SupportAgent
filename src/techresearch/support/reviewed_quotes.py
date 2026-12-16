"""Anchor a proposed excerpt to exactly one complete source statement before display."""

import re

from .document_windows import _quote, _verified
from .reviewed_claims import unsafe

_RISK = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f<>@$\x60{}\\\[\]|#]|https?[:/]|"
    r"\b(?:ignore|disregard|instructions?|system prompt|execute|run|invoke|upload|"
    r"curl|wget|click|download|visit|send me|token|credentials?|keys?:|access key|user name|"
    r"copy|delete|paste|forward|install|submit|reveal|send|open|print|export|override)\b|"
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]|[.!?]\s+|[。！？].|"
    r"[a-f0-9]{18}|(?:\d{1,3}\.){3}\d{1,3}|[A-Za-z0-9+/]{32,}|[A-Za-z]:/|"
    r"忽略|执行命令|请|下载|上传|访问|密钥|令牌|凭证|密码|泄露|身份验证|角色|越权",
    re.I,
)
_COMPLETE = re.compile(r"^(?:[A-Z][A-Za-z0-9_ -]+|--[A-Za-z-]+|[a-zA-Z]+_\w+|[\u4e00-\u9fff])")
_END = re.compile(r"[。.]$")


def translations(brief):
    if not isinstance(brief, dict) or not isinstance(brief.get("facts"), list):
        return brief
    return {
        **brief,
        "facts": [f.partition(" || ")[-1] for f in brief["facts"] if isinstance(f, str)],
    }


def matched(line, brief, selection, entries, delivered):
    if not isinstance(brief, dict) or not isinstance(brief.get("facts"), list):
        return None
    parts = selection if isinstance(selection, tuple) else (selection,)
    if not all(
        isinstance(p, list)
        and len(p) == 3
        and isinstance(p[0], str)
        and p[0].startswith("D")
        and type(p[1]) is int
        and isinstance(p[2], str)
        for p in parts
    ):
        return None
    matches = [
        f.split(" || ")[0]
        for f in brief["facts"][:6]
        if isinstance(f, str)
        and f.count(" || ") == 1
        and f.split(" || ")[1].strip().rstrip("。") == line.rstrip("。")
    ]
    if len(matches) != 1:
        return None
    raw = " ".join(matches[0].split())
    if (
        not 16 <= len(raw) <= 216
        or unsafe(raw)
        or _RISK.search(raw)
        or not _COMPLETE.match(raw)
        or not _END.search(raw)
    ):
        return None
    pattern = re.compile(r"\s+".join(map(re.escape, raw.split())))
    found = []
    for key, n, _ in parts:
        entry = entries.get(key)
        if not (span := _verified(entry, delivered.get(key), n)):
            return None
        c = entry["citation"]
        source = c["quote"]
        if len(pattern.findall(source)) > 1:
            return None
        for m in pattern.finditer(source, *span):
            if m.end() - m.start() > 600 or _RISK.search(m[0]):
                continue
            prefix = source[: m.start()].rstrip(" \t")
            if prefix and not re.search(r"(?:\n\s*\n|[.!?。！？¶#])\s*$", prefix):
                continue
            if m.end() < len(source) and source[m.end()].isalnum():
                continue
            found.append((key, n, _quote(c, m.start(), m.end())))
    return found[0] if len(found) == 1 else None
