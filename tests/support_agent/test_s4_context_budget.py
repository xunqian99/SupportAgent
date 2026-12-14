"""TC-S4-09: complete request sizing, protected input and traceable excerpts."""

import json
from copy import deepcopy

import pytest

from techresearch.support.agent import SupportReActEngine
from techresearch.support.runtime import SupportRunRuntime

from .stream_fixture import scripted_stream


class CharacterCounter:
    """Only for deterministic boundary assertions; never a product fallback."""

    tokenizer_id = "test-character-sizing-v1"
    counting_method = "test-only-characters"

    def count(self, text):
        return len(text)


def request_text(system, prompt, schema):
    """Independently reconstruct the adapter's actual textual messages."""
    return json.dumps([
        {"role": "system", "content": system + "\n只返回JSON，严格遵守此schema：" + json.dumps(schema.model_json_schema(), ensure_ascii=False)},
        {"role": "user", "content": prompt},
    ], ensure_ascii=False, separators=(",", ":"))


@scripted_stream
class RecordingModel:
    def __init__(self, actions=None, order=None):
        self.actions = iter(actions or [{"kind": "finish", "answer": "[预算测试夹具]"}])
        self.requests = []
        self.order = order

    async def generate(self, system, prompt, schema):
        self.requests.append((request_text(system, prompt, schema), json.loads(prompt)))
        if self.order is not None:
            self.order.append("provider")
        return schema.model_validate(next(self.actions))


class NoRetrieval:
    async def search(self, *args, **kwargs):
        raise AssertionError("this case does not retrieve")


class LargeTool:
    def __init__(self, text):
        self.text = text

    async def call(self, name, arguments):
        return {"status": "ok", "observed_at": "2026-11-22T00:00:00Z", "logs": self.text}


def engine(model, *, counter=None, tools=None, hook=None):
    return SupportReActEngine(
        model, NoRetrieval(), tools or LargeTool(""), owner_id="owner",
        allowed_tools={"get_recent_logs"}, counter=counter or CharacterCounter(), event_hook=hook,
    )


@pytest.mark.asyncio
async def test_current_question_is_sent_once_without_removing_identical_earlier_question():
    model = RecordingModel()
    messages = [
        {"message_id": "old-user", "role": "user", "content": "同一个问题"},
        {"message_id": "old-assistant", "role": "assistant", "content": "旧回答"},
        {"message_id": "current-user", "role": "user", "content": "同一个问题"},
    ]
    await engine(model).run("同一个问题", messages=messages)
    data = model.requests[0][1]
    assert data["question"] == "同一个问题"
    assert [item.get("message_id") for item in data["messages"]] == ["old-user", "old-assistant"]


@pytest.mark.asyncio
async def test_essential_input_over_budget_never_calls_provider_or_truncates_question():
    model = RecordingModel()
    question = "重要问题中文🙂" * 3000
    with pytest.raises(ValueError, match="context_budget_exceeded"):
        await engine(model).run(question, confirmed_context={"environment_id": "demo-a"})
    assert model.requests == []


@pytest.mark.asyncio
async def test_exact_total_budget_and_one_over_include_adapter_schema():
    baseline = RecordingModel()
    await engine(baseline).run("q")
    overhead = len(baseline.requests[0][0]) - 1
    assert 0 < overhead < 12000
    exact = RecordingModel()
    await engine(exact).run("q" * (12000 - overhead))
    assert len(exact.requests[0][0]) == 12000
    over = RecordingModel()
    with pytest.raises(ValueError, match="context_budget_exceeded"):
        await engine(over).run("q" * (12001 - overhead))
    assert over.requests == []


@pytest.mark.asyncio
async def test_long_history_is_bounded_and_summary_keeps_message_ranges_and_scope():
    messages = [
        {"message_id": f"history-{i}", "role": "user" if i % 2 == 0 else "assistant",
         "content": f"历史记录{i}：" + "当时 worker 不可达，不代表现在状态。" * 120,
         "environment_id": "old-environment", "created_at": "2026-11-21T00:00:00Z"}
        for i in range(20)
    ]
    messages.append({"message_id": "current", "role": "user", "content": "现在检查 worker"})
    original = deepcopy(messages)
    model = RecordingModel()
    await engine(model).run("现在检查 worker", messages=messages, confirmed_context={"environment_id": "new-environment"})
    wire, data = model.requests[0]
    assert len(wire) <= 12000
    assert data["confirmed_context"] == {"environment_id": "new-environment"}
    assert len(data["messages"]) <= 11
    assert data.get("history_summary"), "older history was dropped without a sourced summary"
    by_id = {item["message_id"]: item for item in messages}
    for summary in data["history_summary"]:
        source = by_id[summary["message_id"]]
        assert summary["excerpt"] == source["content"][summary["start"]:summary["end"]]
        assert summary["environment_id"] == source["environment_id"]
        assert summary["created_at"] == source["created_at"]
    assert messages == original


@pytest.mark.asyncio
async def test_every_loop_request_is_bounded_and_original_observation_remains_available():
    text = "2026-11-22 worker INFO waiting\n" * 1000 + "worker ERROR socket_timeout\n"
    model = RecordingModel([
        {"kind": "call_tool", "tool_name": "get_recent_logs", "arguments": {"environment_id": "demo-a"}},
        {"kind": "call_tool", "tool_name": "get_recent_logs", "arguments": {"environment_id": "demo-a"}},
        {"kind": "finish", "answer": "[预算测试夹具] 需核对超时。"},
    ])
    events = []

    async def hook(kind, payload):
        events.append((kind, payload))

    result = await engine(model, tools=LargeTool(text), hook=hook).run("worker socket_timeout 是什么原因？")
    assert len(model.requests) == 3
    assert all(len(wire) <= 12000 for wire, _ in model.requests)
    assert result.observations[0]["result"]["logs"] == text
    saved = [payload for kind, payload in events if kind == "observation.recorded"]
    assert len(saved) == 2
    assert saved[0]["observation_id"] == result.observations[0]["observation_id"]
    assert saved[0]["result"]["logs"] == text
    assert "socket_timeout" in json.dumps(model.requests[-1][1]["observations"], ensure_ascii=False)


@pytest.mark.asyncio
async def test_context_metadata_is_committed_before_provider_and_omits_body():
    order = []
    events = []
    model = RecordingModel(order=order)

    async def hook(kind, payload):
        order.append(kind)
        events.append((kind, payload))

    await engine(model, hook=hook).run("正文不得复制进预算元数据", context_revision=7)
    assert order[0:2] == ["context.built", "provider"]
    metadata = events[0][1]
    assert metadata["total_sizing_tokens"] == len(model.requests[0][0])
    assert metadata["tokenizer_id"] == CharacterCounter.tokenizer_id
    assert metadata["context_revision"] == 7
    assert "正文不得复制进预算元数据" not in json.dumps(metadata, ensure_ascii=False)
    assert metadata["rule_version"]


@pytest.mark.asyncio
@pytest.mark.parametrize("prior_count", [0, 11, 12])
async def test_empty_and_twelve_thirteen_message_windows(prior_count):
    """TC-S4-09: question plus at most eleven full historical messages."""
    messages = [
        {"message_id": f"prior-{i}", "role": "assistant", "content": f"先前回答{i}"}
        for i in range(prior_count)
    ]
    messages.append({"message_id": "current", "role": "user", "content": "当前问题"})
    model = RecordingModel()
    await engine(model).run("当前问题", messages=messages)
    data = model.requests[0][1]
    assert len(data["messages"]) == min(prior_count, 11)
    assert [item["message_id"] for item in data["history_summary"]] == (["prior-0"] if prior_count == 12 else [])
    assert all(item["message_id"] != "current" for item in data["messages"])


@pytest.mark.asyncio
async def test_messages_removed_from_recent_window_can_still_have_sourced_excerpts():
    messages = [{
        "message_id": "long-recent", "role": "assistant", "content": "worker 旧观察\n" * 3000,
        "environment_id": "demo-old", "created_at": "2026-11-21T00:00:00Z",
    }]
    model = RecordingModel()
    await engine(model).run("worker 现在如何", messages=messages)
    data = model.requests[0][1]
    assert data["messages"] == []
    assert data["history_summary"], "evicted recent history lost all sourced excerpts"
    excerpt = data["history_summary"][0]
    assert excerpt["message_id"] == "long-recent"
    assert excerpt["excerpt"] == messages[0]["content"][excerpt["start"]:excerpt["end"]]


@pytest.mark.asyncio
async def test_unsourced_history_never_receives_invented_persistent_ids():
    model = RecordingModel()
    messages = [{"role": "assistant", "content": "没有持久来源的历史"} for _ in range(14)]
    await engine(model).run("查询文档", messages=messages)
    data = model.requests[0][1]
    assert data["history_summary"] == []
    assert all("message_id" not in item for item in data["messages"])


@pytest.mark.asyncio
@pytest.mark.parametrize("is_log", [True, False])
async def test_observation_excerpt_encoding_and_ranges_round_trip_to_saved_record(is_log):
    text = 'worker "超时" 🙂\n' * 1500

    class Tool:
        async def call(self, name, arguments):
            return {"logs" if is_log else "details": text}

    model = RecordingModel([
        {"kind": "call_tool", "tool_name": "get_recent_logs", "arguments": {}},
        {"kind": "finish", "answer": "测试观察来源"},
    ])
    result = await engine(model, tools=Tool()).run("worker 超时")
    excerpt = model.requests[-1][1]["observations"][0]
    source = excerpt["source"]
    raw_result = result.observations[0]["result"]
    if is_log:
        original = raw_result["logs"]
        assert source["path"] == "/result/logs"
        assert source["encoding"] == "unicode-string"
    else:
        original = json.dumps(raw_result, ensure_ascii=False, separators=(",", ":"))
        assert source["path"] == "/result"
        assert source["encoding"] == "canonical-json"
    assert excerpt["excerpt"] == original[source["start"]:source["end"]]
    assert source["observation_id"] == result.observations[0]["observation_id"]


@pytest.mark.asyncio
async def test_missing_tokenizer_resource_fails_before_model_instead_of_character_fallback(monkeypatch):
    from techresearch.support.chunking import ChunkingError
    from techresearch.support.tokenization import QwenSizingCounter

    def missing(cls, path):
        raise ChunkingError("tokenizer_not_configured", "fixture missing tokenizer")

    monkeypatch.setattr(QwenSizingCounter, "from_directory", classmethod(missing))
    model = RecordingModel()
    product = SupportReActEngine(model, NoRetrieval(), LargeTool(""), owner_id="owner")
    with pytest.raises(ChunkingError, match="fixture missing tokenizer"):
        await product.run("请查文档")
    assert model.requests == []


@pytest.mark.parametrize("large_arguments", [False, True])
def test_raw_observation_bound_includes_escape_expansion_and_arguments(large_arguments):
    from techresearch.support.context_budget import bounded_observation

    value = '🙂"\\\n' * 20000
    observation = {
        "observation_id": "bounded-observation", "kind": "tool", "tool_name": "get_recent_logs",
        "arguments": {"unexpected": value} if large_arguments else {},
        "result": {"logs": value},
    }
    original = deepcopy(observation)
    saved = bounded_observation(observation)
    assert len(json.dumps(saved, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= 64 * 1024
    assert saved["observation_id"] == observation["observation_id"]
    assert saved["result"]["truncated"] is True
    assert saved["result"]["raw_bytes"] > 64 * 1024
    assert observation == original


@pytest.mark.asyncio
async def test_adapter_sends_exact_messages_used_by_request_sizing(monkeypatch):
    from types import SimpleNamespace

    from techresearch import providers
    from techresearch.config import Settings
    from techresearch.support.agent import AgentAction

    sent = []

    class SDK:
        def __init__(self, **kwargs):
            pass

        def bind(self, **kwargs):
            return self

        async def ainvoke(self, messages, **kwargs):
            sent.extend({"role": "system" if item.type == "system" else "user", "content": item.content} for item in messages)
            return SimpleNamespace(content='{"kind":"finish","answer":"[adapter fixture]"}', usage_metadata=None)

    monkeypatch.setattr(providers, "ChatOpenAI", SDK)
    adapter = providers.Bailian(Settings(_env_file=None, dashscope_api_key="test-only-not-a-real-key"))
    await adapter.generate("system fixture", "prompt fixture", AgentAction)
    assert json.dumps(sent, ensure_ascii=False, separators=(",", ":")) == request_text("system fixture", "prompt fixture", AgentAction)


@pytest.fixture
def worker_budget_case(session_factory, users, monkeypatch):
    from techresearch import worker
    from techresearch.config import Settings
    from techresearch.support.events import SupportEventStore
    from techresearch.support.tokenization import QwenSizingCounter

    owner, _ = users
    model = RecordingModel()
    # Keep the legacy scripted stream for the original request-sizing checks.
    monkeypatch.setattr(worker, "settings", lambda: Settings(_env_file=None, support_grounded_answers=False))
    monkeypatch.setattr(worker, "make_sessions", lambda _: session_factory)
    monkeypatch.setattr(worker, "Bailian", lambda _: model)
    monkeypatch.setattr(QwenSizingCounter, "from_directory", classmethod(lambda cls, path: CharacterCounter()))
    return {"worker": worker, "owner": owner, "store": SupportEventStore(session_factory), "model": model}


def test_formal_worker_summarizes_older_history_and_commits_metadata_before_provider(worker_budget_case):
    case = worker_budget_case
    store, owner = case["store"], case["owner"]
    conversation = store.create_conversation(owner, "完整历史预算")
    old_ids = set()
    for number in range(8):
        turn = store.append_user_message(owner, "", f"历史问题{number} worker", f"budget-old-{number}", conversation["id"])
        old_ids.add(turn["message"]["id"])
        old_claim = SupportRunRuntime(store.sessions, catalog=store.catalog).claim(owner, turn["run_id"])
        store.finish_run(owner, turn["run_id"], "completed", f"历史回答{number}，当时状态未知", {}, expected_attempt=1, lease_token=old_claim.lease_token)
    current = store.append_user_message(owner, "", "现在检查 worker", "budget-current", conversation["id"])
    generated = case["model"].generate

    async def generate_after_commit(system, prompt, schema):
        assert store.events_after(owner, current["run_id"])[-1]["type"] == "context.built"
        return await generated(system, prompt, schema)

    case["model"].generate = generate_after_commit
    assert case["worker"].support_run.run(current["run_id"])["status"] == "completed"
    data = case["model"].requests[0][1]
    assert data.get("history_summary"), "formal worker loaded only the recent window"
    all_ids = {message["id"] for message in store.snapshot(owner, conversation["id"])["messages"]}
    assert all(item["message_id"] in all_ids for item in data["history_summary"])
    assert any(item["message_id"] in old_ids for item in data["history_summary"])
    assert current["message"]["id"] not in {item["message_id"] for item in data["messages"]}
    saved = [item for item in store.events_after(owner, current["run_id"]) if item["type"] == "context.built"]
    assert saved[0]["payload"]["total_sizing_tokens"] == len(case["model"].requests[0][0])


def test_failed_context_audit_commit_prevents_the_model_request(worker_budget_case):
    from sqlalchemy import event

    from techresearch.storage import SupportRunEvent

    case = worker_budget_case
    current = case["store"].append_user_message(case["owner"], "预算事务", "检查 worker", "budget-audit-failed")

    def fail_context(mapper, connection, target):
        if target.type == "context.built":
            raise RuntimeError("injected context audit failure")

    event.listen(SupportRunEvent, "before_insert", fail_context)
    try:
        with pytest.raises(RuntimeError, match="injected context audit"):
            case["worker"].support_run.run(current["run_id"])
    finally:
        event.remove(SupportRunEvent, "before_insert", fail_context)
    assert case["model"].requests == []
    assert case["store"].snapshot(case["owner"], current["conversation_id"])["runs"][0]["status"] == "failed"


@pytest.mark.parametrize("resource_state", ["missing", "corrupt"])
def test_formal_worker_records_tokenizer_failure_without_model_call(session_factory, users, monkeypatch, tmp_path, resource_state):
    import hashlib

    from techresearch import worker
    from techresearch.config import Settings
    from techresearch.support import graph
    from techresearch.support.chunking import ChunkingError
    from techresearch.support.events import SupportEventStore
    from techresearch.support.tokenization import MODEL_ID, MODEL_REVISION

    if resource_state == "corrupt":
        raw = b"not a tokenizer"
        (tmp_path / "tokenizer.json").write_bytes(raw)
        (tmp_path / "manifest.json").write_text(json.dumps({
            "model_id": MODEL_ID, "revision": MODEL_REVISION, "sha256": hashlib.sha256(raw).hexdigest(),
        }), encoding="utf-8")
    model = RecordingModel()
    monkeypatch.setattr(graph, "DEFAULT_RESOURCE_DIR", tmp_path)
    monkeypatch.setattr(worker, "settings", lambda: Settings(_env_file=None))
    monkeypatch.setattr(worker, "make_sessions", lambda _: session_factory)
    monkeypatch.setattr(worker, "Bailian", lambda _: model)
    owner, _ = users
    store = SupportEventStore(session_factory)
    run = store.append_user_message(owner, "资源失败", "worker 如何配置", f"budget-resource-{resource_state}")
    with pytest.raises(ChunkingError):
        worker.support_run.run(run["run_id"])
    assert model.requests == []
    failure = store.events_after(owner, run["run_id"])[-1]
    assert failure["type"] == "run.failed"
    assert failure["payload"].get("code") == "tokenizer_not_configured"


@pytest.mark.asyncio
async def test_long_history_anaphora_without_keywords_retains_tail_entities(support_sizing_counter):
    early = "背景描述：系统平稳运行。" * 40 + " 关键参数：端口 6388，并发 6。"
    messages = [
        {"message_id": "m-0", "role": "user", "content": early, "environment_id": "demo", "created_at": "2026-12-03T00:00:00Z"},
        *[
            {"message_id": f"m-{i}", "role": "assistant" if i % 2 else "user", "content": f"第{i}轮排查", "environment_id": "demo", "created_at": f"2026-12-03T00:{i:02d}:00Z"}
            for i in range(1, 13)
        ],
    ]
    model = RecordingModel()
    await engine(model).run("最开始那条消息里的两个数字是什么？", messages=messages)
    summary = model.requests[0][1]["history_summary"]
    m0 = next(item for item in summary if item["message_id"] == "m-0")
    assert "6388" in m0["excerpt"] and m0["excerpt"] == early[m0["start"]:m0["end"]]
