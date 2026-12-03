"""Formal execute routes the complete v2 declaration through the Support stack.

The reviewed-case loader and expensive adapters are explicit component seams.
These tests never contact a provider, database, Redis, or an MCP service.
"""

from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from techresearch import cli
from techresearch.support import (
    experiment_answer,
    experiment_retrieval,
    experiment_runner,
    tokenization,
)
from techresearch.support.experiment_config_v2 import assemble_runtime_experiment_config

from .test_s6_evaluation import reviewed_case
from .test_s6_runtime_binding import bound_parts


@pytest.fixture
def execute_route(tmp_path, monkeypatch):
    base, runtime = bound_parts()
    actual = assemble_runtime_experiment_config(base, runtime)
    actual_path = tmp_path / "complete-runtime.json"
    actual_path.write_text(json.dumps(actual, ensure_ascii=False), encoding="utf-8")
    reviewed_path = tmp_path / "reviewed-packet.json"
    source_path = tmp_path / "source-packet.json"
    # The loader spy proves these explicit paths are used. Packet authenticity
    # belongs to the separate real loader/validator tests, never this fixture.
    reviewed_path.write_text("{}", encoding="utf-8")
    source_path.write_text("{}", encoding="utf-8")
    data_root = tmp_path / "sources"
    data_root.mkdir()
    case = reviewed_case(expected_chunk_ids=["fixture-chunk-1"])
    calls, runners, providers = [], [], []
    engine = SimpleNamespace(disposed=0)

    def dispose():
        engine.disposed += 1

    engine.dispose = dispose
    sessions = SimpleNamespace(kw={"bind": engine})
    config = SimpleNamespace(
        dashscope_api_key="explicit-component-provider-key", embedding_model="fixture-embedding",
        embedding_dimensions=1024, chat_model="fixture-chat", rerank_model="fixture-rerank",
        model_base_url=runtime["models"]["chat_endpoint"],
        rerank_url=runtime["models"]["rerank_endpoint"],
    )

    def load_reviewed(packet, source, *, expected_config):
        assert packet == reviewed_path and source == source_path
        assert expected_config == actual
        calls.append("reviewed-loader")
        return [deepcopy(case)]

    def selected_settings():
        calls.append("settings")
        return config

    def selected_sessions(selected):
        assert selected is config
        calls.append("sessions")
        return sessions

    def selected_owner(selected, username):
        assert selected is sessions and username == "fixture-user"
        calls.append("owner")
        return base["owner_id"]

    class Snapshot:
        def __init__(self, selected, root, *, profile):
            assert selected is sessions and root == data_root
            assert profile == base["corpus"]["index_snapshot"]["embedding_profile"]

        def capture_bundle(self, owner_id, version_ids):
            assert owner_id == base["owner_id"]
            assert version_ids == base["corpus"]["index_snapshot"]["version_ids"]
            calls.append("snapshot")
            return {"snapshot": {"owner_id": owner_id, "version_ids": list(version_ids),
                                 "fingerprint": base["corpus"]["snapshot_fingerprint"]},
                    "index_snapshot": deepcopy(base["corpus"]["index_snapshot"])}

    def collect_base(selected, bundle, root, *, compose_system, citation_validation):
        assert selected is config and bundle["index_snapshot"] == base["corpus"]["index_snapshot"]
        assert compose_system == experiment_answer.COMPOSE_SYSTEM and citation_validation
        calls.append("base-collector")
        return deepcopy(base)

    def collect_runtime(selected, source_root, citation_validation, tokenizer_metadata, *, owner_id=None):
        assert selected is config and owner_id == base["owner_id"]
        assert citation_validation and tokenizer_metadata == runtime["tokenizer"]
        calls.append("runtime-collector")
        return deepcopy(runtime)

    def counter(cls, path):
        assert path == tokenization.DEFAULT_RESOURCE_DIR
        return SimpleNamespace(**runtime["tokenizer"])

    def provider(selected):
        assert selected is config
        calls.append("provider")
        value = SimpleNamespace(calls=[])
        providers.append(value)
        return value

    class VerifiedRetrieval:
        def __init__(self, selected, root, *, expected_index):
            assert selected is sessions and root == data_root
            assert expected_index == base["corpus"]["index_snapshot"]
            calls.append("verified-retrieval")

    class VerifiedAnswer:
        def __init__(self, *, counter):
            assert counter.tokenizer_id == runtime["tokenizer"]["tokenizer_id"]
            calls.append("verified-answer")

    class Runner:
        def __init__(self, **kwargs):
            assert isinstance(kwargs["retrieval"], VerifiedRetrieval)
            assert isinstance(kwargs["answer_service"], VerifiedAnswer)
            assert kwargs["provider"] is providers[-1]
            assert kwargs["owner_id"] == base["owner_id"]
            assert kwargs["version_ids"] == base["corpus"]["index_snapshot"]["version_ids"]
            assert kwargs["corpus_snapshot_fingerprint"] == base["corpus"]["snapshot_fingerprint"]
            assert kwargs["index_snapshot_fingerprint"] == base["corpus"]["index_snapshot"]["fingerprint"]
            self.arguments = kwargs
            self.executions = []
            runners.append(self)

        async def run(self, cases, *, schemes):
            assert cases == [case] and schemes == base["schemes"]
            self.executions.append((deepcopy(cases), list(schemes)))
            return [{"case_id": case["id"], "scheme": scheme, "status": "partial",
                     "human_quality": None, "retrieved_chunk_ids": [],
                     "recall_at_10": 0.0, "mrr": 0.0, "usage": None,
                     "usage_known": False, "provider_calls": [], "errors": []}
                    for scheme in schemes]

    def forbidden(*args, **kwargs):
        pytest.fail("complete v2 execution reached a legacy research path")

    monkeypatch.setattr(cli, "load_support_reviewed_packet", load_reviewed, raising=False)
    monkeypatch.setattr(cli, "settings", selected_settings)
    monkeypatch.setattr(cli, "make_sessions", selected_sessions)
    monkeypatch.setattr(cli, "owner", selected_owner)
    monkeypatch.setattr(cli, "SupportIndexSnapshotService", Snapshot)
    monkeypatch.setattr(cli, "collect_retrieval_experiment_config", collect_base)
    monkeypatch.setattr(cli, "collect_runtime_experiment_config", collect_runtime)
    monkeypatch.setattr(tokenization.QwenSizingCounter, "from_directory", classmethod(counter))
    monkeypatch.setattr(cli, "Bailian", provider)
    monkeypatch.setattr(experiment_retrieval, "SupportVerifiedRetrievalService", VerifiedRetrieval)
    monkeypatch.setattr(experiment_answer, "SupportVerifiedAnswerService", VerifiedAnswer)
    monkeypatch.setattr(experiment_runner, "SupportRetrievalExperimentRunner", Runner)
    for name in ("Library", "ResearchGraph", "run_experiment"):
        monkeypatch.setattr(cli, name, forbidden, raising=False)
    arguments = SimpleNamespace(
        execute=True, allow_unreviewed=False, username="fixture-user", actual=actual_path,
        output=tmp_path / "new-result.json", reviewed_packet=reviewed_path, source_packet=source_path,
        dataset=tmp_path / "missing-candidate-must-not-be-read.jsonl", split="dev", freeze=None,
        data_root=data_root, case_id=None, scheme="all", ablation="none",
    )
    return SimpleNamespace(args=arguments, actual=actual, base=base, runtime=runtime, calls=calls,
                           engine=engine, runners=runners, providers=providers, config=config)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["unreviewed", "missing-packets", "metadata-only", "v1"])
async def test_invalid_formal_inputs_fail_before_settings_database_or_provider(execute_route, kind):
    route = execute_route
    if kind == "unreviewed":
        route.args.allow_unreviewed = True
    elif kind == "missing-packets":
        route.args.reviewed_packet = None
        route.args.source_packet = None
    else:
        actual = route.runtime if kind == "metadata-only" else route.base
        route.args.actual.write_text(json.dumps(actual, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError):
        await cli.support_evaluate(route.args)
    assert "settings" not in route.calls and "sessions" not in route.calls
    assert route.providers == [] and not route.args.output.exists()


@pytest.mark.asyncio
async def test_complete_v2_executes_only_verified_support_adapters(execute_route):
    route = execute_route
    await cli.support_evaluate(route.args)
    assert len(route.runners) == 1 and len(route.runners[0].executions) == 1
    assert len(route.providers) == 1
    assert route.calls.index("runtime-collector") < route.calls.index("provider")
    assert route.calls.index("base-collector") < route.calls.index("provider")
    assert route.calls.index("reviewed-loader") < route.calls.index("settings")
    assert route.engine.disposed == 1
    assert route.args.output.exists()


@pytest.mark.asyncio
async def test_current_owner_drift_is_rejected_before_billable_provider(execute_route, monkeypatch):
    route = execute_route
    monkeypatch.setattr(cli, "owner", lambda sessions, username: "different-owner")
    with pytest.raises(ValueError):
        await cli.support_evaluate(route.args)
    assert "settings" in route.calls and route.providers == [] and route.runners == []
    assert route.engine.disposed == 1 and not route.args.output.exists()


@pytest.mark.asyncio
async def test_recollected_runtime_drift_is_rejected_before_billable_provider(execute_route, monkeypatch):
    route = execute_route

    def changed_runtime(*args, **kwargs):
        value = deepcopy(route.runtime)
        value["tokenizer"]["tokenizer_id"] += "-changed"
        return value

    monkeypatch.setattr(cli, "collect_runtime_experiment_config", changed_runtime)
    with pytest.raises(ValueError):
        await cli.support_evaluate(route.args)
    assert "settings" in route.calls and route.providers == [] and route.runners == []
    assert route.engine.disposed == 1 and not route.args.output.exists()
