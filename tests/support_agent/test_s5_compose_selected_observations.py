"""One compose plan fairly catalogs both retained retrieval observations."""

import json

from techresearch.support.agent import SupportReActEngine
from techresearch.support.context_budget import expand_compose_observations


async def test_single_compose_plan_retains_both_retrievals_and_catalogs_latest_first(support_sizing_counter):
    names = ["get_service_health", "get_queue_status", "get_worker_status", "get_recent_logs",
             "check_database_connection", "get_dependency_status"]
    actions = [{"kind": "retrieve", "query": "old worker"}]
    actions += [{"kind": "call_tool", "tool_name": name, "arguments": {}} for name in names]
    actions += [{"kind": "retrieve", "query": "new worker"}, {"kind": "finish", "answer": "当前事实摘要"}]
    prompts, events = [], []

    class Provider:
        async def generate(self, system, prompt, schema):
            return schema.model_validate(actions.pop(0))

        async def stream_text(self, system, prompt):
            data = json.loads(prompt)
            prompts.append(data)
            yield "已取得证据" + "".join(f"[{item['id']}]" for item in data["evidence_catalog"])

    class Retrieval:
        async def search(self, owner, query, provider, **kwargs):
            version = "new-version" if query.startswith("new") else "old-version"
            return [{"text": "worker " + str(i) + "x" * 900, "citation": {
                "source_version_id": version, "chunk_id": version + str(i), "quote": "worker " + str(i),
                "start": 0, "end": 8, "page": None,
            }} for i in range(8)]

    class Tools:
        async def call(self, name, arguments):
            # Leave room for the expanded sixteen-document catalog under the
            # test-only character counter; real tokenizer budget stress is separate.
            return {"observed_at": "2026-11-30T00:00:00Z", "details": "x" * 80}

    engine = SupportReActEngine(Provider(), Retrieval(), Tools(), owner_id="owner", allowed_tools=set(names),
                               counter=support_sizing_counter, event_hook=lambda kind, value: events.append((kind, value)))
    result = await engine.run("worker现在怎样")
    documents = [row for row in prompts[0]["evidence_catalog"] if row["kind"] == "document"]
    assert [row["citation"]["source_version_id"] for row in documents] == ["new-version", "old-version"] * 8
    kept = expand_compose_observations(prompts[0])
    retrievals = [row for row in kept if row["kind"] == "retrieval"]
    assert [row["query"] for row in retrievals] == ["old worker", "new worker"]
    for row in retrievals:
        assert row["document_ids"] == [item["id"] for item in documents if item["observation_id"] == row["observation_id"]]
        assert "hits" not in row
    assert {row["observation_id"] for row in kept} == {row["observation_id"] for row in result.observations}
    assert prompts[0]["evidence_policy"]["document_citations_allowed"] is True
    assert len([e for e in events if e[0] == "context.built"]) == 10
    assert not any("不存在" in gap for gap in result.gaps)
