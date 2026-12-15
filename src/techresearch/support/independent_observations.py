"""Render independent probes and attributed history without upgrading either to task facts."""

import re
from collections import Counter
from datetime import datetime

from .submitted_evidence import valid_time

_PROBES = {
    "probe.redis_connect_timeout": "建立连接超时",
    "probe.redis_read_timeout": "读取超时",
}


def _instant(value):
    return datetime.fromisoformat(value) if valid_time(value) else None


def independent_events(row, context, *, phases=None):
    """Accept only explicitly unassociated probes in the authorized log window."""
    args = row.get("arguments") or {}
    window = context.get("time_range") or {}
    if not isinstance(window, dict) or not isinstance(args, dict):
        return []
    if not context.get("environment_id") or args.get("environment_id") != context["environment_id"]:
        return []
    times = [_instant(v.get(field)) for v in (window, args) for field in ("since", "until")]
    if not all(times) or not times[0] <= times[2] <= times[3] <= times[1]:
        return []
    service = args.get("service_id")
    if not isinstance(service, str) or not service:
        return []
    result = row.get("result") or {}
    if not isinstance(result, dict):
        return []
    if result:
        logs = result.get("logs", [])
    else:
        common = row.get("common_log_fields", {})
        items = row.get("log_entries", [])
        if not isinstance(common, dict) or not isinstance(items, list):
            return []
        logs = [{**common, **item["value"]} for item in items
                if isinstance(item, dict) and isinstance(item.get("value"), dict)
                and not common.keys() & item["value"].keys()]
    if not isinstance(logs, list):
        return []
    matched = set()
    for event in logs:
        if not isinstance(event, dict) or "task_id" in event or event.get("service") != service:
            continue
        tag = event.get("event")
        if not isinstance(tag, str) or tag not in _PROBES or event.get("error_code") != tag[6:]:
            continue
        stamp = event.get("observed_at")
        when = _instant(stamp)
        if when and times[2] <= when <= times[3]:
            matched.add((when, stamp, _PROBES[tag]))
    if not matched:
        return []
    visible = sorted(matched)[:4]
    if phases is not None:
        phases.update(label for _, _, label in visible)
    shown = "、".join(f"{stamp} {label}" for _, stamp, label in visible)
    return [f"独立探测记录包括 {shown}。这些事件没有任务编号，不能归到某次业务操作"]


def _queue_reading(row, environment):
    args = row.get("arguments") or {}
    result = row.get("result") or {}
    if not isinstance(args, dict) or not isinstance(result, dict):
        return None
    stamp = row.get("observed_at")
    queue = args.get("queue_name")
    depth = result.get("depth")
    if (
        row.get("tool_name") != "get_queue_status"
        or row.get("kind") != "tool"
        or any(obj.get("environment_id") != environment for obj in (row, args))
        or result.get("environment_id", environment) != environment
        or result.get("status") != "ok" or result.get("error_code")
        or result.get("reachable") is not True
        or not isinstance(queue, str) or not queue or queue != result.get("queue")
        or not valid_time(stamp) or result.get("observed_at") != stamp
        or type(depth) is not int or not 0 <= depth <= 2**63 - 1
    ):
        return None
    return queue, stamp, depth


def earlier_depths(packet, current_rows):
    """Only compare earlier depths from the same registered target, labeled as user input."""
    environment = (packet.get("confirmed_context") or {}).get("environment_id")
    history = packet.get("provided_history")
    if not environment or not isinstance(history, list) or not re.search(
        r"队列|积压|消费|消息代理|queue", packet["question"], re.I
    ):
        return None
    current = {value for row in current_rows if (value := _queue_reading(row, environment))}
    if len(current) != 1:
        return None
    target, snapshot, _ = current.pop()
    candidates = []
    for group in history:
        if (not isinstance(group, dict) or group.get("environment_id") != environment
                or group.get("origin") != "actual_preceding_mcp_package_historical_attachment"
                or not isinstance(group.get("observations"), list)):
            continue
        start, end = _instant(group.get("started_at")), _instant(group.get("finished_at"))
        if not start or not end:
            continue
        for row in group["observations"]:
            if not isinstance(row, dict) or not (value := _queue_reading(row, environment)):
                continue
            queue, stamp, depth = value
            identity = row.get("observation_id")
            when = _instant(stamp)
            if (queue == target and start <= when <= end and when < _instant(snapshot)
                    and isinstance(identity, str) and identity):
                candidates.append((when, stamp, depth, identity))
    counts = Counter(t[3] for t in candidates)
    times = Counter(t[0] for t in candidates)
    items = [f"{stamp} 深度为 {depth}" for when, stamp, depth, key in sorted(candidates)
             if counts[key] == times[when] == 1]
    if items:
        return "据你提供的历史附件，同一队列在" + "、".join(items[-3:]) + "。这些读数只反映各自时点。"
    return None
