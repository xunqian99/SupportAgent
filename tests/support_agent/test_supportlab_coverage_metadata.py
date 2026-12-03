"""Pure Lab metadata and runtime-packet contracts; no real external calls."""

import importlib
import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from techresearch.support.diagnostic_metadata import CoverageMetadata
from techresearch.supportlab_probes import SupportLabProbes


def configuration():
    return SimpleNamespace(
        queue="supportlab.public-queue", environment_id="coverage-lab", owner_id="coverage-owner",
        probe_timeout_seconds=5, mcp_token="PRIVATE-MCP-TOKEN", dependency_url="http://private-target.invalid/probe",
    )


def test_lab_metadata_comes_from_the_same_registration_and_never_invokes_a_probe(monkeypatch):
    probes = SupportLabProbes(configuration())
    calls = []

    async def no_probe(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("metadata must not invoke a probe")

    for name in ("service_health", "worker_status", "queue_status", "database_connection", "dependency_status", "recent_logs"):
        monkeypatch.setattr(probes, name, no_probe)
    registered = probes.registry().environments[configuration().environment_id]
    metadata = probes.coverage_metadata()
    assert calls == []
    assert CoverageMetadata.model_validate(metadata).model_dump(mode="json") == metadata
    capabilities = metadata["capabilities"]
    assert len(capabilities) == 10 and len({cap["id"] for cap in capabilities}) == 10
    role = {"get_service_health": "services", "get_queue_status": "queues", "get_recent_logs": "logs",
            "get_dependency_status": "dependencies"}
    for cap in capabilities:
        if cap["tool_name"] in role:
            assert cap["subject"] in registered[role[cap["tool_name"]]]
        else:
            assert cap["subject"] is None
    wire = json.dumps(metadata)
    assert "PRIVATE-MCP-TOKEN" not in wire and "private-target.invalid" not in wire
    assert not {"url", "token", "owner_id", "control_root", "scenario"} & metadata.keys()


def test_lab_task_profile_requires_the_same_public_baseline_for_every_run():
    config = configuration()
    original = SupportLabProbes(config).coverage_metadata()
    for marker in ("normal", "transport unavailable", "slow response"):
        config.untrusted_test_marker = marker
        assert SupportLabProbes(config).coverage_metadata() == original
    profile = original["profiles"][0]
    capabilities = {cap["id"]: cap for cap in original["capabilities"]}
    assert profile["id"] == "task-lifecycle" and profile["requires_document_retrieval"] is True
    assert len(profile["required_capability_ids"]) == 8
    assert [(capabilities[key]["tool_name"], capabilities[key]["subject"]) for key in profile["required_capability_ids"]] == [
        ("get_service_health", "api"), ("get_worker_status", None), ("get_queue_status", config.queue),
        ("check_database_connection", None), ("get_dependency_status", "downstream"),
        ("get_recent_logs", "api"), ("get_recent_logs", "worker"), ("get_recent_logs", "downstream"),
    ]


def test_lab_vantages_describe_probe_sources_without_claiming_worker_business_path():
    metadata = SupportLabProbes(configuration()).coverage_metadata()
    capabilities = {cap["id"]: cap for cap in metadata["capabilities"]}
    assert capabilities["health-api"]["vantage"] == "mcp-process"
    assert capabilities["worker-control"]["vantage"] == "mcp-broker-control"
    assert capabilities["queue-current"]["vantage"] == "mcp-redis-read"
    assert capabilities["database-readonly"]["vantage"] == "mcp-postgresql-readonly"
    assert capabilities["dependency-downstream"]["vantage"] == "mcp-http-probe"
    assert "不是worker" in capabilities["dependency-downstream"]["description"]
    assert all(cap["vantage"] == "mcp-log-snapshot" for cap in metadata["capabilities"] if cap["tool_name"] == "get_recent_logs")


@pytest.fixture
def helper(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "live"))
    return importlib.import_module("support_coverage_metadata")


def lab_and_packet(helper):
    lab = SimpleNamespace(queue="supportlab.public-queue", environment_id="coverage-lab", agent_owner_id="coverage-owner")
    metadata = SupportLabProbes(configuration()).coverage_metadata()
    packet = {
        "schema_version": "supportlab-coverage-runtime-v1", "environment_id": lab.environment_id,
        "owner_id": lab.agent_owner_id, "coverage_metadata": metadata,
        "metadata_sha256": sha256(json.dumps(metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        "registered_targets": {"services": ["api", "redis", "worker"], "queues": [lab.queue],
                               "logs": ["api", "downstream", "worker"], "dependencies": ["downstream"],
                               "worker": True, "database": True},
        "module_paths": deepcopy(helper.MODULE_PATHS), "module_hashes": helper.expected_module_hashes(),
    }
    return lab, packet


def test_live_registration_uses_only_checked_runtime_metadata_and_legacy_drivers_are_not_imported(helper):
    lab, packet = lab_and_packet(helper)
    before = deepcopy(packet)
    value = helper.coverage_registration(lab, packet)
    assert value["coverage_metadata"] == packet["coverage_metadata"]
    assert value["id"] == lab.environment_id and value["owner_ids"] == [lab.agent_owner_id]
    assert value["service_ids"] == ["api", "downstream", "redis", "worker"]
    assert packet == before
    assert set(value) == {"id", "title", "owner_ids", "service_ids", "coverage_metadata"}


@pytest.mark.parametrize("mutation", ["owner", "environment", "queue", "metadata", "module", "unknown"])
def test_runtime_metadata_rejects_foreign_scope_undeclared_view_or_changed_source(helper, mutation):
    lab, packet = lab_and_packet(helper)
    if mutation == "owner":
        packet["owner_id"] = "foreign-owner"
    elif mutation == "environment":
        packet["environment_id"] = "foreign-environment"
    elif mutation == "queue":
        packet["registered_targets"]["queues"] = ["another.queue"]
    elif mutation == "metadata":
        packet["coverage_metadata"]["capabilities"][0]["vantage"] = "claimed-worker-business-path"
    elif mutation == "module":
        packet["module_hashes"]["techresearch.support.diagnostic_metadata"] = "0" * 64
    else:
        packet["private_control"] = "not-public-metadata"
    with pytest.raises((ValueError, AssertionError)):
        helper.coverage_registration(lab, packet)
