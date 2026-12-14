"""Public, typed projections of user-supplied historical records.

The support evidence bundle can include user HTTP and worker observations. It is
never proof of current state or permission to contact one of the named targets.
"""

import re
from datetime import datetime

from .context_budget import explicit_task_ids

_STATES = ("PENDING", "RECEIVED", "STARTED", "SUCCESS", "FAILURE", "REVOKED", "RETRY")
_PROBES = (
    ("api_broker_probe", "broker", "API"),
    ("worker_broker_probe", "broker", "Worker"),
    ("worker_probe", "broker", "Worker"),
    ("api_pg_probe", "database", "API"),
    ("worker_pg_probe", "database", "Worker"),
)


def valid_time(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", value
    ):
        return False
    try:
        return datetime.fromisoformat(value).utcoffset() is not None
    except ValueError:
        return False


def _record(obj, environment):
    if not isinstance(obj, dict) or obj.get("environment_id", environment) != environment:
        return {}
    return obj


def consistent_response(packet):
    """Only allow an attached task ID to select evidence in the confirmed scope."""
    environment = (packet.get("confirmed_context") or {}).get("environment_id")
    public = packet.get("provided_evidence") or {}
    if not isinstance(public, dict):
        return False
    response = public.get("recorded_http_response") or {}
    if not isinstance(response, dict):
        return False
    for item in (public, response, response.get("body")):
        if isinstance(item, dict) and item.get("environment_id", environment) != environment:
            return False
    return len(explicit_task_ids(packet["question"], public)) <= 1


def _same_task(value, task):
    return isinstance(value, str) and value.lower() == task


def _active_record(public, task, environment, *, window=None):
    activity = _record(public.get("recorded_worker_active"), environment)
    nodes, stamp = activity.get("active"), activity.get("sampled_at")
    if not valid_time(stamp):
        return
    if window is not None:
        start, end = window.get("started_at"), window.get("finished_at")
        if not (
            valid_time(start)
            and valid_time(end)
            and datetime.fromisoformat(start)
            <= datetime.fromisoformat(stamp)
            < datetime.fromisoformat(end)
        ):
            return
    if isinstance(nodes, dict) and any(
        isinstance(entry, dict)
        and entry.get("hostname", node) == node
        and _same_task(entry.get("id"), task)
        and _record(entry, environment)
        for node, group in nodes.items()
        if isinstance(group, list)
        for entry in group
    ):
        yield f"{stamp} 的 Worker active 列表包含该任务，仅反映该时点"


def _task_history(public, task, environment, *, scoped):
    yield from _active_record(public, task, environment)
    recovery = _record(public.get("recorded_prior_recovery_http"), environment)
    original = _record(recovery.get("recorded_original_http_query"), environment)
    # The caller may wrap an original lookup separately from a new-task lookup,
    # or attach a direct query. There is no precedence rule between both shapes.
    if scoped and "recorded_http_response" in recovery:
        original = {} if "recorded_original_http_query" in recovery else recovery
    response = _record(original.get("recorded_http_response"), environment)
    body = _record(response.get("body"), environment)
    status = body.get("status")
    code = response.get("http_status")
    if (
        _same_task(body.get("id"), task)
        and type(code) is int
        and 100 <= code < 600
        and status in ("accepted", "running", "completed", "failed")
    ):
        text = f"恢复后原任务的业务查询为 HTTP {code}，status={status}"
        if "result" in body and body["result"] is None:
            text += "，result=null"
        if scoped and valid_time(body.get("started_at")):
            text += f"，started_at={body['started_at']}"
        if valid_time(body.get("finished_at")):
            text += f"，finished_at={body['finished_at']}"
        yield text
        if scoped:
            yield from _active_record(recovery, task, environment, window=body)
            if "recorded_new_task_http_query" in recovery:
                yield "另一个任务的查询不能证明原任务已恢复或补写"

    for source, key, label in (
        (public, "recorded_celery_query", "所附"),
        (recovery, "recorded_original_celery_query", "恢复后原任务的"),
    ):
        query = _record(source.get(key), environment)
        state = query.get("state")
        if not _same_task(query.get("task_id"), task) or state not in _STATES:
            continue
        text = f"{label} Celery 结果查询为 {state}"
        database = query.get("observer_backend_db", query.get("backend_db"))
        if type(database) is int and 0 <= database <= 65535:
            text += f"（结果后端库号 {database}）"
        if state == "FAILURE" and query.get("error_type") in (
            "TimeLimitExceeded",
            "SoftTimeLimitExceeded",
            "TimeoutError",
        ):
            text += "，错误类型为 " + query["error_type"]
        yield text + "，应与业务状态分别核对"

    for group in (public, recovery):
        rows = group.get("recorded_worker_progress")
        if not isinstance(rows, list):
            continue
        for item in rows:
            step = _record(item, environment)
            at = step.get("computed_at")
            if _same_task(step.get("task_id"), task) and valid_time(at):
                yield f"{at} 留有原任务进度，不能据此确认最终业务结果"
                return


def _target(value, kind, environment):
    item = _record(value, environment)
    host, port = item.get("host"), item.get("port")
    if (
        not isinstance(host, str)
        or not host.strip()
        or type(port) is not int
        or not 1 <= port <= 65535
    ):
        return None
    if kind == "broker":
        database = item.get("logical_database")
        if not isinstance(database, str) or not re.fullmatch("[0-9]{1,5}", database):
            return None
        return {"主机": host, "端口": port, "逻辑库": database}
    if any(
        not isinstance(item.get(k), str) or not item[k].strip() for k in ("database", "account")
    ):
        return None
    return {"主机": host, "端口": port, "数据库": item["database"], "账户": item["account"]}


def _earlier_connection(probes, key, kind, target, stamp, environment):
    previous = _record(probes.get(key + "_before"), environment)
    when = previous.get("sampled_at")
    if (
        previous.get("target_kind") != kind
        or type(previous.get("connected")) is not bool
        or previous.get("probe_available", True) is not True
        or not valid_time(when)
        or datetime.fromisoformat(when) >= datetime.fromisoformat(stamp)
        or _target(previous.get("registered_target"), kind, environment) != target
    ):
        return ""
    outcome = "连接成功" if previous["connected"] else "连接失败"
    return f"（同一登记目标在 {when} {outcome}，只代表较早时点）"


def _service_history(public, environment, *, scoped, phase="", earlier_targets=None):
    probes = _record(public.get("recorded_service_native_probes"), environment)
    for kind, noun in (("database", "数据库"), ("broker", "消息代理")):
        seen = {}
        for key, target_kind, client in _PROBES:
            if target_kind != kind:
                continue
            probe = _record(probes.get(key), environment)
            stamp = probe.get("sampled_at")
            if probe.get("target_kind") != kind or not valid_time(stamp):
                continue
            target = _target(probe.get("registered_target"), kind, environment)
            if not target:
                continue
            connected = probe.get("connected")
            if connected is None and probe.get("probe_available") is False:
                state = _record(probe.get("process_state"), environment)
                label = "无法测量连接"
                if state.get("Running") is False and state.get("Status") == "exited":
                    label = "记录为容器已退出，" + label
            elif type(connected) is bool and probe.get("probe_available", True) is True:
                label = "连接成功" if connected else "连接失败"
            else:
                continue
            if (
                probe.get("configuration_origin")
                == "SupportLabSettings in this actual service container"
            ):
                label += "（取自该容器的配置）"
            earlier = (
                _earlier_connection(probes, key, kind, target, stamp, environment) if scoped else ""
            )
            if client in seen:
                # Two competing records cannot silently overwrite one another.
                seen[client] = None
            else:
                seen[client] = (target, f"{client} 在 {stamp} {label}{earlier}", bool(earlier))
        if not seen.get("API") or not seen.get("Worker"):
            continue
        api, worker = seen["API"], seen["Worker"]
        equal = [k for k, v in api[0].items() if worker[0][k] == v]
        different = [k for k in api[0] if k not in equal]
        if not different and worker[2] and earlier_targets is not None:
            earlier_targets.add(kind)
        summary = "，".join(
            "、".join(names) + suffix
            for names, suffix in ((equal, "相同"), (different, "不同"))
            if names
        )
        yield f"{phase}{noun}登记目标的{summary}。{api[1]}，{worker[1]}"
        if kind == "database":
            yield "连接结果不能代替对业务读取和 Worker 写入的验证"
        else:
            yield "两端连接须分别核实，无法从一端推断另一端"


_HARD_LIMIT = re.compile(
    r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z) "
    r"\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}: ERROR/MainProcess\] "
    r"Hard time limit \(([1-9][0-9]{0,5})s\) exceeded for "
    r"[A-Za-z_][A-Za-z0-9_.]{0,159}\[([a-fA-F0-9-]{36})\]"
)


def _native_deadline(public, task, body):
    """Project only a unique, time-stamped hard limit for the supplied original task."""
    lines = public.get("recorded_native_worker_error_lines")
    accepted = body.get("accepted_at")
    if not isinstance(lines, list) or len(lines) > 100 or not valid_time(accepted):
        return
    found = set()
    for line in lines:
        if not isinstance(line, str) or len(line) > 512:
            continue
        match = _HARD_LIMIT.fullmatch(line)
        if not match or not _same_task(match[3], task):
            continue
        stamp = re.sub(r"(\.\d{6})\d+Z$", r"\1Z", match[1])
        if valid_time(stamp) and datetime.fromisoformat(stamp) >= datetime.fromisoformat(accepted):
            found.add((match[1], match[2]))
    if len(found) == 1:
        stamp, seconds = found.pop()
        yield (f"{stamp} 的 Worker 错误日志记录原任务超过 {seconds} 秒硬时间限制，"
               "应按原始时点对照各阶段，仅凭先后不能确定因果")


def attached_records(packet, *, scoped=True, earlier_targets=None, quality=False):
    environment = (packet.get("confirmed_context") or {}).get("environment_id")
    public = _record(packet.get("provided_evidence"), environment)
    if not public:
        return ""
    items = []
    tasks = explicit_task_ids(packet["question"], public)
    if len(tasks) == 1:
        task = next(iter(tasks))
        response = _record(public.get("recorded_http_response"), environment)
        body = _record(response.get("body"), environment)
        if _same_task(body.get("id"), task):
            items.extend(_task_history(public, task, environment, scoped=scoped))
            if quality and scoped:
                items.extend(_native_deadline(public, task, body))
    items.extend(
        _service_history(public, environment, scoped=scoped, earlier_targets=earlier_targets)
    )
    if scoped:
        recovery = _record(public.get("recorded_prior_recovery_http"), environment)
        items.extend(_service_history(recovery, environment, scoped=True, phase="恢复后，"))
        items = list(dict.fromkeys(items))
    return "据你提供的历史记录，" + "。".join(items) + "。" if items else ""


def private_values(packet):
    """Do not repeat configuration values or private records as model-authored prose."""
    environment = (packet.get("confirmed_context") or {}).get("environment_id")
    public = _record(packet.get("provided_evidence"), environment)
    for group in (public, _record(public.get("recorded_prior_recovery_http"), environment)):
        probes = _record(group.get("recorded_service_native_probes"), environment)
        for key, _, _ in _PROBES:
            for name in (key, key + "_before"):
                probe = _record(probes.get(name), environment)
                target = _record(probe.get("registered_target"), environment)
                values = (target.get("host"), target.get("account"), probe.get("actual_account"))
                for value in values:
                    if isinstance(value, str) and value.strip():
                        yield value.strip().casefold()
        rows = group.get("recorded_worker_progress")
        if isinstance(rows, list):
            for row in rows:
                value = _record(row, environment).get("output")
                if isinstance(value, str) and value.strip():
                    yield value.strip().casefold()
