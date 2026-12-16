"""Local clause checks for the high-quality manual renderer.

Use the verified passage only. Changes to wording still pass the ordinary
scope, subject, measurement, private-value and citation checks.
"""

import re

_SENTENCE = re.compile(r"[。;；!?]|\.(?=\s|$)|\n\s*\n")
_TERM = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*")
_STATE = re.compile(r"^([A-Za-z][A-Za-z0-9_ -]{1,60}?)\s*(?:表示|指的是|是指|意为|意味着)")
_CAUTION = re.compile(r"(?:必须|须|务必)(?:非常|格外|特别)?(?:小心|谨慎)(?=。?$)")
_ONLY = re.compile(r"\bonly (?:(?:be )?(?P<action>[a-z]+ed|sent) )?(?:when|if|for|on|with)\b", re.I)
_NEGATIVE = re.compile(r"缺少|缺乏|缺失|并未|没有|不具备|无|未|没|不")
_PRESENT = re.compile(r"(?:当前|目前|此时|暂时|现阶段)(?:并未|没有|未)")
_TOGGLE = re.compile(
    r"(?:只有在?|唯有在?|只(?:能)?在|仅(?:能)?在)(开启|启用|打开|关闭|禁用)([^，。]{1,32}?)时"
)
_SWITCH = re.compile(r"\b(enabled|disabled|turned on|turned off)\b", re.I)
_NEGATIVE_SOURCE = re.compile(r"\b(?:not|no|never|without|cannot|lacks?)\b", re.I)
_ACTIVITY = {
    "printing": "打印",
    "executing": "执行",
    "processing": "处理",
    "running": "运行",
    "downloading": "下载",
    "uploading": "上传",
    "recording": "记录|录制",
    "sending": "发送",
    "receiving": "接收",
    "writing": "写入",
    "reading": "读取",
    "playing": "播放",
    "transferring": "传输",
    "rendering": "渲染",
}
_ACTION = {
    "allowed": "允许|许可",
    "accepted": "接受|允许|接收",
    "affected": "影响|受限",
    "enabled": "启用|生效|开启",
    "disabled": "禁用|关闭",
    "supported": "支持",
    "used": "使用|采用",
    "executed": "执行",
    "sent": "发送",
    "applied": "应用|适用",
    "rejected": "拒绝|驳回",
    "loaded": "加载|载入",
    "saved": "保存|存储",
    "required": "需要|要求|必须",
    "displayed": "显示|展示",
    "returned": "返回",
}
_OWNER = {
    "device": "设备",
    "computer": "计算机|电脑",
    "host": "主机",
    "user": "用户",
    "account": "账户|账号",
    "server": "服务器|服务端",
    "machine": "机器|计算机",
}


def _sentences(source):
    return [" ".join(s.split()) for s in _SENTENCE.split(source) if s.strip()]


def wording(question, statement, source):
    """Distinguish a present-tense definition and a warning from live facts and mandates."""
    if (now := _PRESENT.search(statement)) and (state := _STATE.match(statement)):
        if (
            state[1] not in question
            or len(_PRESENT.findall(statement)) != 1
            or re.search(
                r"现场|本次|本轮|这台|我们|你们|该实例|实际|日志|监控|现在|从未|不会|并非",
                statement,
            )
        ):
            return None
        label = re.escape(state[1])
        definitions = [s for s in _sentences(source) if re.search(rf"(?:^|: ){label} *: ", s)]
        if len(definitions) == 1:
            sentence = definitions[0]
            action = re.search(
                rf"{label} *: [^:]*\b(?:not currently|currently not) ([a-z]+)\b", sentence
            )
            if (
                action
                and action[1] in _ACTIVITY
                and re.fullmatch(
                    rf"(?:在|正在)?(?:{_ACTIVITY[action[1]]})[\u4e00-\u9fff]{{0,12}}。?",
                    statement[now.end() :],
                )
                and not re.search(r"\b(?:if|unless|except|or|may|might)\b", sentence, re.I)
            ):
                return statement.replace("当前", "此时", 1)
        return None
    if (
        _CAUTION.search(statement)
        and re.search(r"可能|容易|易造成|易导致", statement)
        and not re.search(r"不|未|并|或|除非|无需|无须|同时|禁止|必须先|总是", statement)
    ):
        names = set(_TERM.findall(statement))
        for sentence in _sentences(source):
            if (
                names
                and names <= set(_TERM.findall(sentence))
                and re.search(r"\b(?:be (?:very )?careful|use caution)\b", sentence, re.I)
                and re.search(r"\b(?:can|may|might|could)\b", sentence, re.I)
                and not _NEGATIVE_SOURCE.search(sentence)
                and not re.search(r"\b(?:unless|except|example)\b", sentence, re.I)
            ):
                return _CAUTION.sub("应谨慎", statement)
    return statement


def _toggle_condition(m, statement, source):
    """An on/off prerequisite must have an explicit, unambiguous direction."""
    subjects = set(_TERM.findall(statement[: m.start()]))
    guard_terms = set(_TERM.findall(m[2]))
    if not subjects and not guard_terms:
        return None
    enabled = m[1] in {"开启", "启用", "打开"}
    matches = []
    for sentence in _sentences(source):
        only = _ONLY.search(sentence)
        if not only or not subjects <= set(_TERM.findall(sentence[: only.start()])):
            continue
        condition = sentence[only.end() :]
        switches = _SWITCH.findall(condition)
        if (
            not guard_terms <= set(_TERM.findall(condition))
            or _NEGATIVE_SOURCE.search(sentence)
            or re.search(r"\b(?:unless|except|or|and|example|provided)\b", sentence, re.I)
            or len(switches) != 1
        ):
            return False
        matches.append((switches[0].lower() in {"enabled", "turned on"}) == enabled)
    return matches == [True]


def necessary_condition(statement, source):
    """For technical names in both halves require a single, aligned condition."""
    if toggle := _TOGGLE.search(statement):
        return _toggle_condition(toggle, statement, source)
    claim = re.search(r"(?:只有|仅在|只在|唯有)([^。]{1,75}?)才", statement)
    if not claim:
        return None
    subject_clause = re.split(r"[。；，,]", statement[: claim.start()].rstrip("，, "))[-1]
    if re.match(r"^(?:必须|应当|应|需要)?\s*[a-z]+\s*$", subject_clause) and re.match(
        r"在?被\s*[a-z]+ed\s*时?$", claim[1]
    ):
        # An already validated verb and participle refer to the same action.
        return None
    subjects = set(_TERM.findall(subject_clause))
    required = set(_TERM.findall(claim[1]))
    if not required or not subjects:
        return None
    if re.search(r"并非|不|除非|未|或者|无效", statement[claim.start() :]):
        return False
    matches = []
    for sentence in _sentences(source):
        only = _ONLY.search(sentence)
        if not only:
            continue
        subject = sentence[: only.start()]
        condition = sentence[only.end() :]
        if not subjects <= set(_TERM.findall(subject)):
            continue
        if re.search(
            r"\b(?:not|never|no|neither|unless|except|or|and|example|might|provided|without)\b",
            sentence,
            re.I,
        ):
            return False
        if verb := only["action"]:
            if not re.search(r"\b(?:is|are|be|will|can|may) $", subject, re.I):
                return False
            if verb not in _ACTION or not re.search(_ACTION[verb], statement[claim.end() :]):
                return False
        matches.append(required <= set(_TERM.findall(condition)))
    return len(matches) == 1 and matches[0]


def possessive_operation(acronym, statement, source):
    """A plain trailing s must introduce the same operation, never a different protocol."""
    if not acronym.isupper():
        return False
    operation = re.search(rf"\b{re.escape(acronym)}\s*的\s*([a-z][a-z0-9_]+)", statement)
    return bool(
        operation
        and re.search(rf"\b{acronym}(?:['’]?s) {operation[1]}\b", " ".join(source.split()))
    )


def same_condition(statement, source):
    """Compare the polarity of an explicit string condition before considering its effect."""
    claim = re.search(r"\b([a-z][a-z0-9_]+)\s*(?:设(?:置)?)?(不?为)空字符串时", statement)
    if not claim:
        return True
    matches = []
    for sentence in _sentences(source):
        condition = re.search(
            rf"\b(?:if|when) {re.escape(claim[1])} is (not )?(?:set to )?(?:the |an )?empty string\b",
            sentence,
        )
        if condition:
            if re.search(r"\b(?:except|unless|or|and|example|never)\b", sentence, re.I):
                return False
            matches.append(bool(condition[1]) == (claim[2] == "不为"))
    return len(matches) == 1 and matches[0]


def enabled_precondition(statement, source):
    """Check a negative consequence against the preceding operation and its exception."""
    guard = re.search(
        r"未(?:启用|开启)\s*([A-Za-z][A-Za-z0-9_.]+)\s*时(?:不会|不|无)(?:有任何效果|生效|起作用|效)",
        statement,
    )
    if not guard:
        return True
    terms = set(_TERM.findall(statement[: guard.start()]))
    if not terms:
        return True
    sentences = _sentences(source)
    for i, sentence in enumerate(sentences):
        if not re.fullmatch(
            r"(?:This|It) (?:has no|will have no|(?:will not|won['’]t) have any) effect unless "
            + re.escape(guard[1])
            + r" is enabled",
            sentence,
        ):
            continue
        if not i or re.search(
            r"\b(?:not|never|no|unless|except|or|example)\b", sentences[i - 1], re.I
        ):
            continue
        present = set(_TERM.findall(sentences[i - 1]))
        if all(s in present or (s.isupper() and s + "s" in present) for s in terms):
            return True
    return False


def typed_context(statement, question, body, name):
    """A typed heading can resolve identity, but the value or condition must occur in the body."""
    if "该参数" in statement:
        options = {s for s in _TERM.findall(question) if "_" in s}
        if options != {name} or statement.count("该参数") != 1:
            return False
        terms = set(_TERM.findall(statement))
        before, after = statement.split("该参数")
        if (
            not terms
            or not re.fullmatch(r"(?:会)?被忽略(?:[，,]不生效)?。?", after)
            or re.search("且|并|同时|或者|除非|非|仅|一律", before)
            or len(_NEGATIVE.findall(before)) > 1
        ):
            return False
        for sentence in _sentences(body):
            if (
                sentence.startswith("This parameter is ignored if ")
                and terms <= set(_TERM.findall(sentence))
                and len(_NEGATIVE_SOURCE.findall(sentence)) == len(_NEGATIVE.findall(before))
                and not re.search(r"\b(?:and|or|unless|except)\b", sentence)
            ):
                return True
        return False
    if "默认" in statement:
        if len(re.findall(r"\bdefault\b", body, re.I)) != 1:
            return False
        fallback = re.search(
            r"\bThe ([a-z]+) name is used if this parameter is set to the empty string"
            r"(?: ''| \"\")? \(which is the default\)\.",
            " ".join(body.split()),
        )
        if not fallback or fallback[1] not in _OWNER:
            return False
        return bool(
            re.fullmatch(
                rf"{re.escape(name)}\s*(?:设置?为|为)(?:默认的空字符串|"
                rf"空字符串\s*(?:''|\"\")?[（(](?:即)?默认值[）)])时[，,]\s*(?:使用|采用)(?:{_OWNER[fallback[1]]})名(?:称)?"
                rf"(?:作为\s*(?:[A-Za-z][A-Za-z0-9]*\s*)?(?:服务)?名(?:称)?)?。?",
                statement,
            )
            and set(_TERM.findall(statement)) <= {name, *_TERM.findall(body)}
        )
    return False
