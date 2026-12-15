"""Bind a statement to its local subject before testing technical markers.

This module only proposes candidates. The renderer still validates each statement,
source version, delivered span, scope, privacy and quotation independently.
"""

import re

_HEADER = re.compile(r"^([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\s*[¶#]\s*\n")
_EVENT = re.compile(r"(?<![A-Za-z0-9_-])([a-z]+-[a-z]+)(?![A-Za-z0-9_-])")
_EVENT_HEADER = re.compile(r"^([a-z]+-[a-z]+)\s*[¶#]\s+signature\s*:\s*\1\(", re.I)
_EVENT_ACTION = re.compile(r"\b(?:Sent|Emitted|Published)\s+(?:if|when|after)\b", re.I)
_STAMP = re.compile(
    r"(?<!\d)(?:(\d{4})年(\d{1,2})月(\d{1,2})日\s*)?"
    r"([01]?\d|2[0-3])时([0-5]?\d)分([0-5]?\d)秒(?:(\d{6})微秒)?(?!\d)"
)
_ORDER = re.compile(r"\bin order\)?\s*:\s*$", re.I)
_DAILY = re.compile(r"每天\s*(凌晨|上午|下午|晚上)?\s*(\d{1,2})\s*点(?!\d|半|一刻)")
_HOUR = re.compile(r"\bdaily at (1[0-2]|[1-9])\s*(am|pm)\b", re.I)
_POOL = re.compile(r"\b(?:prefork|gevent|eventlet|solo|threads?)\b", re.I | re.ASCII)
_SPLIT = re.compile(r"[，；]而|；")
_CONDITION = re.compile(
    r"若|除非|前提|条件|如果|否则|只要|仅当|必须|才会|时则|取决于|但|然而|意味着|因此|因为|导致"
)


def lead_in(text, previous, selected, *, manual=False):
    """Recognize a local list introduction or signature, never a nearby unrelated value."""
    if not previous or re.search(r"(?m)^.+? [¶#]\s*$", selected):
        return False
    if _ORDER.search(previous) and re.search(r"按顺序|依次|优先级", text):
        return True
    event = _EVENT_HEADER.match(previous)
    action = _EVENT_ACTION.match(selected) if manual else re.match(r"Sent when\b", selected, re.I)
    if event and event[1] in _EVENT.findall(text) and action:
        return True
    return False


def _iso_time(match):
    year, month, day, hour, minute, second, micros = match.groups()
    date = f"{year}-{int(month):02}-{int(day):02}T" if year else ""
    suffix = f".{micros}" if micros else ""
    return f"{date}{int(hour):02}:{int(minute):02}:{int(second):02}{suffix}"


def manual_validation(text, quote):
    """Check technical statements whose nouns and verbs can refer to separate operations."""
    if _EVENT_ACTION.search(quote) and not set(_EVENT.findall(text)) <= set(_EVENT.findall(quote)):
        return None
    if re.search("注册.{0,10}处理器", text) and not re.search(
        r"\breceiver\b|\bhandlers?\s*=|\bregister\w*\b|注册", quote, re.I,
    ):
        return None
    if re.search(r"(?<![A-Za-z_])expires(?![A-Za-z_])", text) and not re.search(
        r"\bexpires\b", quote
    ):
        return None
    return _STAMP.sub(_iso_time, text)


def manual_scope(question, statement, quote):
    if re.search("生成流|草稿|终止帧|正文.*中断", question) and not re.search(
        "业务|任务契约", question
    ):
        if re.search("任务契约|业务表|业务结果|等待发布", quote) and re.search(
            r"completed|failed|running|pending|终态", statement, re.I
        ):
            return False
    return True


def qualify(text, quote):
    """Narrow a complete assertion. The caller checks the full replacement again."""
    if re.search(r"\b(?:broker|pool) support\s*:", quote, re.I):
        pair = re.fullmatch(r"[^，。；]{1,24}仅支持[^，。；]{1,55}[，；]\s*(.{8,})", text)
        if pair and not _CONDITION.search(text) and not re.match("此|其|且|这|该|它", pair[1]):
            return pair[1]
    if re.search(r"\bmake sure you (?:add|set|configure) timeouts?\b", quote, re.I):
        if "必须" in text and "超时" in text and not re.search("删除|禁用|重启|禁止|不必", text):
            return text.replace("必须", "应", 1)
    duration = re.search(r"(?<![.\d])(\d+) seconds? unless altered while building\b", quote, re.I)
    if duration and re.search(rf"(?<![\d.]){duration[1]}\s*秒", text) and not re.search(
        "默认|构建|编译|除非|始终|固定|必须", text,
    ):
        return "若构建时未修改该设置，" + text
    return text


def advice(text):
    """Validation copy of read-only noun phrases. Imperatives and assignments stay blocked."""
    if not text.startswith("核对"):
        return text
    if re.search(r"只影响|仅影响|(?<!是否)已(?:启用|开启|关闭|禁用|生效|加载)|开关(?:为|等于)", text):
        return None
    text = re.sub(r"自动(?=(?:补建|创建)(?:缺失的?)?(?:队列)?的?开关)", "", text)
    text = re.sub(r"(?<=缺口)说明(?=与|和|及|是否|[、，。]|$)", "描述", text)
    text = re.sub(r"重启后(?=的?(?:配置|加载|启动)(?:记录|是否))", "重载后", text)
    return text


def standalone_check(item):
    """A complete question may stand on its own when the second check fails validation."""
    if not isinstance(item, list) or len(item) != 2 or item[0] != "CHECK" or not isinstance(item[1], str):
        return None
    match = re.fullmatch(
        r"(核对[^，。；]{4,75}是否(?:一致|对应|匹配|相同|完整|齐全))[，；](?:并|再|同时).{3,100}",
        item[1],
    )
    return ["CHECK", match[1]] if match else None


def denies_start(text, events):
    return "task.started" in events and re.search(
        r"(?:无法|不能).{0,24}(?:判断|区分|确定).{0,18}排队.{0,6}还是.{0,8}(?:执行|运行)", text
    )


def timeout_example(quote):
    """Only explain a named pair of arguments at a visible call site."""
    match = re.search(
        r"\b(requests\.(?:get|post|request|put|patch|delete|head))\("
        r"[^()\n]{1,90},\s*timeout\s*=\s*\(\s*connect_timeout\s*,\s*read_timeout\s*\)\s*[,)]",
        quote,
    )
    if match:
        return f"手册示例调用 {match[1]}，用 timeout 传入连接超时 connect_timeout 和读取超时 read_timeout"
    return None


def named_subject(text, quote, question):
    """Make a setting in the user's question explicit when its own definition is selected."""
    match = _HEADER.match(quote)
    if not match or "默认" not in text or match[1] in text:
        return text
    if match[1] not in re.findall(r"[A-Za-z][A-Za-z0-9_]+", question):
        return text
    if re.search(r"(?m)^\S.* [¶#]\s*$", quote[match.end():]) or re.search(r"[a-z]+_\w+", text):
        return text
    return f"{match[1]} 的说明中，{text}"


def validation_copy(text, quote):
    """Translate a clock and a count only in their own validated context."""
    if re.search(r"池.{0,8}支持|支持.{0,20}池", text):
        if not set(_POOL.findall(text.lower())) <= set(_POOL.findall(quote.lower())):
            return None
    if re.search(r"\bSent when\b", quote, re.I):
        if any(term not in quote for term in _EVENT.findall(text)):
            return None
    for match in _DAILY.finditer(text):
        period, hour = match.groups()
        values = {(int(h) % 12) + 12 * (p.lower() == "pm") for h, p in _HOUR.findall(quote)}
        number = int(hour)
        if period:
            if not 1 <= number <= 12:
                return None
            number = number % 12 + 12 * (period in ("下午", "晚上"))
        if values != {number}:
            return None
    text = _DAILY.sub("每天定时", text)
    if re.search(r"\bone[-\s]+(?:hundred|thousand|million|billion|and a half)\b", quote, re.I) and (
        re.search(r"(?:取|设为|为|保留|限为)\s*1(?![.\d])", text)
    ):
        return None
    if re.search(r"\bvalue to be one(?=\s*[.:;,]|\s*$)", quote, re.I):
        text = re.sub(r"((?:乘数|倍数|数量)(?:建议|应)为)\s*1(?![.\d])", r"\1一", text)
    return text


def narrower(text, quote):
    """Retain a positive condition or recommendation only when the source says so."""
    if re.search(r"\bsent when\b.+\bis enabled\b", quote, re.I | re.S) and re.fullmatch(
        r"[a-z]+-[a-z]+\s*仅在[^。，；]+(?:启用|开启)时发送。?", text,
    ):
        return text.replace("仅在", "在", 1)
    if (
        re.search(r"\bmake sure you (?:add|set|configure)\b", quote, re.I)
        and re.search(r"(?<!必)须(?:自行)?(?:添加|加|设置|配置)", text)
        and not re.search(r"删除|移除|禁用|重置|重启|停用|禁止|清空|不须", text)
        and set(re.findall(r"[a-z]+_[a-z_]+", text)) & set(re.findall(r"[a-z]+_[a-z_]+", quote))
    ):
        return text.replace("须", "应", 1)
    # A separately introduced compatibility list can be omitted in full.
    if re.search(r"\b(?:broker|pool) support\s*:", quote, re.I):
        parts = re.split(r"[，；]\s*(?=(?:broker|池|代理)\s*仅支持)", text, maxsplit=1)
        if len(parts) == 2 and len(parts[0]) >= 10 and not _CONDITION.search(text):
            return parts[0]
    return text


def default_example(quote, terms):
    """Index an explicitly named default setting, never the value in an assignment."""
    for setting, suffix in re.findall(
        r"(?m)^[ \t]*([a-z][a-z0-9_]*\.conf\.[a-z][a-z0-9_]*_default_([a-z][a-z0-9_]+))\s*=", quote,
    ):
        if suffix in terms and len(setting) <= 64 and not re.search(
            "secret|password|token|credential|private|auth|api_key|passwd", setting, re.I
        ):
            return f"手册配置示例列出了 {setting}，可对照调用时传入的 {suffix} 核查实际取值"
    return None


def separate(text):
    """Two explicit source labels may describe two independent sides of a comparison."""
    parts = _SPLIT.split(text)
    if len(parts) != 2 or _CONDITION.search(text) or len(text) > 220:
        return None
    if any(len(s.strip()) < 5 or re.match(r"^(?:该|此|它|这|那|其|同样|仍)", s.strip()) for s in parts):
        return None
    return tuple(s.strip() for s in parts)


def contradicts_phases(text):
    """Reject denial of a recorded distinction, keeping uncertainty about causes or tasks."""
    return (
        re.search(r"探针|独立探测|探测记录", text)
        and re.search(r"(?:无法|不能).{0,16}(?:判定|判断|区分|确定|识别)", text)
        and re.search(r"连接|建连", text)
        and re.search(r"读取|读写|响应阶段", text)
        and re.search(r"阶段|分别发生|哪类", text)
        and not re.search(r"因果|原因|导致|对应任务|归到|归属", re.split(r"[，。]", text)[0])
    )
