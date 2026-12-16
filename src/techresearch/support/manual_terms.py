"""Bilingual indexes for technical manuals. Keys select terms, never factual answers."""

import re

# Each entry describes a topic across multiple manuals. No source identifiers,
# configuration values, excerpts, deployment identities or answer templates.
_TOPICS = (
    (r"路由|routing|task_routes|task_queues|队列名|消费.*队列|指定.*队列|subscribe.*queue|queue.*worker",
     "Celery routing: task_routes queue, apply_async routing_key, task_queues, worker -Q, "
     "task_default_queue task_default_routing_key, task_create_missing_queues, non-AMQP backends exchanges",
     "发送端路由和调用覆盖、交换机和绑定键、订阅队列名与启动选项、传输方式限制"),
    (r"关闭.*worker|worker.*(?:关停|终止|停止|退出|关闭)|shutdown|SIGTERM|SIGQUIT",
     "Celery workers: warm shutdown TERM, cold shutdown REMAP_SIGTERM, soft shutdown worker_soft_shutdown_timeout",
     "信号映射、关闭阶段、宽限期、在途任务"),
    (r"预取|prefetch",
     "Celery: configuration worker_prefetch_multiplier, optimizing Prefetch Limits tasks long duration, late acknowledgment",
     "默认值与不同负载下的建议分别取自配置与优化指南、任务时长、并发、确认策略及部署版本"),
    (r"任务事件|事件配置|worker_send_task_events|task.sent|task events",
     "Celery: worker_send_task_events -E, task_send_sent_event, monitoring enable_events, task-sent",
     "发布端和执行端的事件开关、默认启用情况、实际执行证据"),
    (r"inspect|正在执行|scheduled|reserved\b|ping",
     "Celery: remote control broadcast destination, inspect active, reserved scheduled, timeout solo",
     "目标节点、回复等待期、执行池、各阶段和采样时间"),
    (r"忽略.*结果|ignore_result|存储.*返回值",
     "Celery: task_ignore_result, task_store_errors_even_if_ignored, ignore_result apply_async",
     "返回值和错误存储分别设置、调用覆盖、核实执行和终态的记录"),
    (r"过期|保留期|expires|tombstone",
     "Celery: result_expires backend_cleanup beat, expiration expires REVOKED, result_backend",
     "结果后端和适用条件、执行和保存时间、清理调度及实际查询时点"),
    (r"时间限制|time[ _-]?limit|软超时|硬超时|http.*超时|下游.*超时",
     "Celery: time limits soft hard, gevent blocking, tasks connect_timeout read_timeout requests.get",
     "区分阶段和组件、池和平台限制、调用方实际设置"),
    (r"redis.*(?:url|地址|主机|连接串)|from_url",
     "redis-py: redis.from_url, Redis constructor, connection URLs, querystring db, TLS",
     "各服务生效地址、主机端口、库号、加密和参数优先级"),
    (r"redis.*(?:超时|命令)|socket_timeout|socket_connect_timeout",
     "redis-py: Timeouts connection attempt command socket_timeout socket_connect_timeout",
     "连接和读写阶段、客户端版本及初始化参数"),
    (r"redis.*(?:连接池|复用|关闭|创建)|创建.*redis|from_pool",
     "redis-py: ConnectionPool from_pool, client closes, connection_pool sharing",
     "连接归还、池的所有权、关闭责任和版本"),
    (r"listen_addresses|监听|远程连接",
     "PostgreSQL: listen_addresses port, connection settings client authentication",
     "客户端实际目标和服务端生效监听接口、端口、认证规则"),
    (r"max_connections|保留.*槽|连接容量|连接槽|并发连接|reserved_connections",
     "PostgreSQL: max_connections, reserved_connections superuser_reserved_connections, pg_stat_activity server process",
     "各实例池上限与实例数、角色权限、保留槽、实际会话数与采样时点"),
    (r"postgres.*(?:监控|统计|活动)|pg_stat|活动会话|统计视图",
     "PostgreSQL: dynamic statistics track_activities, pg_stat_activity state, datname usename application_name client_addr, "
     "cumulative statistics cache transaction",
     "视图和原始字段名、数据库与账号、来源及客户端、时间、事务与刷新范围"),
    (r"基础备份|增量备份|basebackup|base backup",
     "PostgreSQL: pg_basebackup full incremental backup pg_combinebackup, data directory",
     "全量和增量的不同恢复前提、文件范围、业务身份及逐条对账"),
    (r"中断|终止帧|草稿|生成流",
     "生成运行归档: 正文传输中断 run, draft, transport stop_forwarded",
     "同次运行的状态、持久草稿状态与末尾、发送及接收端终止记录分别核对，区分运行完成与内容质量"),
    (r"分位|时延|延迟|percentile|latency",
     "请求度量: 采样、时间戳、统计范围",
     "起止端点、时间窗口、样本量、超时和失败样本的纳入规则"),
    (r"丢失|丢数据|结果完整|数据完整",
     "存储: 数据库访问、结果持久化、历史采样",
     "故障窗口、恢复后原任务回读、原始写入和备份对账"),
    (r"上线|部署记录|责任人",
     "变更管理: 证据使用政策、事件日志",
     "发布人身份、版本变更、准确时点、独立日志及因果证据"),
    (r"快照|旧版本|引用.*版本",
     "版本: 资料快照、引用报告、证据使用政策",
     "逐版本原文、标识、保存时点、语义差异和引用复核"),
    (r"采样|探针|只读观察|状态观察",
     "诊断归档: 历史只读采样、环境、observed_at、status、error_code、证据使用政策",
     "各次实际状态与时间、环境与观察标识、采样错误的解释边界、重新取证条件"),
)


def _topics(question):
    for pattern, terms, checks in _TOPICS:
        if re.search(pattern, question, re.I):
            if terms.startswith("PostgreSQL") and re.search(r"redis|mysql|mongo", question, re.I):
                if not re.search("postgres|数据库|pg_", question, re.I):
                    continue
            yield terms, checks


def guide(question):
    """Bounded search hints, made entirely of trusted literals."""
    return "\n".join(f"{terms}。关注{checks}" for terms, checks in list(_topics(question))[:3])


def focus(question):
    terms = guide(question)
    if not terms:
        return ""
    return (
        "\n相关手册术语索引如下，只核对与本题相关的部分。术语不能作为证据。"
        "先覆盖对应条件和例外，再考虑其他内容。没有直接原文时仅作核查建议。\n" + terms
    )


def review_focus(question):
    """Add comparison dimensions to the writing pass, without changing search or earlier checkpoints."""
    hints = []
    for terms, _ in _topics(question):
        if "task_routes" in terms:
            hints.append("队列定义、缺失队列的创建开关、默认路由键与调用级覆盖、绑定及传输限制")
        elif "max_connections" in terms:
            hints.append("每个应用实例的池上限与实例数、总连接预算、按应用分组的实际会话及对应视图")
        elif "broadcast" in terms:
            hints.append("控制命令传输方式与待回复节点、无响应的解释边界")
        elif "pg_stat_activity" in terms:
            hints.append("活动视图及字段原名、累积统计刷新条件与事务缓存")
        elif "result_expires" in terms:
            hints.append("已存结果的清理机制与留存时长、查询时点。只讨论用户询问的过期类型")
        elif "版本:" in terms:
            hints.append("保留原记录、缺口标注、所需版本的原文补证与结论复核顺序")
        elif "诊断归档" in terms:
            hints.append("区分手册预期、实际采样与未证实的原因，记录采样时间及实际范围")
    return focus(question) + "".join("\n核对范围包括" + h + "。" for h in hints[:2])


def verified_condition(text, quote):
    """Restate a complete conditional measurement without inferring a biconditional."""
    enabled = re.search(r"\(if ([a-z][a-z0-9_]+) is enabled, otherwise zero\)\s*$", quote)
    if not enabled or len(quote.splitlines()) != 1:
        return None
    return re.sub(
        rf"仅在启用\s*{enabled[1]}\s*时有值[，,]否则为零(?=[。.]?$)",
        f"启用 {enabled[1]} 时统计，否则为零",
        text,
    )


def review_claim(text, quote):
    if re.search(r"提要|候选段落|提示词|段落编号|内部指令", text):
        return False
    if re.search(r"仅在|只在|仅对|只适用", text) and not re.search(r"\bonly\b|仅|只在", quote, re.I):
        return False
    if re.search(r"始终|一律|总是", text) and not re.search(r"\balways\b|始终|总是", quote, re.I):
        return False
    if re.search(r"永不|不过期|从不", text) and re.search("depending on backend", quote, re.I):
        return bool(re.search(r"后端|视情况|取决于", text))
    return True


def explicit_subject(text, quote):
    """Resolve pronouns locally. This paragraph must identify the setting."""
    if "该参数" not in text:
        return True
    before = re.split(r"\bthis parameter\b", quote, flags=re.I)[0]
    named = re.findall(
        r"(?<![A-Za-z0-9_])(?:[a-z][a-z0-9_]+_[a-z0-9_]+|port|timeout|host)(?![A-Za-z0-9_])",
        text.split("该参数")[0],
    )
    if any(re.search(rf"\b{name}\b", before) for name in named):
        return True
    return bool(re.search(r"\b[A-Za-z]\w*\s*(?:\(\s*(?:integer|string|boolean)\s*\)|¶)", before))


def advice_for_validation(key, text):
    """Recognize questions about fields, without allowing an assignment or a new claim."""
    if key == "LIMIT" and re.fullmatch(
        r"(?:无法|不能)(?:判断|确认|证实|确定)[\u4e00-\u9fff]{1,28}已经"
        r"(?:永久|彻底|全部)?(?:丢失|损坏|丢弃|删除|过期|清除)。?", text,
    ):
        return text.replace("已经", "是否已经")
    if key == "CHECK" and text.startswith("核对"):
        text = re.sub(r"其中(?=[^，。；]{1,32}是否(?:齐备|完整|一致|对应))", "", text)
        if not re.search(r"实际生效值(?:为|是|等于)|(?<!是否)已经", text):
            text = re.sub(
                r"当前(?=[\u4e00-\u9fff]{1,12}开关的实际生效值(?:与|及|和|、|，|$))", "", text,
            )
    return text


def ambiguous_stage(text, events):
    """Do not present post-start activity as possibly waiting for the first delivery."""
    return (
        "task.started" in events
        and re.search(r"(?:无法|不能).{0,30}(?:活跃|执行中|运行中).{0,12}排队.{0,6}还是", text)
    )


_LOCAL_CLOCK = re.compile(
    r"(?<!\d)([01]\d|2[0-3])时([0-5]\d)分([0-5]\d)秒(\d{6})微秒(?!\d)"
)


def normalized_time(text):
    """A validation copy only. Keep all six fractional digits and compare the whole clock."""
    return _LOCAL_CLOCK.sub(r"\1:\2:\3.\4", text)


def time_fields(source, statement):
    names = set()
    for label, key in (("更新", "updated_at"), ("创建", "created_at")):
        if label not in statement:
            continue
        for clock in re.findall(rf'"{key}"\s*:\s*"\d{{4}}-\d\d-\d\dT(\d\d:\d\d:\d\d)', source):
            if clock in normalized_time(statement):
                names.add(key)
    return names


def units_match(text, quote):
    if re.search(r"从.{0,10}(?:取出|查出|获取)", text) and re.search(r"\bprint\(", quote):
        if not re.search(r"""\.get\(|\b\w+\[['"]|retriev|lookup|fetch""", quote, re.I):
            return False
    if re.search(r"以秒(?:计|为单位)|单位(?:是|为)秒", text) and not re.search(
        r"\bseconds?\b|(?<![毫微纳])秒", quote, re.I,
    ):
        return False
    if "滞后" in text and not re.search(
        r"\blags?\b|\bdelay(?:ed)?\b|not update instantaneously|滞后|延迟", quote, re.I,
    ):
        return False
    return True


def read_only_check(text):
    if text.startswith("核对"):
        text = re.sub(r"是否已重启(?=生效|[。，、]|$)", "是否完成重载", text)
        text = re.sub(r"开关说明(?=[。，、]|$)", "开关文档", text)
    return text


_PRIVATE = re.compile(r"password|passwd|secret|token|credential|private|api_key|auth_key", re.I)
_COLUMN = re.compile(
    r"(?m)^([a-z][a-z0-9_]{1,40})[ \t]+(?:name|inet|text|integer|oid)[ \t]+"
    r"(?:Name of the |IP address of the |Host name of the |Process ID of |OID of the )"
)
_KEYWORD = re.compile(
    r"(?<![a-zA-Z0-9_])([a-z][a-z0-9_]{1,40})\(\s*([a-z][a-z0-9_]{1,40})\s*=\s*"
    r'''(?:['"][a-zA-Z0-9_.-]{1,40}['"]|\d{1,6}|True|False)\s*[,)]'''
)


def column_names(quote):
    return [name for name in _COLUMN.findall(quote) if not _PRIVATE.search(name)]


def argument_example(quote, terms):
    if _PRIVATE.search(quote) or "://" in quote or "@" in quote:
        return None
    for method, keyword in _KEYWORD.findall(quote):
        if keyword in terms and method not in terms:
            return f"手册示例在调用 {method} 时传入 {keyword} 参数"
    return None


def safe_excerpt(text, quote):
    """Remove an unsupported unit or trailing comparison, keeping only an independent clause."""
    if "以秒计，" in text and not units_match(text, quote):
        return re.sub(r"(?<=限制)以秒计，(?=超时)", "，", text)
    if "滞后" in text and not units_match(text, quote):
        return re.sub(r"，与[^，。]{1,15}滞后不同。?$", "", text)
    return text
