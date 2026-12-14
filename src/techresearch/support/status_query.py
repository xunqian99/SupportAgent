"""Recognize one current, scoped check and describe only its saved observation."""

import re
from datetime import datetime

from .answer import MAX_RUNTIME_CATALOG_ENTRIES
from .diagnostic_contracts import TOOL_ARGUMENTS

_SERVICE = "get_service_health"
_WORKER = "get_worker_status"
_DATABASE = "check_database_connection"
_CHECK = re.compile(
    r"(?:请)?(?:帮我)?(?:查一下|查下|看看|看一下|检查一下|检查|查看|查询|确认一下|确认)?"
    r"(?:当前|现在|目前)?(?:的)?"
    r"(?P<subject>(?:celery)?worker|(?:api|redis)?服务|api|redis|(?:postgresql|postgres|pg|数据库)(?:只读)?连接)"
    r"(?:当前|现在|目前)?(?:的)?"
    r"(?:(?:健康状态|健康情况|运行状态|状态|连通性)(?:如何|怎么样|怎样|是否正常|正常吗)?"
    r"|(?:是否)?(?:正常|健康|可达|在线|有响应)(?:吗)?)"
    r"[?？。]?"
)
_ERRORS = ("probe_timeout", "probe_unavailable", "probe_contract_error", "probe_failed")


def _valid_arguments(name, arguments):
    if not isinstance(arguments, dict):
        return False
    try:
        return TOOL_ARGUMENTS[name].model_validate(arguments).model_dump() == arguments
    except ValueError:
        return False


def plan_status(question, context, allowed_tools, schemas) -> dict | None:
    """Use a full match. Another target, qualifier or instruction needs the planner."""
    if not isinstance(question, str) or len(question) > 100 or not isinstance(context, dict):
        return None
    match = _CHECK.fullmatch(question.strip().lower().replace(" ", ""))
    if not match:
        return None
    subject = match["subject"]
    arguments = {"environment_id": context.get("environment_id")}
    if subject.endswith("worker"):
        name = _WORKER
    elif subject.endswith("连接"):
        name = _DATABASE
    else:
        name = _SERVICE
        service = context.get("service_id")
        if subject != "服务" and subject.removesuffix("服务") != service:
            return None
        arguments["service_id"] = service
    if not isinstance(allowed_tools, (set, frozenset, list, tuple)) or name not in allowed_tools:
        return None
    if not isinstance(schemas, dict):
        return None
    supplied = schemas.get(name)
    if not isinstance(supplied, dict) or not _valid_arguments(name, arguments):
        return None
    # The bound MCP client adds service enums to the local input contract.
    # Unknown constraints or a schema change must not broaden this route.
    expected = TOOL_ARGUMENTS[name].model_json_schema()
    properties = supplied.get("properties")
    if not isinstance(properties, dict):
        return None
    for key, value in arguments.items():
        field = properties.get(key)
        if not isinstance(field, dict):
            return None
        if "enum" in field:
            if not isinstance(field["enum"], list) or value not in field["enum"]:
                return None
            expected["properties"][key]["enum"] = field["enum"]
    if supplied != expected:
        return None
    return {"kind": "call_tool", "tool_name": name, "arguments": arguments}


def _bound(observation, entry):
    if not isinstance(entry, dict) or entry.get("kind") != "runtime":
        return False
    if not isinstance(observation, dict) or observation.get("kind") != "tool":
        return False
    ref = entry.get("id")
    if not isinstance(ref, str) or not re.fullmatch(r"O[1-9][0-9]?", ref) or int(ref[1:]) > MAX_RUNTIME_CATALOG_ENTRIES:
        return False
    for key in ("observation_id", "tool_name", "observed_at", "environment_id"):
        if not isinstance(entry.get(key), str) or not entry[key].strip() or entry[key] != observation.get(key):
            return False
    name, args = entry["tool_name"], observation.get("arguments")
    if name not in (_SERVICE, _WORKER, _DATABASE) or not _valid_arguments(name, args):
        return False
    result, stamp = observation.get("result"), entry["observed_at"]
    if not isinstance(result, dict) or args["environment_id"] != entry["environment_id"]:
        return False
    if result.get("observed_at") != stamp or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})",
        stamp,
    ):
        return False
    try:
        datetime.fromisoformat(stamp)
    except ValueError:
        return False
    return True


def worker_control_reading(result):
    """Validate the two control replies before describing a worker observation."""
    ping, queues = result.get("ping_responded"), result.get("queues_responded")
    subscribed = result.get("queue_subscribed")
    if type(ping) is not bool or type(queues) is not bool:
        return None
    expected = "responding" if ping and queues else "partial_response" if ping or queues else "no_response"
    if result.get("response_state") != expected or result.get("reachable") is not (ping or queues):
        return None
    if (queues and type(subscribed) is not bool) or (not queues and subscribed is not None):
        return None
    detail = "Worker 已回复 ping" if ping else "本次未收到 Worker 的 ping 回复"
    if queues:
        detail += "，已订阅登记队列" if subscribed else "，未订阅登记队列"
    else:
        detail += "，未取得队列订阅信息"
    gaps = [] if ping and queues else ["控制响应不完整，无法据此确认 Worker 进程状态。"]
    return detail, gaps


def render_status(observation, entry) -> tuple[str, list[str]]:
    """Bind a revalidated runtime entry before displaying any sampled values."""
    if not _bound(observation, entry):
        gap = "无法核对本次采样的来源或时间，请重新检查。"
        return gap, [gap]
    result, name = observation["result"], entry["tool_name"]
    service = observation["arguments"].get("service_id")
    fact = None
    if result.get("status") == "error":
        code = result.get("error_code")
        note = f"（{code}）" if code in _ERRORS else ""
        fact = (f"本次探针未能完成检查{note}", ["缺少有效采样，无法确认目标状态。"])
    elif result.get("status") == "ok" and "error_code" not in result:
        if name == _SERVICE and result.get("service", service) != service:
            fact = None
        elif name == _WORKER or service == "worker":
            fact = worker_control_reading(result)
        elif name == _DATABASE:
            if result.get("reachable") is True and result.get("read_only") is True:
                fact = ("数据库只读连接成功，未验证业务写入", [])
        elif type(result.get("reachable")) is bool:
            target = {"api": "API 服务", "redis": "Redis 服务"}.get(service, "所选服务")
            fact = (target + ("可达" if result["reachable"] else "在本次检查中不可达"), [])
    detail, gaps = fact or ("本次采样无法确认目标状态", ["采样字段缺失或不一致，请重新检查。"])
    elapsed = result.get("latency_ms")
    if not gaps and type(elapsed) is int and 0 <= elapsed <= 3_600_000:
        detail += f"，探针耗时 {elapsed} 毫秒"
    return f"{entry['observed_at']}，{detail} [{entry['id']}]。", gaps
