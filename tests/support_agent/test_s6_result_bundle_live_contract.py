"""Contracts for opt-in actual three-scheme bundle acceptance.

Only declared rows, subprocess dry-run and temporary filesystem paths are used.
No model, database, Docker, Redis or MCP resource is contacted by these tests.
The initial driver exposes callable neutral stubs so row/output behavior fails
at the assertion boundary instead of relying on missing modules or imports.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest


@pytest.fixture
def driver(monkeypatch):
    project = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(project / "tests/live"))
    return importlib.import_module("support_result_bundle_check")


@pytest.fixture
def allowed(driver, tmp_path, monkeypatch):
    root = tmp_path / "artifacts/support-agent/S6"
    root.mkdir(parents=True)
    monkeypatch.setattr(driver, "S6", root)
    return root


def completed_rows():
    rows = []
    for scheme in ("vector", "hybrid", "hybrid_rerank"):
        kinds = ["embedding", "rerank", "chat_stream"] if scheme == "hybrid_rerank" else ["embedding", "chat_stream"]
        rows.append({
            "case_id": "live-bundle-smoke-1", "scheme": scheme, "status": "completed",
            "answer": "依据已核对资料检查worker状态[D1]。",
            "retrieved_chunk_ids": ["fixture-chunk"],
            "citations": [{"source_version_id": "fixture-version", "artifact_id": "fixture-artifact",
                           "chunk_id": "fixture-chunk", "quote": "明确的测试原文", "start": 0,
                           "end": 7, "page": None, "provenance": []}],
            "recall_at_10": None, "mrr": None, "human_quality": None,
            "usage": None, "usage_known": False,
            "provider_calls": [{"kind": kind, "status": "completed", "usage": None,
                                "attempts": [], "seconds": .01} for kind in kinds],
            "logical_provider_calls": len(kinds), "seconds": .03, "errors": [], "gaps": [],
        })
    return rows


def test_declared_completed_rows_are_accepted_without_mutation(driver):
    rows = completed_rows()
    before = deepcopy(rows)
    assert driver.check_rows(rows) is None
    assert rows == before


@pytest.mark.parametrize("status", ["failed", "partial", "timed_out", "cancelled"])
def test_any_noncompleted_scheme_fails_actual_smoke(driver, status):
    rows = completed_rows()
    rows[1]["status"] = status
    with pytest.raises(ValueError):
        driver.check_rows(rows)


@pytest.mark.parametrize("mutation", ["no-rows", "missing", "duplicate", "extra", "unknown-scheme", "other-case"])
def test_smoke_requires_exactly_one_selected_case_times_three_schemes(driver, mutation):
    rows = completed_rows()
    if mutation == "no-rows":
        rows = []
    elif mutation == "missing":
        rows.pop()
    elif mutation == "duplicate":
        rows[2] = deepcopy(rows[0])
    elif mutation == "extra":
        rows.append(deepcopy(rows[0]))
    elif mutation == "unknown-scheme":
        rows[1]["scheme"] = "keyword"
    else:
        rows[1]["case_id"] = "unselected-case"
    with pytest.raises(ValueError):
        driver.check_rows(rows)


@pytest.mark.parametrize("mutation", ["empty-answer", "whitespace-answer", "no-citations", "no-hits", "unsupported-citation"])
def test_answer_smoke_requires_text_and_retrieved_citation(driver, mutation):
    rows = completed_rows()
    if mutation == "empty-answer":
        rows[0]["answer"] = ""
    elif mutation == "whitespace-answer":
        rows[0]["answer"] = " \n\t"
    elif mutation == "no-citations":
        rows[0]["citations"] = []
    elif mutation == "no-hits":
        rows[0]["retrieved_chunk_ids"] = []
    else:
        rows[0]["citations"][0]["chunk_id"] = "not-in-retrieval"
    with pytest.raises(ValueError):
        driver.check_rows(rows)


@pytest.mark.parametrize("metric", ["recall_at_10", "mrr", "human_quality"])
def test_smoke_without_gold_or_answer_review_cannot_publish_quality_numbers(driver, metric):
    rows = completed_rows()
    rows[0][metric] = 1.0
    with pytest.raises(ValueError):
        driver.check_rows(rows)


def test_rerank_scheme_requires_real_rerank_phase_receipt(driver):
    rows = completed_rows()
    rows[2]["provider_calls"] = [call for call in rows[2]["provider_calls"] if call["kind"] != "rerank"]
    rows[2]["logical_provider_calls"] = 2
    with pytest.raises(ValueError):
        driver.check_rows(rows)


def test_fresh_direct_output_is_created_and_returned(driver, allowed):
    requested = allowed / "new-live-bundle"
    assert driver.guard_output_directory(requested) == requested.resolve()
    assert requested.is_dir() and list(requested.iterdir()) == []


@pytest.mark.parametrize("kind", ["file", "directory"])
def test_existing_output_is_rejected_and_operator_bytes_are_preserved(driver, allowed, kind):
    requested = allowed / "operator-owned"
    marker = requested
    if kind == "directory":
        requested.mkdir()
        marker = requested / "keep.txt"
    marker.write_bytes(b"do not overwrite")
    with pytest.raises(FileExistsError):
        driver.guard_output_directory(requested)
    assert marker.read_bytes() == b"do not overwrite"


@pytest.mark.parametrize("kind", ["root", "outside", "historical-child", "missing-parent"])
def test_output_must_be_a_fresh_direct_s6_child(driver, allowed, kind):
    historical = allowed / "historical"
    historical.mkdir()
    (historical / "keep.txt").write_bytes(b"saved evidence")
    requested = {
        "root": allowed,
        "outside": allowed.parent / "outside",
        "historical-child": historical / "new",
        "missing-parent": allowed / "missing-parent" / "new",
    }[kind]
    with pytest.raises((ValueError, FileExistsError)):
        driver.guard_output_directory(requested)
    assert (historical / "keep.txt").read_bytes() == b"saved evidence"
    if kind != "root":
        assert not requested.exists()


def test_default_dry_run_uses_no_product_import_configuration_or_resources(driver, tmp_path):
    code = f"""
import builtins
import runpy
import sys
original = builtins.__import__
forbidden = {{'techresearch', 'sqlalchemy', 'psycopg', 'httpx', 'langchain', 'langchain_openai'}}
def guarded(name, *args, **kwargs):
    if name.split('.')[0] in forbidden:
        raise RuntimeError('dry_run_imported_external_resource_module')
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
sys.argv = ['support_result_bundle_check.py', '--config', 'missing-secret-config.json', '--output', 'must-not-be-created']
runpy.run_path({str(Path(driver.__file__).resolve())!r}, run_name='__main__')
"""
    process = subprocess.run([sys.executable, "-"], input=code, cwd=tmp_path, capture_output=True,
                             text=True, encoding="utf-8", timeout=15, check=False)
    assert process.returncode == 0, process.stderr
    metadata = json.loads(process.stdout)
    assert metadata["status"] == "dry_run_no_resources_created"
    assert metadata["actual_model_calls"] is False and metadata["resources_created"] is False
    assert metadata["formal_quality_evaluation"] is False
    assert metadata["human_review_performed"] is False and metadata["gold_selected"] is False
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("arguments", [["--execute"], ["--execute", "--config", "declared.json"],
                                        ["--execute", "--output", "fresh-directory"]])
def test_execute_requires_both_explicit_config_and_output_before_resource_entry(driver, monkeypatch, arguments):
    def forbidden(*args):
        pytest.fail("invalid CLI arguments reached resource entry")

    monkeypatch.setattr(driver, "execute", forbidden)
    with pytest.raises(SystemExit) as result:
        driver.main(arguments)
    assert result.value.code == 2


def test_explicit_execute_dispatches_paths_and_preserves_exit_status(driver, monkeypatch):
    calls = []

    def planned(config, output):
        calls.append((config, output))
        return 7

    monkeypatch.setattr(driver, "execute", planned)
    assert driver.main(["--execute", "--config", "declared.json", "--output", "fresh-directory"]) == 7
    assert calls == [(Path("declared.json"), Path("fresh-directory"))]
