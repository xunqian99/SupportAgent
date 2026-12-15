"""Render and compare only those probe readings visible in this answer request."""

import json
import re
from collections import Counter
from datetime import datetime

from .context_budget import TASK_ID_PATTERN, ContextBuilder, explicit_task_ids
from .independent_observations import earlier_depths, independent_events
from .observation_encoding import expand_compose_observations
from .status_query import worker_control_reading
from .submitted_evidence import attached_records, consistent_response, valid_time
from .task_answer import _literal, _user_response_details

_TIMING = re.compile(r"耗时|多长时间|间隔|多久|时长|时间线|延迟|超时|缓慢|排队等待|用时")
_COMPONENTS = {
    "get_worker_status": re.compile(r"worker|消费者|工作进程|订阅|控制响应|控制通道", re.I),
    "get_queue_status": re.compile(r"队列|积压|broker|消息代理", re.I),
    "check_database_connection": re.compile(r"数据库|postgres|存储|落库|入库", re.I),
    "get_dependency_status": re.compile(r"下游|依赖"),
}
_RETRY = re.compile(r"重试|重发|重新提交|重复执行|幂等|副作用")


def _interval(start, end):
    if not valid_time(start) or not valid_time(end):
        return None
    duration = datetime.fromisoformat(end) - datetime.fromisoformat(start)
    if duration.days < 0:
        return None
    ms, rest = divmod(duration.microseconds, 1000)
    ms += (duration.days * 86400 + duration.seconds) * 1000
    return (f"{ms}.{rest:03d}".rstrip("0").rstrip(".")) + " ms"


def _user_record(packet, *, include_intervals):
    response = (packet.get("provided_evidence") or {}).get("recorded_http_response")
    body = response.get("body") if isinstance(response, dict) else None
    if isinstance(body, dict):
        # Public status fields are identifiers, not arbitrary strings or links.
        clean = {
            k: v
            for k, v in body.items()
            if v is None or (isinstance(v, str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}", v))
        }
        response = {**response, "body": clean}
    _, _, summary = _user_response_details(
        {"provided_evidence": {"recorded_http_response": response}}
    )
    identity = body.get("id") if isinstance(body, dict) else None
    parts = [summary] if summary else []
    if isinstance(identity, str) and re.fullmatch(TASK_ID_PATTERN, identity, re.I):
        parts.append(f"任务编号 {identity}")
        parts.extend(
            f"{name}={body[name]}"
            for name in ("accepted_at", "started_at", "finished_at")
            if valid_time(body.get(name))
        )
        parts.extend(
            f"{name}=null"
            for name in ("started_at", "finished_at", "result")
            if name in body and body[name] is None
        )
        if include_intervals and _TIMING.search(packet["question"]):
            started = body.get("started_at")
            if delay := _interval(body.get("accepted_at"), started):
                parts.append(f"受理到开始相隔 {delay}，不能据此精确计算排队时间")
            if running := _interval(started, body.get("finished_at")):
                parts.append(f"开始到结束相隔 {running}")
            elif valid_time(started):
                parts.append("缺少可核对的结束时点，无法确认完整执行时长")
    return "据你提供的响应，" + "，".join(parts) + "。" if parts else None


def _sample(entry, row, task_events, *, scoped=True):
    if not row or any(
        entry.get(k) != row.get(k) for k in ("tool_name", "environment_id", "observed_at")
    ):
        return None
    stamp = entry.get("observed_at")
    if not valid_time(stamp):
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
            link = "探针可达，" if scoped and result.get("reachable") is True else ""
            return f"{prefix}{link}深度为 {depth}，这个读数不能确定单条消息的去向"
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


def _linked_events(packet, catalog, observations, *, include_intervals, event_names=None):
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
    times = {}
    for task, ref, event in ContextBuilder._task_event_rows(data, strict_window=True):
        if not valid_time(event["observed_at"]):
            continue
        # Only a registered task profile can define the meaning of an event.
        # Its specialized composer handles that case.
        label = _literal(event["event"])
        elapsed = event.get("duration_ms")
        if type(elapsed) is int and elapsed >= 0:
            label += f"（记录字段 duration_ms 为 {elapsed} ms）"
        records.setdefault(ref, {}).setdefault(task, []).append((event["observed_at"], label))
        if event_names is not None and len(tasks) == 1:
            event_names.setdefault(ref, set()).add(event["event"])
        if include_intervals and _TIMING.search(packet["question"]):
            times.setdefault((ref, task), {}).setdefault(event["event"], []).append(
                event["observed_at"]
            )

    def describe(ref, task, events):
        summary = f"任务 {task} 的可见记录包括 " + _event_timeline(events)
        stamps = times.get((ref, task), {})
        starts = stamps.get("downstream.request_started", [])
        ends = stamps.get("downstream.request_timeout", []) + stamps.get(
            "downstream.request_completed", []
        )
        if len(starts) == len(ends) == 1 and (delta := _interval(starts[0], ends[0])):
            end = "超时" if "downstream.request_timeout" in stamps else "完成"
            summary += f"。下游请求开始与{end}事件的时间戳间隔为 {delta}，仅反映这一段"
        return summary

    return {
        ref: [describe(ref, task, events) for task, events in list(rows.items())[:2]]
        for ref, rows in records.items()
    }


class RuntimeEvidence:
    """Select read-only advice from validated, already displayed observations."""

    def __init__(self, packet, catalog, *, include_attachments=True, scoped=True, quality=False,
                 complete=False):
        if scoped and not consistent_response(packet):
            packet = {**packet, "provided_evidence": {}, "provided_history": []}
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
        event_names = {}
        events = _linked_events(
            packet,
            catalog,
            observations,
            include_intervals=include_attachments,
            event_names=event_names,
        )
        self.entries = {item["id"]: item for item in catalog}
        task_keys = list(events)
        self.distinct_phases = set()
        if complete:
            for key, entry in self.entries.items():
                if entry.get("tool_name") != "get_recent_logs":
                    continue
                row = rows.get(entry["observation_id"])
                phases = set()
                if row and (extra := independent_events(row, packet.get("confirmed_context") or {}, phases=phases)):
                    events[key] = [*events.get(key, []), *extra]
                    if len(phases) > 1:
                        self.distinct_phases.add(key)
        self.runtime = {
            key: _sample(item, rows.get(item["observation_id"]), events.get(key), scoped=scoped)
            for key, item in self.entries.items()
            if item["kind"] == "runtime"
        }
        self.failed = {
            key
            for key, item in self.entries.items()
            if self.runtime.get(key)
            and (row := rows.get(item["observation_id"]))
            and (row.get("result") or row.get("result_metadata") or {}).get("status") == "error"
        }
        self.linked = [key for key in task_keys if self.runtime.get(key)]
        self.independent = [
            key for key in events if key not in task_keys and self.runtime.get(key)
        ]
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
        valid = self.readings.keys() - self.failed
        db = [k for k in self.entries if self.entries[k].get("tool_name") == "check_database_connection"]
        self.single_read_success = (
            len(db) == 1 and db[0] in valid
        )
        self.event_names = {name for key in valid for name in event_names.get(key, ())}
        depths = {
            self.readings[key]
            for key in valid
            if self.entries[key]["tool_name"] == "get_queue_status"
        }
        self.single_depth = len(depths) == 1
        self.earlier_targets = set()
        self.response = _user_record(packet, include_intervals=include_attachments)
        if include_attachments:
            extra = attached_records(packet, scoped=scoped, earlier_targets=self.earlier_targets,
                                     quality=quality)
            if extra:
                self.response = (self.response or "") + extra
            if complete:
                valid_rows = [rows[self.entries[key]["observation_id"]] for key in valid]
                if prior := earlier_depths(packet, valid_rows):
                    self.response = (self.response or "") + prior
        # Never select a new target here. The reading must already have passed
        # the same identity, environment and timestamp checks as a user-visible O.
        self.requested = [
            key
            for key in self.readings
            if scoped
            and (pattern := _COMPONENTS.get(self.entries[key]["tool_name"]))
            and pattern.search(packet["question"])
        ]
        self.retry = scoped and _RETRY.search(packet["question"])
        self.needs_check = re.search(
            r"如何|怎样|怎么|核实|核对|排查|判断|区分|对齐|查明|定位|原因|为什么|哪些|怎么办|下一步|确认",
            packet["question"],
        )

    def contradicts(self, text):
        """Catch contradictory claims about already verified, single-scope samples."""
        if re.search(
            r"(?:时间差|间隔|相差).{0,8}(?:是|为|等于|即|算作)(?:精确)?排队(?:时间|耗时|时长)", text
        ):
            return not re.search(r"不能|不等于|并非|无法|未必|不应", text)
        if not re.search(r"无法|不能|没有|尚未|不清楚|未知", text):
            return False
        if re.search(r"仅凭|只凭|另一|其他|不同环境|当前实时|后续|始终|长期|现在|下一次", text):
            return False
        if self.single_depth and re.search(
            r"(?:判断|确认|确定|得知|核实|获知)\s*(?:本次|该|此|目标)?"
            r"(?:(?:Redis\s*)?消息代理)?队列(?:中|的|积压|具体|当前|有无|消息|是否|存在)*"
            r"(?:(?:深度|长度)(?!持续|变化|是否|增长|趋势|下降)|未消费消息)",
            text,
            re.I,
        ):
            return True
        if self.event_names & {"task.received", "task.started"} and re.search(
            r"(?:任务|消息).{0,16}是否(?:已经|已)?(?:被)?(?:消费|领取|接收)(?!完|成功)", text
        ):
            return True
        if "broker" in self.earlier_targets and re.search(
            r"worker.{0,10}退出前.{0,16}(?:相同|一致).{0,6}(?:地址|目标)", text, re.I
        ):
            return True
        return False

    def followup(self, shown):
        if self.retry and (shown or self.response):
            return (
                "建议先按原任务编号核对最新业务状态、写入记录和下游副作用，"
                "再核实幂等键、去重范围及重试策略。只读检查不能代为重试，也无法保证重复执行无副作用。"
            )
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
