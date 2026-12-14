"""Read archived tool JSON as *document* evidence, never as a live response."""

import json
import re
from datetime import datetime

from .passages import passage_span
from .submitted_evidence import valid_time


def _unique_fields(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("ambiguous archive")
    return dict(pairs)


def _read(text):
    try:
        data = json.loads(text[text.index("{"):], object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    row = data.get("runtime", data)
    if not isinstance(row, dict) or row.get("kind") != "tool":
        return None
    result = row.get("result")
    args = row.get("arguments")
    if not isinstance(result, dict) or not isinstance(args, dict):
        return None
    env = row.get("environment_id")
    stamp = row.get("observed_at")
    obs = row.get("observation_id")
    if (not isinstance(env, str) or not env or env != args.get("environment_id")
            or result.get("environment_id", env) != env
            or not valid_time(stamp) or result.get("observed_at") != stamp
            or not isinstance(obs, str) or not obs):
        return None
    tool = row.get("tool_name")
    if tool not in ("get_worker_status", "check_database_connection"):
        return None
    return env, obs, stamp, tool, result


def _value(tool, result):
    if result.get("status") == "error":
        code = result.get("error_code")
        if code in ("probe_failed", "probe_timeout", "probe_unavailable", "probe_contract_error"):
            return f"采样未成功（{code}），不能据此确认服务状态", [code, "error"]
    if result.get("status") != "ok" or result.get("error_code"):
        return None
    if tool == "check_database_connection":
        if result.get("read_only") is True and result.get("reachable") is True:
            return "数据库只读连接成功", ["read_only", "reachable", "true"]
    if (tool == "get_worker_status" and result.get("response_state") == "no_response"
            and result.get("ping_responded") is False and result.get("queues_responded") is False):
        return "Worker 控制通道未收到回复，无法据此判断进程是否停止", ["no_response"]


def select(question, entries, delivered, *, focused=False):
    if not re.search("采样|状态观察|历史记录|归档记录|探针", question):
        return []
    db = re.search(r"数据库|postgres|database", question, re.I)
    worker = re.search(r"worker|工作进程", question, re.I)
    if focused and not re.search("历史|记录|探针|归档|采样结果|状态观察|采样失败", question):
        return []
    if focused and re.search(r"统计|监控|视图", question) and not re.search("历史|归档|探针", question):
        return []
    selected = {}
    targets = set()
    for key, item in delivered.items():
        source = entries.get(key)
        if not source or source["kind"] != "document":
            continue
        title = item.get("citation", {}).get("title") or ""
        if not re.search("归档|历史|archive", title, re.I):
            continue
        text = source["citation"]["quote"]
        row = _read(text)
        if not row:
            continue
        env, obs, stamp, tool, result = row
        if focused and (env, obs) in selected:
            if selected[env, obs][3]["quote"] not in text:
                return []
            continue
        if db and tool != "check_database_connection" or worker and tool != "get_worker_status":
            continue
        value = _value(tool, result)
        if not value:
            continue
        phrase, terms = value
        for label, part in item["citation"].get("passages", {}).items():
            if not all(t in part for t in [stamp, obs, env, *terms]):
                continue
            number = int(label.split(".")[-1])
            span = passage_span(source, item, number, number, grouped=True)
            if not span or text[slice(*span)] != part:
                continue
            start = source["citation"]["start"]
            witness = {"quote": part, "start": start + span[0], "end": start + span[1]}
            targets.add((env, tool))
            selected.setdefault((env, obs), (
                datetime.fromisoformat(stamp), f"归档在 {stamp} 的记录显示，{phrase} [{key}]。", key, witness,
            ))
    if len(targets) > 1:
        return []
    return sorted(selected.values(), key=lambda record: record[0])[:2]
