"""Small, local grammar for named facts. Neither questions nor drafts provide evidence."""

import re
from dataclasses import replace

from . import semantic_evidence
from .semantic_evidence import Fact, Verdict, facts, sections

# Keep identifiers opaque, including words like "support" embedded in setting names.
# Unknown words stay in the stream. In particular, a qualifier cannot be erased
# to turn a conditional statement into an unconditional declaration.
_WORDS = {
    "": "the a an is are does do be 了 是 为 的 可以 可 能 运行 选项 手册中",
    "@support": "support supports 支持",
    "@passive": "supported",
    "@compat": "compatible 兼容",
    "@incompat": "incompatible",
    "@not": "not never cannot 不 未 无法 不能 并非",
    "@need": "requires require needs 需要 离不开 依赖",
    "@required": "mandatory required necessary prerequisite 必要条件 前提 必需 不可或缺",
    "@optional": "optional 可选",
    "@default": "default defaults 默认 缺省",
    "@assign": "取值 设为 采用 使用 取 设置成 设置为 值",
    "@true": "true enabled 启用 开启 打开",
    "@false": "false disabled 禁用 关闭 关",
    "@none": "none",
    "@unlimited": "无上限 无限制",
    "@unit毫秒": "毫秒 ms millisecond milliseconds",
    "@unit秒": "秒 second seconds secs sec",
    "@unit分钟": "分钟 minute minutes min mins",
    "@unit小时": "小时 hour hours hr hrs",
    "@unit天": "天 day days",
}
_LEXICON = {alias: symbol for symbol, words in _WORDS.items() for alias in words.split()}
_CHINESE = sorted((s for s in _LEXICON if not s.isascii()), key=len, reverse=True)
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_]*|\d+(?:\.\d+)?|" + "|".join(_CHINESE) + r"|[^\s\x60]")
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_SENTENCE = re.compile(r"[。；;!！?？]|\.(?=\s|$)|\n\s*\n")
_JOIN = re.compile(r"\s+\b(?:and|but)\b\s+|[，,、]|并且|同时|而且|和|以及")
_CONDITIONAL = re.compile(
    r"\b(?:if|unless|when|only|except|may|might|could|example|sometimes|usually|perhaps)\b"
    r"|示例|例如|可能|仅当|仅在|如果|除非|通常|有时",
    re.I,
)


def _tokens(text):
    text = re.sub(r"\b(?:do|does)n['’]t\b", "not", text, flags=re.I)
    return [t for word in _TOKEN.findall(text) if (t := _LEXICON.get(word.lower(), word))]


def _scalar(values):
    while values and values[0] in {"@assign", ":", "：", "=", "to"}:
        values = values[1:]
    if [v.lower() for v in values[:2]] == ["expire", "after"]:
        values = values[2:]
    if len(values) == 1 and values[0] in {"@none", "@true", "@false"}:
        return values[0][1:]
    if values == ["@unlimited"] or [v.lower() for v in values] == ["no", "limit"]:
        return "no limit"
    if values and re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]+)?", values[0]):
        if len(values) == 1:
            return values[0]
        if len(values) == 2 and values[1].startswith("@unit"):
            return values[0] + values[1][5:]
    return None


def _default(tokens, heading):
    pos = tokens.index("@default")
    left, right = tokens[:pos], tokens[pos + 1 :]
    if right[:2] == ["value", "of"]:
        left, right = right[2:3], right[3:]
    elif left[-1:] == ["by"] and not right:
        left, right = left[:1], left[1:-1]
    elif "for" in right and not left:
        idx = right.index("for")
        left, right = right[idx + 1 :], right[:idx]
    elif not left and heading:
        left = [heading]
    if len(left) == 1 and _NAME.fullmatch(left[0]) and (value := _scalar(right)):
        return Fact(left[0], "default", value)


def _binary(tokens):
    # Normalize voice and modality before comparing the two ordered arguments.
    negative = "@not" in tokens
    if negative:
        tokens = tokens.copy()
        tokens.remove("@not")
    if not tokens or not _NAME.fullmatch(tokens[0]):
        return None
    subject, *predicate = tokens
    yes, no = ("no", "yes") if negative else ("yes", "no")
    if negative and "@optional" in predicate:
        return None
    if predicate[:1] in (["option"], ["extension"], ["feature"], ["setting"]):
        predicate = predicate[1:]
    match predicate:
        case ["@support", target] | ["can", "@support", target]:
            return Fact(subject, "supports", yes, target)
        case ["@support", ":", target]:
            return Fact(subject, "supports", yes, target)
        case ["@passive", "by", actor]:
            return Fact(actor, "supports", yes, subject)
        case ["@compat", "with", target] | ["@compat", target]:
            return Fact(subject, "compatible", yes, target)
        case ["@incompat", "with", target]:
            return Fact(subject, "compatible", no, target)
        case ["@need", dependency]:
            return Fact(dependency, "required", yes, subject)
        case ["run", "without", dependency] | ["can", "run", "without", dependency]:
            return Fact(dependency, "required", no, subject)
        case ["@required"] | ["@optional"]:
            return Fact(subject, "required", yes if predicate[0] == "@required" else no)
        case ["@required", "for", target] | [target, "@required"]:
            return Fact(subject, "required", yes, target)
        case ["@optional", "for", target] | [target, "@optional"]:
            return Fact(subject, "required", no, target)
    return None


def relations(text, *, evidence=False, heading=None):
    """Split conjunctions without allowing a condition to leak past a comma."""
    if evidence:
        text = re.sub(r"\bsupport\s+:\s+", "support: ", text)
    for sentence in _SENTENCE.split(text):
        sentence = sentence.strip()
        if not sentence or evidence and _CONDITIONAL.search(sentence):
            continue
        by_default = sentence.lower().startswith("by default,")
        if by_default:
            sentence = sentence[len("by default,") :]
        previous = None
        subjects = []
        for part in _JOIN.split(sentence):
            words = _tokens(part)
            if not words:
                continue
            # Named examples in a class-wide negative ("... like X or Y
            # don't support Z") share a predicate, never a positive option.
            if "like" in words and "@not" in words and "or" in words:
                group = words[words.index("like") + 1 :]
                if len(group) == 6 and group[1] == "or" and group[3:5] == ["@not", "@support"]:
                    subjects.append(group[0])
                    words = group[2:]
            if previous and previous.relation in {"supports", "compatible"}:
                if len(words) == 1 and _NAME.fullmatch(words[0]):
                    yield replace(previous, target=words[0])
                    continue
                if words[0] in {"@not", "@support", "@compat"}:
                    words.insert(0, previous.subject)
            if len(words) == 1 and _NAME.fullmatch(words[0]):
                subjects.append(words[0])
                continue
            if by_default and words:
                words.insert(1, "@default")
            # A parenthesized default belongs to the immediately preceding setting.
            if words[-4:] in (["on", "by", "@default", ")"], ["off", "by", "@default", ")"]):
                if words[-6:-4] == ["setting", "("] and len(words) >= 7:
                    words = [words[-7], "@default", "@true" if words[-4] == "on" else "@false"]
            fact = _default(words, heading) if "@default" in words else _binary(words)
            previous = fact
            if fact and (not fact.target or _NAME.fullmatch(fact.target)):
                yield fact
                if fact.relation in {"supports", "compatible"} and (
                    not evidence or "like" in part.split()
                ):
                    for name in subjects:
                        if _NAME.fullmatch(name):
                            yield replace(fact, subject=name)
            subjects.clear()


def _evidence(quote):
    yield from relations(quote, evidence=True)
    for subject, body in sections(quote):
        yield from facts(subject, body)
        # Only explicit standalone declarations can inherit a section heading.
        # These additional forms are not eligible for automatic completion.
        if re.search(r"(?im)^Only (for|when)\b|^Example", body):
            continue
        for clause in _SENTENCE.split(body):
            if clause.strip().startswith(("Default:", "Default is ")):
                yield from relations(clause, evidence=True, heading=subject)


def valid(text, quote, *, local_defaults=()):
    if not semantic_evidence.valid(text, quote, parsed=True):
        return False
    claims = list(relations(text))
    # Scope obligations to their clause, even when another clause already
    # has a verified requirement.
    for part in _JOIN.split(text):
        if not semantic_evidence.required(part, quote) and not any(
            f.relation == "required" for f in relations(part)
        ):
            return False
    if not claims:
        return True
    evidence = set(_evidence(quote))
    evidence.update(local_defaults)
    for claim in claims:
        if claim.relation == "required" and not claim.target:
            # A bare necessity claim can only refer to an unambiguous requirement.
            options = {
                f for f in evidence if f.relation == "required" and f.subject == claim.subject
            }
            if len(options) != 1 or next(iter(options)).value != claim.value:
                return False
        elif claim.check(evidence) is not Verdict.SUPPORTED:
            return False
    return True
