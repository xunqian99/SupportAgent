"""Formal CLI result publication uses declared component fixtures only.

The reviewed loader is an explicit routing seam: these cases are temporary
test declarations, never real human review or measured answer quality. No
database, provider, MCP or network service is accessed by this module.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import datetime

import pytest

from techresearch import cli
from techresearch.support import experiment_results, experiment_runner

from .test_s6_bound_execute_routing import execute_route as execute_route
from .test_s6_evaluation import reviewed_case


def _sha(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                     allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _row(case, scheme, *, failed=False):
    return {
        "case_id": case["id"], "scheme": scheme,
        "status": "failed" if failed else "completed",
        "retrieved_chunk_ids": [] if failed else [case["expected_chunk_ids"][0]],
        "recall_at_10": 0.0 if failed else 1.0,
        "mrr": 0.0 if failed else 1.0,
        "human_quality": None,
        "usage": None,
        "usage_known": False,
        "provider_calls": [],
        "errors": ["fixture_provider_error"] if failed else [],
    }


def _selected_route(route, monkeypatch, *, mutate_rows=None):
    """One chosen dev case; another dev and holdout case must stay excluded."""
    cases = [
        reviewed_case("dev-first", family="dev-first-family", question="第一个资料问题如何核对？"),
        reviewed_case("dev-selected", family="dev-selected-family", question="选中的资料问题如何核对？"),
        reviewed_case("holdout-not-selected", family="holdout-family", split="holdout",
                      question="保留集资料问题如何核对？"),
    ]
    route.args.case_id = ["dev-selected"]
    chosen = [cases[1]]
    calls = []

    def load_reviewed(packet, source, *, expected_config):
        assert packet == route.args.reviewed_packet and source == route.args.source_packet
        assert expected_config == route.actual
        route.calls.append("reviewed-loader")
        return deepcopy(cases)

    class Runner:
        def __init__(self, **kwargs):
            assert kwargs["owner_id"] == route.base["owner_id"]

        async def run(self, selected, *, schemes):
            assert selected == chosen and schemes == route.base["schemes"]
            rows = [_row(case, scheme, failed=scheme == "vector")
                    for case in selected for scheme in schemes]
            if mutate_rows is not None:
                mutate_rows(rows)
            calls.append(deepcopy(rows))
            return rows

    monkeypatch.setattr(cli, "load_support_reviewed_packet", load_reviewed)
    monkeypatch.setattr(experiment_runner, "SupportRetrievalExperimentRunner", Runner)
    return chosen, calls


@pytest.mark.asyncio
async def test_formal_cli_publishes_bound_directory_bundle_and_keeps_failed_rows(execute_route, monkeypatch):
    route = execute_route
    selected, runs = _selected_route(route, monkeypatch)
    await cli.support_evaluate(route.args)

    output = route.args.output
    assert output.is_dir(), "Formal result output is an immutable bundle directory"
    assert {path.name for path in output.iterdir()} == {"result.json", "manifest.json"}
    result = json.loads((output / "result.json").read_text(encoding="utf-8"))
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert result["config_fingerprint"] == _sha(route.actual)
    assert result["dataset_fingerprint"] == _sha(selected)
    assert result["owner_id"] == route.base["owner_id"]
    assert result["corpus_snapshot_fingerprint"] == route.base["corpus"]["snapshot_fingerprint"]
    assert result["index_snapshot_fingerprint"] == route.base["corpus"]["index_snapshot"]["fingerprint"]
    assert result["split"] == "dev" and result["schemes"] == route.base["schemes"]
    assert result["rows"] == runs[0]
    assert len(result["rows"]) == 3
    failed = next(row for row in result["rows"] if row["scheme"] == "vector")
    assert failed["status"] == "failed" and failed["recall_at_10"] == failed["mrr"] == 0.0
    assert failed["usage_known"] is False and failed["usage"] is None
    # Reviewed question metadata does not certify the generated answer's quality.
    assert result["human_reviewed"] is True and result["formal_quality_evaluation"] is False
    assert all(row["human_quality"] is None for row in result["rows"])
    started = datetime.fromisoformat(result["started_at"])
    finished = datetime.fromisoformat(result["finished_at"])
    assert started.tzinfo is not None and finished.tzinfo is not None and started <= finished
    assert experiment_results.validate_experiment_result(
        result, expected_config=route.actual, expected_cases=selected,
    ) == result
    raw = (output / "result.json").read_bytes()
    assert manifest["files"]["result.json"] == {
        "sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw),
    }
    assert route.engine.disposed == 1


@pytest.mark.asyncio
async def test_cli_writer_receives_complete_actual_and_exact_selected_cases(execute_route, monkeypatch):
    route = execute_route
    selected, _ = _selected_route(route, monkeypatch)
    real_writer = experiment_results.write_experiment_result
    publications = []

    def write(value, output, *, expected_config, expected_cases):
        assert expected_config == route.actual and expected_cases == selected
        publications.append((deepcopy(value), output))
        return real_writer(value, output, expected_config=expected_config, expected_cases=expected_cases)

    monkeypatch.setattr(experiment_results, "write_experiment_result", write)
    monkeypatch.setattr(cli, "write_experiment_result", write, raising=False)
    await cli.support_evaluate(route.args)
    assert len(publications) == 1 and publications[0][1] == route.args.output
    assert route.engine.disposed == 1


@pytest.mark.asyncio
async def test_existing_bundle_is_rejected_before_inputs_loader_or_external_configuration(execute_route):
    route = execute_route
    route.args.output.mkdir()
    marker = route.args.output / "operator-owned.txt"
    marker.write_bytes(b"preserve existing evidence")
    route.args.actual.unlink()
    with pytest.raises(ValueError):
        await cli.support_evaluate(route.args)
    assert route.calls == [] and not route.providers and not route.runners
    assert marker.read_bytes() == b"preserve existing evidence"
    assert list(route.args.output.iterdir()) == [marker]


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["missing", "duplicate", "unknown_scheme"])
async def test_invalid_runner_matrix_is_not_published(execute_route, monkeypatch, mutation):
    route = execute_route

    def mutate(rows):
        if mutation == "missing":
            rows.pop()
        elif mutation == "duplicate":
            rows[-1] = deepcopy(rows[0])
        else:
            rows[0]["scheme"] = "keyword"

    _selected_route(route, monkeypatch, mutate_rows=mutate)
    with pytest.raises(ValueError):
        await cli.support_evaluate(route.args)
    assert not route.args.output.exists() and route.engine.disposed == 1


@pytest.mark.asyncio
async def test_publication_failure_returns_database_resources_without_legacy_output(execute_route, monkeypatch):
    route = execute_route
    _selected_route(route, monkeypatch)

    def fail(*args, **kwargs):
        raise OSError("controlled result publication failure")

    monkeypatch.setattr(experiment_results, "write_experiment_result", fail)
    monkeypatch.setattr(cli, "write_experiment_result", fail, raising=False)
    with pytest.raises((OSError, ValueError)):
        await cli.support_evaluate(route.args)
    assert route.engine.disposed == 1 and not route.args.output.exists()

