"""Extract short definitions from delivered manual paragraphs and typed archive fields."""

import json
import re

from . import manual_terms

_PROCESS_VIEW = re.compile(
    r"\bThe ([a-z][a-z_]{2,48}) view (?:will have|has) one row per server process, "
    r"showing information related to the current activity of that process\."
)
_ROUTERS = re.compile(
    r"(?:^|\n\n)([a-z][a-z_]{2,48}) [¶#]\s+(?:Default: None ?\.\s+)?"
    r"A list of routers, or a single router used to route tasks to queues\."
)
_PORT = re.compile(r"(?:^|#\s+|\n\n)The TCP port the server listens on; (\d{1,5}) by default\.")
_SAVED = re.compile(
    r"^\d{4}-\d\d-\d\dT(\d\d:\d\d:\d\d(?:\.\d{1,6})?)(?:Z|[+-]\d\d:\d\d)$"
)
_MEASURE = re.compile(
    r"(?m)^(?:该版本)?((?:HTTP|TCP|连接|读取|任务|响应|发送|请求){1,3}超时)为(\d{1,6})(秒|毫秒|分钟)。?$"
)
_SNAPSHOT = re.compile("快照|引用.*版本|版本.*引用")
_PRIVATE = re.compile(r"password|secret|auth|token|key|credential|private", re.I)


def _snapshot(passage, visible):
    """Only parse a complete saved_at/body suffix. Never expose arbitrary text from the record."""
    source = passage.strip()
    if source.startswith('"saved_at"'):
        source = "{" + source
    if not source.startswith("{") or any(source.count(f'"{k}"') != 1 for k in ("saved_at", "body")):
        return None
    try:
        data = json.loads(source)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or not all(isinstance(data.get(k), str) for k in ("saved_at", "body")):
        return None
    stamp = _SAVED.fullmatch(data["saved_at"])
    values = _MEASURE.findall(data["body"])
    if not stamp or stamp[1] in visible or len(values) != 1:
        return None
    name, value, unit = values[0]
    return f"归档快照保存于 {stamp[1]}，原文所列{name}为{value}{unit}"


def lookup(question, delivered, visible):
    """Yield the label with each fact so the renderer can independently revalidate the binding."""
    topics = set(re.findall("[a-z][a-z_]+", question + " " + manual_terms.guide(question)))
    for key, entry in delivered.items():
        if entry.get("kind") != "document":
            continue
        for label, quote in entry["citation"].get("passages", {}).items():
            if not re.fullmatch(rf"{re.escape(key)}\.[1-9]\d{{0,2}}", label):
                continue
            number = int(label.split(".")[1])
            if _SNAPSHOT.search(question) and (saved := _snapshot(quote, visible)):
                yield [key, number, saved]
            line = " ".join(quote.split())
            if "prefetch" in question.lower() or "预取" in question:
                if "长任务" not in visible and re.search(
                    r"\bIf you have many tasks with a long duration you want the multiplier "
                    r"value to be one(?=\s*[:;.])", line,
                ):
                    yield [key, number, "长任务较多时，手册建议乘数为 1"]
            if "non" in topics and not re.search(r"非\s*AMQP|不支持交换机", visible, re.I):
                if re.search(
                    r"\bnon-AMQP backends (?:like [a-zA-Z]+ or [a-zA-Z]+ )?(?:cannot|don['’]t) "
                    r"support exchanges, so they require the exchange to have the same name as the queue\.",
                    line,
                ):
                    yield [key, number, "手册所述非 AMQP 后端不支持交换机，要求交换机与队列同名"]
            for pattern, explanation in (
                (_PROCESS_VIEW, "视图按服务端进程逐行列出当前活动"),
                (_ROUTERS, "配置单个路由器或路由器列表，将任务路由到队列"),
            ):
                m = pattern.search(quote if pattern is _ROUTERS else line)
                if m and m[1] in topics and m[1] not in visible and not _PRIVATE.search(m[1]):
                    yield [key, number, f"{m[1]} {explanation}"]
            if re.search(r"监听|listen_addresses|\bport\b", question, re.I) and not re.search(
                r"TCP\s*端口|port\s*(?:为|是|指|表示)", visible, re.I,
            ):
                port = _PORT.search(quote)
                if port and 0 < int(port[1]) < 65536:
                    yield [key, number, f"服务端监听的 TCP 端口默认为 {port[1]}"]


def scoped(question, text, quote):
    if not re.search("归档|中断|运行记录|草稿|终止帧|快照|历史", question) and re.search(
        r"归档运行|已保存草稿|归档草稿|草稿状态|归档.{0,8}失败记录|运行记录状态", text
    ):
        return False
    if re.search(r"只有|才需(?:要)?|仅可|仅有", text) and not re.search(
        r"\bonly\b|\bmust\b|只有|仅可|必须|仅有|只能", quote, re.I,
    ):
        return False
    if re.search(r"(?:引用|citations)\s*(?:为空|为空数组|为空值|为空列表)", text):
        if not re.search(r'"citations"\s*:\s*\[\s*\]', quote):
            return False
    if re.search(r"旧版|早期版本|此前版本", text) and "advised" in quote and "建议" not in text:
        return False
    return True


def uncertain(text, distinct):
    if re.search(r"被省略的|被截断的|无响应(?:时段|窗口)", text) and not re.search(
        "是否(?:存在|有|发生)|有无|若有", text
    ):
        return False
    if distinct and re.search("无法|不能", text) and re.search(
        r"(?:超时|探测|探针).{0,32}(?:谁先谁后|先后顺序|哪一个先发生)", text
    ):
        return False
    return True


def check(question, visible):
    if _SNAPSHOT.search(question) and not re.search("补引|补齐.*原文|补充.*原文", visible):
        return "原记录与版本差异，标注证据缺口并补引对应版本原文后复核结论"
    return None
