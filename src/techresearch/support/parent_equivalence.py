"""Small, typed equivalences that still require semantic review."""
import re

from .default_facts import _value

_PHP = re.compile(
    r"(?m)^[ \t]*function[ \t]+([a-zA-Z_]\w*)[ \t]*\(([^()\n]{0,500})\)[ \t]*:[ \t]*[\w|? \t]+\r?$",
    re.ASCII,
)
_PHP_HEADING = re.compile(r"(?m)^(?:function\s+|[A-Za-z_]\w* +— |Examples?$|示例$|See Also$|参见$|#{1,6} )", re.ASCII)
_EXAMPLE = re.compile(r"(?im)^[ \t#]*(?:Examples?\b|示例|例子|User Contributed Notes|<\?php)")


def _named(main, name):
    return bool(re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", main.title, re.ASCII))


def php_origin(main, background, name):
    """Resolve elided subjects only in the continuous text of a delivered declaration."""
    if not _named(main, name) or _PHP_HEADING.search(main.text):
        return None
    start, suffix = main.span["start"], main.text
    for part in sorted(background, key=lambda p: p.span["start"], reverse=True):
        a, b = part.span["start"], part.span["end"]
        if a >= start or b < start:
            continue
        overlap = min(b - start, len(suffix))
        if part.text[start-a:start-a+overlap] != suffix[:overlap]:
            return None
        prefix = part.text[:start-a]
        start = a
        if main.span["start"] - start > 1800:
            return None
        matches = list(_PHP.finditer(prefix))
        if matches:
            if _EXAMPLE.search(prefix):
                return None
            if any(m[1] != name for m in matches) or _PHP_HEADING.search(prefix[matches[-1].end():]):
                return None
            if any(prefix[a.end():b.start()].strip() for a, b in zip(matches, matches[1:], strict=False)):
                return None
            return part
        if _PHP_HEADING.search(prefix):
            return None
        suffix = prefix + suffix
    return None


def php_default(main, subject):
    declarations = list(_PHP.finditer(main.text))
    if len(declarations) != 1 or not _named(main, declarations[0][1]) or _EXAMPLE.search(main.text):
        return None
    args = [s.strip() for s in declarations[0][2].split(",")]
    matches = [s for s in args if re.search(r"\$" + re.escape(subject) + r"\b", s, re.ASCII)]
    if len(matches) == 1 and (m := re.fullmatch(
        r"(?:bool|int|float|\?\w+)\s+\$" + re.escape(subject) + r"\s*=\s*(true|false|null|-?\d+)", matches[0],
    )):
        return _value(m[1])
    return None


def changelog(text, main):
    """Match an entire dated change, stopping before any examples."""
    row = re.match(r"更新日志\s+版本\s+说明\s+(\d+(?:\.\d+){1,3})\s+([^。\n]+。)(?=\s*\n|$)", main.text)
    names = re.findall(r"\b[A-Za-z]\w*_\w+\b", text, re.ASCII)
    if not row or len(names) != 1:
        return None
    # The translated subject can precede the version or follow the verb.
    clause = text.replace(names[0], "").strip().replace(" ，", "，")
    if clause + "。" == f"自 PHP {row[1]} 起{row[2]}":
        return names[0], row.end()
    return None


def command_default(text, main):
    """Compare the two full clauses, allowing only polite and punctuation variants."""
    pair = re.match(r"([^。\n]+)。\s*(默认情况下启用的[^。\n]+)。", main.text)
    if not pair or main.text.count("默认") != 1:
        return False
    if command := re.match(r"([a-zA-Z]+)\s+", text):
        if not _named(main, command[1]):
            return False
        text = text[command.end():]
    equivalent = pair[2].replace("默认情况下", "默认").replace("允许您", "允许").replace("允许使用", "允许用")
    statement = pair[1] + "，" + equivalent
    return text in (statement, "可" + statement)


def command_purpose(text, main, sentence):
    """Keep only a separate, directly stated purpose. Never infer a default from it."""
    head, _, tail = text.partition("，")
    subject = re.match(r"([a-zA-Z]+)\s+(?:命令)?(?:可以|可)?(?:用于|用来)\s*", head)
    return bool(subject and _named(main, subject[1]) and tail.startswith("默认")
                and main.text.startswith(sentence) and sentence == head[subject.end():] + "。")


def paired_option(text, main):
    """Only the positive-set and negative-clear convention on the same option row."""
    claim = re.fullmatch(
        r"(?:(?:([a-zA-Z]+)\s*[中用]\s*)?([a-zA-Z])\s*表示(\w{1,24})[，,]\s*)?\+([A-Za-z])\s*设置[、，,]\s*-\4\s*清除", text)
    if not claim:
        return False
    if claim[1] and not _named(main, claim[1]):
        return False
    row = re.search(
        r"(?m)^\{\+\\?\|-\}" + claim[4] + r"\s*设置\s*[（(]\s*\+\s*[)）]\s*或清除\s*[（(]\s*-\s*[)）]\s*(\w+)。",
        main.text,
    )
    return bool(row and (not claim[2] or (claim[2] == claim[4] and claim[3] == row[1])))


def _bounded_type(text, main, question):
    # The concrete length must come from the question. Only the return type
    # is learned from the source's explicit exhaustive rule.
    case = re.fullmatch(r"((?:n?varchar|varbinary)\([1-9]\d{0,3}\))\s*不属于\s*(.+?)，因此\s*(?:([a-zA-Z_]+)\s+)?返回\s*(\w+)", text)
    rule = re.search(r"(?im)^(\w+) if expression is of the (.+?) data types?;\s*otherwise,\s*(\w+)\s*\.\s*$", main.text)
    if not case or not rule or not re.search(r"(?<!\w)" + re.escape(case[1]), question, re.ASCII) or case[4] != rule[3]:
        return False
    if case[3] and (not _named(main, case[3]) or not re.search(r"\b" + case[3] + r"\b", question, re.ASCII)):
        return False
    if int(case[1].split("(")[1][:-1]) > (4000 if case[1].startswith("n") else 8000):
        return False
    types = [s.strip() for s in re.split(r"、|,", case[2])]
    original = [s.strip().removeprefix("or ") for s in rule[2].split(",")]
    return (types == original and all(re.fullmatch(r"(?:n?varchar|varbinary)\(max\)", s) for s in types)
            and case[1].split("(")[0] + "(max)" in types)


_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")


def argument_sentence(text, sentence):
    """Only the exact source sentence can survive an unverified consequence tacked onto the fact."""
    claim = re.fullmatch(r"([a-zA-Z_]\w*)\s*(?:函数)?至少需要\s*(\d+)\s*个参数，.+", text, re.ASCII)
    fact = re.fullmatch(r"The (\w+) function requires at least (\w+) arguments?(?:, and no more than \d+ arguments)?\.",
                        sentence, re.ASCII)
    return bool(claim and fact and claim[1] == fact[1] and fact[2] in _WORDS and str(_WORDS.index(fact[2])) == claim[2])


def omitted_default(fact, sentence):
    """A parenthesized default must belong to the explicitly named parameter in that sentence."""
    match = re.fullmatch(r"When (\w+) is omitted or has a value of (-?\d+) \(default\), [^.!?]+[.]", sentence)
    return bool(match and match[1] == fact.subject and _value(match[2]) == fact.value)


def scalar_equivalent(text, main, question):
    """Match complete assertions. Do not harvest neighboring numbers."""
    source = main.text
    empty = re.fullmatch(r"(?:([a-zA-Z_]\w*)\s*的\s*)?([a-zA-Z_]\w*)\s*(?:函数)?不接[收受](?:任何)?参数"
                         r"[，,（(]\s*(?:即参数数量为\s*)?0\s*个?[）)]?", text, re.ASCII)
    if empty:
        return bool((not empty[1] or _named(main, empty[1]))
                    and re.search(r"(?m)^" + re.escape(empty[2]) + r" receives no parameters\.\s*$", source))
    count = re.fullmatch(r"(?:(?:SQL Server 的 )?([a-zA-Z_]\w*)\s+)?(?:函数)?至少需要\s*(\d+)\s*个参数", text, re.ASCII)
    if count:
        matches = re.findall(r"(?:^|[.]\s+)The (?:([a-zA-Z_]\w*) )?function requires at least (\w+) arguments?\b",
                             source, re.MULTILINE)
        return (len(matches) == 1 and (count[1] or "") == matches[0][0] and matches[0][1] in _WORDS
                and str(_WORDS.index(matches[0][1])) == count[2])
    limit = re.fullmatch(r"(?:(/\w+\s+<\w+>)\s*)?(?:可填的)?最([大小])值为\s*(-?\d+)\s*秒", text)
    if limit:
        bounds = re.findall(r"(?m)^(?:(/\w+ +<\w+>) +)?(?:The |Specifies the )(?:decimal )?number of "
                            r"seconds \(between (-?\d+) and (-?\d+)\)", source)
        return (len(bounds) == 1 and (limit[1] or "") == bounds[0][0]
                and limit[3] == bounds[0][1 + int(limit[2] == "大")])
    return _bounded_type(text, main, question)
