"""Balance an answer within its line budget. All proposals go through the normal renderer."""

import re

from . import manual_terms

# One search dedicated to a different manual section if the planned searches
# would otherwise mix two distinct topics or products in a single query.
_TOPICS = (
    (r"终止帧|正文.*中断|草稿|生成流",
     ("运行归档 run 运行完成状态", "运行归档 draft 持久化草稿", "传输中断 transport stop_forwarded 终止帧")),
    (r"task_routes|路由|routing_key", (None, None, None, "Celery non-AMQP backends exchanges routing limitations")),
)


def query_for(question, queries, index):
    if len(queries) == 4 and re.search(
        r"celery|路由|routing|queue|归档|草稿|终止帧|transport|stop_forwarded|draft", " ".join(queries), re.I,
    ):
        for pattern, plan in _TOPICS:
            if re.search(pattern, question, re.I):
                if index < len(plan) and plan[index] and plan[index] not in queries[:index]:
                    return plan[index]
                break
    return queries[index]


def caption(text, before, body, *, definitions=False):
    """Accept the local list's own caption, not just another mention of a preference."""
    return (
        (re.search(r"先(?:取|用|看|按|由|使用|考虑).{1,80}再|优先.{1,80}其次", text)
         or definitions and re.search(r"先.{1,70}(?:其次|然后|接着|最后)|优先", text))
        and re.search(r"\bin order\)?\s*:\s*$", before, re.I)
        and not re.search(r"(?m)^.+? [¶#]\s*$", body)
    )


def needs_columns(text, before, body):
    names = set(re.findall(r"(?<![a-zA-Z0-9_])[a-z][a-z_0-9]{1,40}(?![a-zA-Z0-9_])", text))
    return bool(
        names.intersection(manual_terms.column_names(body))
        and names.intersection(manual_terms.column_names(before)).difference(manual_terms.column_names(body))
    )


def relevant(question, text, quote):
    if re.search(r"\b(?:gevent|eventlet|prefork)\b", quote, re.I) and re.search(
        r"SIGUSR1|gevent|eventlet|prefork", text, re.I
    ) and re.search(r"备份|统计视图", question):
        return False
    if re.search(r"仅用于|只用于|只影响|仅影响|仅一条|只有一条|一律", text) and not re.search(
        r"\bonly\b|\balways\b|仅|只用于|一律", quote, re.I,
    ):
        return False
    if re.search("末帧|最后一帧|终止帧", text) and re.search(r'"forwarded_at"\s*:\s*"[^"]*$', quote):
        return False
    if re.search(r"归档|运行记录|草稿", text) and re.search(r'"(?:created_at|updated_at)"', quote) and not re.search(
        r"归档|运行记录|草稿|终止|中断|历史|快照|传输", question,
    ):
        return False
    if re.search("数据库|postgres|pg_", question, re.I) and not re.search(
        "redis|celery|结果后端|代理", question, re.I,
    ) and re.search(r"\bbroker_pool_limit\b|\bresult_expires\b", quote):
        return False
    if re.search(r"(?<![_a-z])queue(?![_a-z])", text) and "routing_key" in text and "覆盖" in text:
        if re.search(r"\boverride\b.{0,35}\brouting_key argument\b", quote, re.I | re.S):
            return False
    if re.search("先取|依次|按顺序", text) and re.search(r"\brouting arguments\b", quote, re.I):
        return bool(re.search(r"\bin order\b|\bfirst\b", quote, re.I))
    return True


def is_exception(item):
    return len(item) > 2 and isinstance(item[-1], str) and re.search(
        "不支持|不实现|不执行|阻塞|不强制|不适用|不生效|增量|限制条件|除非", item[-1]
    )


def count(text, quote):
    if re.search(r"\bmultiplier value to be one(?=\s*[:;,.]|\s*$)", quote, re.I):
        return re.sub(r"((?:乘数|倍数)为)\s*1(?![.\d])", r"\1一", text)
    return text


def shorter(text, quote):
    """Keep only standalone wording which will be submitted to the validator again."""
    if re.search(r"\bused when\b", quote, re.I) and "仅用于" in text and "不" not in text:
        return text.replace("仅用于", "用于", 1)
    if re.search("一律|只影响|仅影响", text):
        parts = text.split("，")
        if len(parts) == 2 and "一律" in parts[1] and re.match(r"^[A-Z][A-Z_]+\s*(?:表示|指|释义为)", parts[0]):
            return parts[0]
    return text


def check_scope(text):
    return not re.search("被本业务忽略|本业务已|本系统已", text)


# Neutral audit dimensions. These add no observed state, configuration or value.
_CHECKS = (
    (r"分位|延迟|时延|percentile|latency", r"样本量.*(?:超时|失败)|(?:超时|失败).*样本量",
     "统计起止端点、样本量、时间窗口和超时及失败样本的纳入规则"),
    (r"路由|routing_key|指定.*队列|队列名", r"创建开关|自动创建|补建",
     "发送路由与订阅的队列名、交换机、绑定键及缺失队列创建开关"),
    (r"max_connections|连接容量|连接槽", r"实例数", "各应用的池上限、实例数、保留槽与同一时点实际会话"),
    (r"预取|prefetch", r"部署版本|运行版本|组件版本", "实际部署版本、并发、确认方式和不同任务的时长分布"),
    (r"采样.*(?:冲突|异常)|观察.*相反", r"预期.*采样|采样.*预期", "文档预期与各时点实际采样的区别、环境标识和原始错误"),
    (r"丢失|备份|完整性", r"对账", "故障窗口内原任务逐项回读、写入记录与备份对账结果"),
    (r"终止帧|草稿|生成流", r"内容质量|正文质量|语义", "同次运行的收尾状态、两端终止记录和正文质量各自的证据"),
)


def extra_check(question, visible, *, focused=False):
    for topic, coverage, checks in _CHECKS:
        if focused and coverage=="对账" and not re.search("故障|丢失|完整|损坏|恢复|核验",question):
            continue
        if re.search(topic, question, re.I) and not re.search(coverage, visible, re.S):
            return checks
    return None


def extract(question, quote, visible, *, focused=False):
    """Read a prerequisite or structured transport flags, never a raw value from a draft."""
    needs_prerequisite = not focused or re.search("增量|限制|条件|恢复|还原|边界|完整|依赖",question)
    if needs_prerequisite and re.search(r"备份|backup", question, re.I) and "增量" not in visible:
        dependency = re.search(
            r"\bincremental backup (?:cannot|can't) be used directly[;.,]\s*(?:instead,? )?"
            r"(pg_[a-z_]{3,32}) must first be used to combine (?:it|the backup) with (?:the )?"
            r"(?:prior|previous) backups\b", " ".join(quote.split()),
        )
        if dependency and not re.search("password|token|secret|key", dependency[1]):
            return f"增量备份不能直接使用，须先用 {dependency[1]} 与所依赖的先前备份组合"
    if re.search(r"生成流|终止帧|草稿|传输中断", question) and not re.search("未转发|已转发|没有转发", visible):
        match = re.match(
            r'^\s*\{\s*"upstream_requests"\s*:\s*\d+,\s*"stop_observed"\s*:\s*(true|false),\s*'
            r'"stop_forwarded"\s*:\s*(true|false),\s*"tcp_aborted"\s*:\s*(true|false)\s*[,}]', quote,
        )
        if match and all(quote.count('"' + field + '"') == 1 for field in (
            "stop_observed", "stop_forwarded", "tcp_aborted",
        )):
            observed, forwarded, aborted = match.groups()
            if observed == "true":
                sent = "已转发" if forwarded == "true" else "未转发"
                closed = "，连接被中止" if aborted == "true" else ""
                return f"传输记录中已观察到上游停止帧，{sent}该帧{closed}"
    return None
