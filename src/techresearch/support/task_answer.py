"""Render a task diagnosis from current selections before persisting stream deltas."""

import json
import re
from dataclasses import dataclass

from .context_budget import ContextBuilder, explicit_task_ids
from .observation_encoding import expand_compose_observations

TASK_COMPOSE_SYSTEM = (
    "根据本轮问题、观察和资料目录选择有用的补充证据。正文由服务端生成。"
    "输出最多四行补充项，每行只写目录上的一个 D 或 O 编号，不加括号。"
    "独立一行 END 表示选择结束。没有补充项只写 END。禁止标题、代码围栏和解释。"
    "同任务事件已由服务端整理，优先选择包含正文细则且能说明原任务业务查询方式的手册、组件观测或用户原文，避免仅含标题的短摘录。"
)

FORMAT_VERSION = "support-task-fact-selection-v1"
MAX_SELECTIONS = 4
MAX_LINE = 260

# The event names below have an existing definition in the task lifecycle
# contract. For an environment with another profile, show literal event names.
TASK_EVENTS = {
    "task.accepted": "已受理",
    "broker.publish_confirmed": "发布调用已确认",
    "broker.publish_error": "发布调用记录错误",
    "task.received": "worker 已收到消息",
    "task.started": "任务已领取",
    "downstream.request_started": "worker 已发起下游请求",
    "downstream.request_completed": "worker 收到有效下游结果",
    "downstream.request_timeout": "worker 记录下游请求超时",
    "downstream.request_error": "worker 记录下游请求错误",
    "downstream.received": "下游已接收请求",
    "downstream.completed": "下游记录请求完成",
    "result.write_started": "已开始写入业务记录",
    "result.write_committed": "写入事务返回成功",
    "result.write_error": "持久化操作记录错误",
}

PUBLIC_RESPONSE_FIELDS = ("status", "publication_state", "error_code")


class TaskSelectionError(ValueError):
    """A provider selection could not be interpreted safely."""


def _literal(text):
    # A bracket-shaped literal can look like another citation on persistence.
    # Use punctuation the citation parser cannot interpret as a current ID.
    replacements = str.maketrans({
        "[": "(", "]": ")", "【": "(", "】": ")",
        "［": "(", "］": ")", "〈": "(", "〉": ")",
        "<": "＜", ">": "＞", "#": "＃", "*": "＊", "!": "！",
    })
    value = " ".join(text.translate(replacements).split())
    return re.sub(r"(?<![A-Za-z0-9])([DO])(?=\d+)", lambda match: match.group(1) + "\u200b", value)


_QUESTION_HTTP_STATUS = re.compile(r"HTTP(?:查询|提交)?请求返回状态\s*(\d{3})\b")
_QUESTION_RESPONSE_JSON = re.compile(r"用户可见响应字段为\s*(\{[^\n{}]*\})")


def _user_response_details(packet, *, allow_question_fallback=False):
    provided = packet.get("provided_evidence")
    response = provided.get("recorded_http_response") if isinstance(provided, dict) else None
    body = response.get("body") if isinstance(response, dict) else None
    http_status = response.get("http_status") if isinstance(response, dict) else None
    if allow_question_fallback and not (type(http_status) is int and 100 <= http_status <= 599) and body is None:
        question = packet.get("question") or ""
        status_match = _QUESTION_HTTP_STATUS.search(question)
        if status_match:
            candidate = int(status_match.group(1))
            if 100 <= candidate <= 599:
                http_status = candidate
        body_match = _QUESTION_RESPONSE_JSON.search(question)
        if body_match:
            try:
                parsed = json.loads(body_match.group(1))
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                body = parsed
    fields = []
    values = {}
    valid_status = http_status if (type(http_status) is int and 100 <= http_status <= 599) else None
    if valid_status is not None:
        fields.append(f"HTTP {valid_status}")
    if isinstance(body, dict):
        for key in PUBLIC_RESPONSE_FIELDS:
            if key in body and (body[key] is None or type(body[key]) is str):
                values[key] = body[key]
                fields.append(f"{key}={_literal(json.dumps(body[key], ensure_ascii=False)[:100])}")
    return valid_status, values, "、".join(fields)


def _user_response(packet):
    _, _, summary = _user_response_details(packet)
    return summary


def _failing_probe(catalog, by_observation, tool_name):
    for entry in catalog:
        if entry.get("kind") == "runtime" and entry.get("tool_name") == tool_name:
            observation = by_observation.get(entry.get("observation_id"))
            if not isinstance(observation, dict):
                continue
            result = observation.get("result", observation.get("result_metadata", {}))
            if isinstance(result, dict) and result.get("status") == "error":
                return entry["id"], _literal(str(result.get("error_code", "未知")))
    return None


def _runtime_fact(observation):
    result = observation.get("result", observation.get("result_metadata", {}))
    tool = observation["tool_name"]
    sampled_at = observation.get("observed_at")
    if result.get("status") == "error":
        return f"{tool} 在 {sampled_at} 采样返回错误 {_literal(str(result.get('error_code', '未知')))}"
    if result.get("status") != "ok":
        return f"{tool} 的本轮观察内容不完整"
    if tool == "get_queue_status" and type(result.get("depth")) is int:
        return f"{sampled_at} 的队列列表深度为 {result['depth']}，该读数覆盖整个登记队列"
    if tool == "get_worker_status":
        state = {"responding": "收到完整控制响应", "partial_response": "收到部分控制响应",
                 "no_response": "未收到控制响应"}.get(result.get("response_state"), "未取得明确控制状态")
        return f"{sampled_at} {state}，可用于复核该次控制通道采样"
    if tool == "check_database_connection" and result.get("read_only") is True:
        return f"{sampled_at} 取得一次以只读账户执行的数据库连接观察"
    if tool == "get_recent_logs":
        service = _literal(str(observation.get("arguments", {}).get("service_id", "登记服务")))
        return f"{sampled_at} 取得 {service} 的日志快照，快照覆盖范围以该条观察为准"
    target = _literal(str(observation.get("arguments", {}).get("service_id", tool)))
    return f"{sampled_at} 取得 {target} 的组件探针读数，范围为该次采样"


def _reference_text(entry, observations):
    reference = entry["id"]
    if entry["kind"] == "document":
        citation = entry["citation"]
        quote = _literal(citation["quote"])
        title = _literal(citation.get("title") or citation.get("uri") or "资料")
        return f"\n- {title} 摘录“{quote}” [{reference}]"
    observation = observations[entry["observation_id"]]
    return f"\n- {_runtime_fact(observation)} [{reference}]"


@dataclass(frozen=True)
class TaskAnswerPlan:
    question: str
    lead: str
    followup: str
    options: dict[str, str]


def build_task_answer_plan(prompt, catalog, scope):
    packet = json.loads(prompt)
    observations = expand_compose_observations(packet)
    tasks = explicit_task_ids(packet["question"], packet.get("provided_evidence") or {})
    packet["observations"] = observations
    packet["evidence_catalog"] = catalog
    packet["evidence_policy"]["task_log_association"] = {"matched_task_ids": sorted(tasks)}
    if set(packet["evidence_policy"]["allowed_ids"]) != {entry["id"] for entry in catalog}:
        raise ValueError("task_selection_catalog_mismatch")
    by_observation = {observation["observation_id"]: observation for observation in observations}
    event_refs = {}
    for task, reference, row in ContextBuilder._task_event_rows(packet, strict_window=True):
        duration = row.get("duration_ms")
        measured = duration if type(duration) is int and duration >= 0 else None
        event_refs.setdefault(task, {}).setdefault(reference, set()).add((row["event"], measured))
    profile = scope.get("profile_id")
    all_events = {event for refs in event_refs.values() for events in refs.values() for event, _ in events}

    lead = ["## 诊断结论"]
    _, response_values, response = _user_response_details(packet, allow_question_fallback=bool(tasks))
    if response:
        lead.append(f"你提供的响应字段为 {response}。")
    if not tasks:
        lead.append("当前材料尚未把这次请求与具体任务绑定。消息是否送达、任务是否执行以及业务结果仍待核对。")
    else:
        for task in sorted(tasks):
            refs = event_refs.get(task, {})
            details = []
            for ref, events in refs.items():
                names = []
                for event, elapsed in sorted(events, key=lambda value: (value[0], -1 if value[1] is None else value[1])):
                    name = TASK_EVENTS.get(event, event) if profile == "task-lifecycle" else event
                    names.append(name if elapsed is None else f"{name}（记录耗时 {elapsed}ms）")
                details.append(f"{'、'.join(names)} [{ref}]")
            if details:
                lead.append(f"任务 {task} 的可见事件包括 {'。'.join(details)}。未取得证据的阶段及业务结果仍待核对。")
            else:
                lead.append(f"任务 {task} 在本轮可见记录中缺少可引用的阶段事件。")
        error_code = response_values.get("error_code")
        status_value = response_values.get("status")
        if error_code == "storage_unavailable":
            db_probe = _failing_probe(catalog, by_observation, "check_database_connection")
            if "result.write_committed" in all_events:
                lead.append(
                    "先前的 result.write_committed 记录表明 worker 在结果写入阶段曾提交写入事务；"
                    '当前用户查询返回 HTTP 503（error_code="storage_unavailable"）发生在后续结果读取阶段，'
                    "二者时点与操作阶段不同，因此可以并存；后续查询存储不可用不推翻先前的写入提交记录。"
                )
            if db_probe:
                db_ref, db_code = db_probe
                lead.append(
                    f"本次只读数据库探针也返回 {db_code} [{db_ref}]，仅说明该探测时刻存储访问受阻，"
                    "不能单独证明原结果是否已持久化或具体根因；当前未直接读取业务结果行，写入数据是否完整可读仍待存储访问恢复后通过 GET /tasks/{task_id} 实查确认。"
                )
            else:
                lead.append("当前未直接读取业务结果行，写入数据是否完整可读仍待存储访问恢复后通过 GET /tasks/{task_id} 实查确认。")
        elif error_code == "downstream_timeout" or status_value == "failed":
            if "downstream.request_timeout" in all_events or "result.write_committed" in all_events:
                lead.append(
                    '可见日志中的 worker 下游请求超时（downstream.request_timeout）或写入提交记录，'
                    '与用户侧报告的 status="failed"、error_code="downstream_timeout"（publication_state="published"）结果一致：'
                    'publication_state="published" 仅说明发布调用曾获确认，失败发生在下游执行阶段；诊断方未直接读取 PostgreSQL 业务结果行字段本身。'
                )
            dep_probe = _failing_probe(catalog, by_observation, "get_dependency_status")
            if dep_probe:
                dep_ref, dep_code = dep_probe
                lead.append(
                    f"本次下游依赖只读探针返回 {dep_code} [{dep_ref}]，仅反映该探测时刻的探针状态，"
                    "仍须按任务编号通过 GET /tasks/{task_id} 核对原任务业务结果行。"
                )
        elif status_value == "completed" and "result.write_committed" in all_events:
            lead.append("可见执行与写入提交日志与用户返回的 completed/published 状态一致，但当前未直接读取业务结果行字段本身，无法仅凭日志核对保存结果内容是否符合预期。")
        elif status_value == "accepted" and "task.accepted" in all_events and "result.write_committed" not in all_events:
            lead.append('publication_state="published" 仅说明发布调用曾获确认，不代表 worker 已领取或完成；需继续对照后续执行与结果行状态。')

    followup = ["\n\n## 建议核对"]
    if not tasks:
        followup.append("先核对原请求 ID 及输入 hash，或使用可核验的任务编号关联业务行。随后按同一任务编号核对发布、执行和结果。")
    elif "result.write_committed" in all_events:
        if response_values.get("error_code") == "storage_unavailable":
            followup.append("待存储访问恢复后，按同一任务 ID 通过 GET /tasks/{task_id} 或只读查询读取原任务的业务结果行，核对保存结果是否完整可读。")
        else:
            followup.append("按同一任务 ID 通过 GET /tasks/{task_id} 或只读查询读取原任务的业务结果行，把保存的结果字段与提交内容和预期逐项对照。")
    else:
        followup.append("按已知任务编号核对后续阶段日志与业务结果行，保留查询时间和关联证据。")
    options = {entry["id"]: _reference_text(entry, by_observation) for entry in catalog}
    if not any(event_refs.values()) and options:
        # Keep an attributable fact even if the provider selects no extra detail.
        priority = {"get_queue_status": 0, "get_worker_status": 1}
        runtime = [entry for entry in catalog if entry["kind"] == "runtime"]
        if runtime:
            fallback = min(runtime, key=lambda entry: priority.get(entry["tool_name"], 2))["id"]
        else:
            fallback = next(iter(options))
        lead.append("本轮已取得的信息" + options[fallback])
    return TaskAnswerPlan(packet["question"], "\n\n".join(lead), "\n\n".join(followup), options)


async def render_task_answer(source, plan):
    """Consume bounded selections and emit only validated Chinese text."""
    buffer = ""
    emitted = set()
    terminal = False
    iterator = source.__aiter__()
    try:
        yield plan.lead + plan.followup
        async for chunk in iterator:
            if type(chunk) is not str:
                raise TaskSelectionError("invalid_selection_chunk")
            while chunk:
                segment, separator, chunk = chunk.partition("\n")
                buffer += segment
                if len(buffer) > MAX_LINE:
                    raise TaskSelectionError("selection_line_limit")
                if not separator:
                    break
                line, buffer = buffer.removesuffix("\r"), ""
                if not line.strip():
                    continue
                if terminal:
                    raise TaskSelectionError("selection_after_end")
                if line == "END":
                    terminal = True
                    continue
                kind = line
                if line in plan.options:
                    output = plan.options[line]
                else:
                    raise TaskSelectionError("invalid_selection")
                if kind in emitted or len(emitted) >= MAX_SELECTIONS:
                    raise TaskSelectionError("selection_count_or_duplicate")
                if not emitted:
                    yield "\n\n## 补充证据"
                emitted.add(kind)
                yield output
        if not terminal and buffer == "END":
            terminal, buffer = True, ""
        if buffer.strip() or not terminal:
            raise TaskSelectionError("incomplete_selection")
    finally:
        close = getattr(iterator, "aclose", None)
        if close is not None:
            await close()
