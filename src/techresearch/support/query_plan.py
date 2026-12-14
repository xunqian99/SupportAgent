"""Conservative search hints for the online document planner. No new calls."""

import re

from .context_budget import explicit_task_ids
from .submitted_evidence import consistent_response

MANUAL_GUIDANCE = (
    "\n查开源组件或客户端的英文手册时，优先用原文的英文术语检索，"
    "例如组件名加二到四个直接相关的命令、选项或小节关键词。保留用户给出的标识符原始拼写。"
    "避免把整条中文疑问句作为关键词。中文项目手册仍用本地用语。"
    "若只找到业务案例、标题或同名的另一组件，宜改用缺失概念的原文术语补查一次，已有直接依据就结束。"
)

SOURCE_GUIDANCE = (
    "\n选检索词时先判断用户要查组件手册还是项目记录。"
    "对软件、框架、命令、客户端、数据库参数和概念定义，首次 query 使用英文关键词，"
    "用产品或技术对象名称加英文概念词，保留原参数名与大小写。中文提问也要把术语译成手册使用的语言。"
    "对于项目业务约定、证据、权限、归档、报告和中文资料，保留中文原词。"
    "看已有片段是否真是所问组件的定义。若只有同名的其他组件或业务案例，换为缺失方的准确英文术语补查。"
    "没有匹配证据也可以 finish 说明局限；不要为同一目标反复检索。"
)

TOOL_GUIDANCE = (
    "\nkind 只允许 retrieve、call_tool、clarify、finish。工具调用用 kind=call_tool，"
    "真实工具名放入 tool_name，参数放入 arguments；禁止将工具名当成 kind。"
    "若用户提供任务编号及已确认的诊断环境和窗口并要求核对具体任务，优先用已授权的相关服务日志"
    "核对同任务和操作时点。已有足够证据或无新授权证据可取时，直接用 kind=finish 并填写 answer。"
)

_SETTING = re.compile(
    r"(?<![A-Za-z0-9_.-])[a-zA-Z][a-zA-Z0-9]*(?:[_.][a-zA-Z0-9]+){1,6}(?![A-Za-z0-9_.-])"
)
_FOLLOWUP = re.compile(
    r"^(?:那|那么)?(?:它|这个参数|该参数|此配置|该配置|这个配置)(?:的|怎么|如何|是否|能|有|默认|呢|[？?])"
)
_COMPARISON = re.compile(
    r"区别|异同|区分|差异|对比|有何不同|有什么不同|不同之处|冲突|矛盾|不一致|相反"
    r"|(?:请|如何|怎样|怎么)比较|^比较.{0,80}(?:和|与|跟|、|两种|两者|二者)"
    r"|\b(?:compare|comparison|versus|vs|differences?|conflicts?|contradictory)\b",
    re.IGNORECASE,
)


def task_log_hint(state, allowed_tools):
    """Suggest one already-authorized source. Never create or dispatch an action."""
    if "get_recent_logs" not in allowed_tools:
        return ""
    context = state.get("confirmed_context") or {}
    window = context.get("time_range") or {}
    if (
        not context.get("environment_id")
        or not isinstance(window, dict)
        or not window.get("since")
        or not window.get("until")
        or any(o.get("tool_name") == "get_recent_logs" for o in state["observations"])
    ):
        return ""
    question = state["question"]
    if not re.search(r"任务|执行|写入|落库|持久化|领取|超时|耗时|重试|进度|下游|消费", question):
        return ""
    if (
        not consistent_response(state)
        or len(explicit_task_ids(question, state.get("provided_evidence") or {})) != 1
    ):
        return ""
    return (
        "\n本轮有唯一任务编号、已确认的查询窗口和日志读取能力，尚未核对任务事件。"
        "诊断该任务的处理过程时优先用 call_tool 选择 get_recent_logs，"
        "只查用户范围中已登记的执行服务。arguments 使用确认的 environment_id、service_id "
        "和 time_range 内原始的 since、until。不把 task_id 放入参数。"
        "若服务范围不明确，先澄清。手册与聚合状态不能回答该任务处理到了哪一步。"
    )


def _plain_query(text):
    return len(text) <= 240 and not any(
        c in text for c in ("\n", "`", "://", "/", "=", "[", "{", "\\")
    )


def resolve_scheme(configured, question, hint, *, has_tools):
    """Resolve the online policy before retrieval, without an extra candidate search."""
    if configured != "auto":
        return configured
    if has_tools:
        return "hybrid"
    if hint and hint["mode"] == "split":
        return "hybrid_rerank"
    if _COMPARISON.search(question):
        return "hybrid_rerank"
    if _plain_query(question) and len(set(_SETTING.findall(question))) > 1:
        return "hybrid_rerank"
    return "hybrid"


def plan(state, room):
    question = state["question"].strip()
    if not question or room < 1 or not _plain_query(question):
        return None
    if _FOLLOWUP.match(question) and not _SETTING.search(question):
        history = state.get("messages", [])
        if (
            history
            and history[-1].get("role") == "user"
            and history[-1].get("content") == state["question"]
        ):
            history = history[:-1]
        for message in reversed(history):
            if message.get("role") != "user":
                continue
            context = state.get("confirmed_context", {})
            if message.get("environment_id") != context.get("environment_id"):
                break
            prior = message.get("content", "")
            if len(prior) > 300 or any(item in prior for item in ("://", "/", "@", "=")):
                break
            settings = set(_SETTING.findall(prior))
            if len(settings) == 1 and len(next(iter(settings))) <= 80:
                return {"mode": "rewrite", "topics": [f"{settings.pop()} {question}"]}
            break
    # Only split independent, explicitly delimited configuration questions.
    topics = [text.strip() for text in re.split(r"[？?；;]", question) if text.strip()]
    if 2 <= len(topics) <= min(3, room):
        names = [_SETTING.findall(topic) for topic in topics]
        if all(len(row) == 1 for row in names) and len({row[0] for row in names}) == len(topics):
            return {"mode": "split", "topics": topics}
    return None


def select_query(query, question, hint, observations, budget):
    """Match the model's wording to planned settings and reserve room for pending topics."""
    if not hint:
        return query, "direct", None
    if hint["mode"] == "rewrite":
        if query.strip() == question.strip():
            return hint["topics"][0], "rewrite", None
        if query.strip() in hint["topics"]:
            return query, "rewrite", None

    # Each planned topic has exactly one setting. Only match whole names, and
    # never drop an unfamiliar setting to force a query into the plan.
    topics = {name: topic for topic in hint["topics"] for name in _SETTING.findall(topic)}
    names = set(_SETTING.findall(query)) if _plain_query(query.strip()) else set()
    if not names or not names <= topics.keys():
        return query, "direct", None
    if hint["mode"] == "rewrite":
        return query, "rewrite", None

    used = {}
    for item in observations:
        previous = item.get("query")
        if (
            item.get("kind") != "retrieval"
            or not isinstance(previous, str)
            or not _plain_query(previous.strip())
        ):
            continue
        keys = set(_SETTING.findall(previous))
        if len(keys) == 1 and keys <= topics.keys():
            used[keys.pop()] = previous

    pending = topics.keys() - used.keys()
    if len(names) > 1:
        selected = next((name for name in topics if name in names and name in pending), None)
        if selected is None:
            # Hand the original wording back to the graph's duplicate guard.
            return next(used[name] for name in reversed(topics) if name in names), "split", None
        query = topics[selected]
    else:
        # A specific follow-on search can target a previously seen setting.
        # Reserve slots for all untouched settings even in that case.
        pending.update(names)

    share = max(1, budget["remaining_document_slots"] // len(pending))
    return query, "split", share if share < budget["default_per_query_limit"] else None
