"""Separate document facts from questions about the user's own run."""

import re

# Only these server-authored strings can be appended to an answer. Neither the
# wording of a draft limitation nor the user's identifiers become public text.
_REQUESTS = {
    "files": ("实际列出的文件数量", "该次目录输出中的文件条目"),
    "duration": ("实际等待时长", "本次事件起止时间或计时读数"),
    "version": ("实际运行版本", "该次执行的版本信息或启动日志片段"),
    "position": ("当时的实际位置", "对应时刻的位置记录"),
    "directory": ("当时的工作目录", "切换前的工作目录记录"),
    "connection": ("实际连接次数", "相应时段逐次连接记录或计数器读数"),
    "duplicates": ("实际去重数量", "本次去重前后的条目数"),
    "replicas": ("实际副本数量", "该次发布的实际副本清单"),
    "matches": ("实际未匹配的行数", "本批逐行匹配结果或未匹配计数"),
    "return": ("该次实际返回值", "对应调用的返回记录"),
    "count": ("实际数量", "对应时点的条目清单或计数读数"),
    "state": ("当时的实际状态", "对应时刻的状态记录"),
}

_SITE = re.compile(
    r"刚才|刚刚|昨天|昨日|昨[晚夜]|上次|上一次|最后一次|那次|这次|本次|当时|昨早|生产环境|线上|我的|我们|昨晨|我(?:当前|目前|现在|今天|实际)"
    r"|\b(?:my|our|yesterday|last run|last time|in production|this run)\b", re.I,
)
_QUERY = re.compile(
    r"多少|几[次秒分小条个项台行份像组批套类张]|哪里|哪个|哪[些台条行种一]|哪[两三二]种|是什么|是不是|是否|多久|返回[了的]?什么|何时"
    r"|(?:给|传入|传|选)[了的]?什么|吗$"
    r"|\b(?:how many|how long|what|where|when|which|did|was|were)\b", re.I,
)
_METHOD = re.compile(r"怎样|怎么|如何|如何判断|how (?:can|do|to|should)", re.I)
_REFERENCE = re.compile(
    r"手册|文档|默认|按规定|通常|理论上|如果|假如|假设|可能会|by default|documentation|according to|\bif\b|"
    r"\b(?:what|which) (?:can|could|would|should|might)\b", re.I,
)


def _clauses(question):
    return [s.strip() for s in re.split(r"[，,？?。；;！!]|\band\b|另外|顺便", question, flags=re.I) if s.strip()]


def _requested(clause):
    return (_SITE.search(clause) and _QUERY.search(clause)
            and not _METHOD.search(clause) and not _REFERENCE.search(clause))


def document_query(question):
    """Keep the original question whenever splitting would discard a possible knowledge request."""
    clauses = _clauses(question)
    if len(clauses) == 2:
        remaining = [s for s in clauses if not _requested(s)]
        if len(remaining) == 1 and (_QUERY.search(remaining[0]) or _METHOD.search(remaining[0])):
            return remaining[0]
    return question


def site_need(question):
    """Look for a concrete second request, independently of the planner's Q numbers."""
    clauses = _clauses(question)
    if len(clauses) < 2:
        return None
    for clause in clauses:
        if not _requested(clause):
            continue
        if re.search(r"(?:几|多少)(?:[微毫]?秒|分钟|小时)|多久|耗时|多长时间|how long", clause, re.I):
            return "duration"
        if re.search(r"哪个版本|哪一版|版本号|版本.*(?:多少|是什么)|which version|what version", clause, re.I):
            return "version"
        if re.search(r"位置|坐标|\b(?:position|coordinates)\b", clause, re.I):
            return "position"
        if re.search(r"哪[个里].*目录|目录.*哪|working directory", clause, re.I):
            return "directory"
        if re.search(r"返回|空值|\breturn(?:ed)?\b", clause, re.I):
            return "return"
        if re.search(r"文件|\bfiles?\b", clause, re.I) and re.search(r"几个|多少|how many", clause, re.I):
            return "files"
        if re.search(r"连.{0,8}次|connections?", clause, re.I):
            return "connection"
        if re.search(r"去掉|去重|dedup", clause, re.I):
            return "duplicates"
        if re.search(r"副本|replicas?", clause, re.I):
            return "replicas"
        if re.search(r"没匹配|未匹配|unmatched", clause, re.I):
            return "matches"
        if re.search(r"多少|几[条个项台行份次组批套类张]|how many", clause, re.I):
            return "count"
        return "state"
    return None


def site_notice(kind):
    if not isinstance(kind, str) or kind not in _REQUESTS:
        return ""
    target, record = _REQUESTS[kind]
    return f"当前会话无法读取现场数据，无法确认{target}。请补充脱敏后的{record}。"
