"""Render and compare only those probe readings visible in this answer request."""

import json
import re
from collections import Counter
from datetime import datetime

from .context_budget import TASK_ID_PATTERN, ContextBuilder, explicit_task_ids
from .observation_encoding import expand_compose_observations
from .status_query import worker_control_reading
from .task_answer import _literal, _user_response_details


def _timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", value
    ):
        return False
    try:
        return datetime.fromisoformat(value).utcoffset() is not None
    except ValueError:
        return False


def _user_record(packet):
    _, _, summary = _user_response_details(packet)
    response = (packet.get("provided_evidence") or {}).get("recorded_http_response")
    body = response.get("body") if isinstance(response, dict) else None
    identity = body.get("id") if isinstance(body, dict) else None
    parts = [summary] if summary else []
    if isinstance(identity, str) and re.fullmatch(TASK_ID_PATTERN, identity, re.I):
        parts.append(f"任务编号 {identity}")
        parts.extend(
            f"{name}={body[name]}"
            for name in ("accepted_at", "started_at", "finished_at")
            if _timestamp(body.get(name))
        )
        parts.extend(
            f"{name}=null"
            for name in ("started_at", "finished_at", "result")
            if name in body and body[name] is None
        )
    return "据你提供的响应，" + "，".join(parts) + "。" if parts else None


def _sample(entry, row, task_events):
    if not row or any(
        entry.get(k) != row.get(k) for k in ("tool_name", "environment_id", "observed_at")
    ):
        return None
    stamp = entry.get("observed_at")
    if not _timestamp(stamp):
        return None
    tool = row["tool_name"]
    result = row.get("result") or row.get("result_metadata") or {}
    args = row.get("arguments", {})
    if not isinstance(result, dict) or not isinstance(args, dict):
        return None
    if (
        result.get("environment_id", entry["environment_id"]) != entry["environment_id"]
        or args.get("environment_id", entry["environment_id"]) != entry["environment_id"]
        or result.get("observed_at", stamp) != stamp
    ):
        return None
    label = {
        "get_queue_status": "队列",
        "get_worker_status": "Worker 控制通道",
        "get_service_health": "服务",
        "check_database_connection": "数据库只读连接",
        "get_dependency_status": "下游依赖",
        "get_recent_logs": "日志",
    }.get(tool)
    if not label:
        return None
    subject = {
        "get_queue_status": "queue_name",
        "get_service_health": "service_id",
        "get_dependency_status": "dependency_id",
        "get_recent_logs": "service_id",
    }.get(tool)
    target = args.get(subject) if subject else None
    if subject:
        if not isinstance(target, str) or not target:
            return None
        if any(result.get(key, target) != target for key in (subject, subject.split("_")[0])):
            return None
        label = f"{_literal(target)} {label}"
    prefix = f"{stamp}，{label}"
    if result.get("status") == "error":
        reason = {
            "probe_timeout": "探针超时",
            "probe_unavailable": "探针暂不可用",
            "probe_contract_error": "探针结果不符合约定",
            "probe_failed": "探针执行失败",
        }.get(result.get("error_code"), "检查未成功")
        return f"{prefix}{reason}，无法据此确定目标状态"
    if result.get("status") != "ok" or result.get("error_code"):
        return None
    if tool == "get_worker_status" or (tool == "get_service_health" and target == "worker"):
        reading = worker_control_reading(result)
        if not reading:
            return None
        return f"{stamp}，{reading[0]}。仅凭控制响应无法判断进程状态或单个任务是否执行"
    if tool == "get_queue_status":
        depth = result.get("depth")
        if type(depth) is int and depth >= 0 and result.get("reachable", True) is True:
            return f"{prefix}深度为 {depth}，这个读数不能确定单条消息的去向"
    if tool == "check_database_connection":
        if result.get("reachable") is True and result.get("read_only") is True:
            return f"{prefix}成功，尚未验证业务写入或结果内容"
    if (
        tool in {"get_service_health", "get_dependency_status"}
        and type(result.get("reachable")) is bool
    ):
        return f"{prefix}在本次探测中" + ("可达" if result["reachable"] else "不可达")
    if tool == "get_recent_logs":
        if task_events:
            return f"{prefix}中，" + "。".join(task_events)
        return f"{prefix}已取样，未能从本次可见记录中核实指定任务的进度"
    return None


def _event_timeline(events):
    """Keep both ends of a long timeline, and repeat the date when the zone changes."""
    ordered = sorted(set(events), key=lambda e: (datetime.fromisoformat(e[0]), e[1]))
    visible = ordered if len(ordered) <= 6 else ordered[:3] + ordered[-3:]
    labels = []
    previous = None
    for i, (stamp, label) in enumerate(visible):
        if i == 3 and len(ordered) > 6:
            labels.append(f"另有 {len(ordered) - 6} 条未展开")
            previous = None
        moment = datetime.fromisoformat(stamp)
        group = moment.date(), moment.utcoffset()
        when = stamp[11:] if group == previous and stamp[10:11] == "T" else stamp
        labels.append(f"{when} {label}")
        previous = group
    return "、".join(labels)


def _linked_events(packet, catalog, observations):
    tasks = explicit_task_ids(packet["question"], packet.get("provided_evidence") or {})
    if not tasks:
        return {}
    data = {
        **packet,
        "observations": observations,
        "evidence_catalog": catalog,
        "evidence_policy": {"task_log_association": {"matched_task_ids": sorted(tasks)}},
    }
    records = {}
    for task, ref, event in ContextBuilder._task_event_rows(data, strict_window=True):
        if not _timestamp(event["observed_at"]):
            continue
        # Only a registered task profile can define the meaning of an event.
        # Its specialized composer handles that case.
        label = _literal(event["event"])
        elapsed = event.get("duration_ms")
        if type(elapsed) is int and elapsed >= 0:
            label += f"（记录字段 duration_ms 为 {elapsed} ms）"
        records.setdefault(ref, {}).setdefault(task, []).append((event["observed_at"], label))
    return {
        ref: [
            f"任务 {task} 的可见记录包括 " + _event_timeline(events)
            for task, events in list(rows.items())[:2]
        ]
        for ref, rows in records.items()
    }


class RuntimeEvidence:
    """Select read-only advice from validated, already displayed observations."""

    def __init__(self, packet, catalog):
        observations = expand_compose_observations(packet)
        counts = Counter(item.get("observation_id") for item in observations)
        environment = (packet.get("confirmed_context") or {}).get("environment_id")
        rows = {
            item["observation_id"]: item
            for item in observations
            if item.get("kind") == "tool"
            and counts[item.get("observation_id")] == 1
            and item.get("environment_id")
            and (not environment or item["environment_id"] == environment)
        }
        events = _linked_events(packet, catalog, observations)
        self.entries = {item["id"]: item for item in catalog}
        self.runtime = {
            key: _sample(item, rows.get(item["observation_id"]), events.get(key))
            for key, item in self.entries.items()
            if item["kind"] == "runtime"
        }
        self.failed = {
            key
            for key, item in self.entries.items()
            if key in self.runtime
            and (row := rows.get(item["observation_id"]))
            and (row.get("result") or row.get("result_metadata") or {}).get("status") == "error"
        }
        self.linked = [key for key in events if self.runtime.get(key)]
        self.readings = {
            key: (
                self.entries[key]["environment_id"],
                self.entries[key]["tool_name"],
                json.dumps(
                    rows[self.entries[key]["observation_id"]].get("arguments"), sort_keys=True
                ),
                text,
            )
            for key, text in self.runtime.items()
            if text
        }
        self.response = _user_record(packet)
        self.needs_check = re.search(
            r"如何|怎样|怎么|核实|核对|排查|判断|区分|对齐|查明|定位|原因|为什么|哪些|怎么办|下一步|确认",
            packet["question"],
        )

    def followup(self, shown):
        if not self.needs_check or not shown:
            return None
        tools = {self.entries[key]["tool_name"] for key in shown}
        if shown.intersection(self.linked):
            return "建议按同一任务编号，对照受理、领取与保存事件，并将用户查询时点和响应内容与结果记录逐项核对。"
        if "get_worker_status" in tools:
            return "建议先在同一环境核对目标 Worker 的进程、控制响应和队列订阅，再按原任务编号查领取与结果记录。"
        if "get_queue_status" in tools:
            return (
                "建议在同一时间窗比较生产端路由与消费者订阅，再按任务编号核对领取、处理和最终结果。"
            )
        if "get_recent_logs" in tools:
            return "建议补充原始请求编号和准确时间窗，核对同一目标的提交、执行和结果查询记录。"
        if "check_database_connection" in tools:
            return "建议按同一业务编号核对保存事件与实际查询结果，区分连接探测和业务记录。"
        if tools & {"get_service_health", "get_dependency_status"}:
            return "建议对照同一时间窗内调用方和目标服务的请求记录，分别核对连接、响应与业务结果。"
        return None
