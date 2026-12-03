"""S6 result manifest contracts.

The fixtures in this module are declarations only.  They do not call a model,
database or external tool.  A result is publishable only when every selected
case has exactly one row for every declared scheme; failures stay in the
denominator and usage remains explicitly unknown when the provider did not
return trustworthy billing data.
"""

from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path

import pytest

from .experiment_config_fixture import full_config

SCHEMA = "support-retrieval-experiment-result-v1"
SCHEMES = ["vector", "hybrid", "hybrid_rerank"]
CASES = [
    {"id": "dev-doc-1", "split": "dev"},
    {"id": "dev-gap-1", "split": "dev"},
]


def _module():
    # Keep the import at the test boundary so the first run reports the
    # missing product contract as a normal business red, rather than making
    # pytest collection itself depend on an implementation detail.
    from techresearch.support import experiment_results

    return experiment_results


def _sha_json(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                     allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def bound_config():
    """Build a complete v2 envelope without reading runtime settings."""
    from techresearch.support.experiment_answer import COMPOSE_SYSTEM
    from techresearch.support.experiment_config_v2 import assemble_runtime_experiment_config

    base = full_config()
    base["prompts"]["compose_system_sha256"] = hashlib.sha256(
        COMPOSE_SYSTEM.encode("utf-8")).hexdigest()
    endpoint_urls = {
        "chat": "https://fixture.invalid/v1",
        "embedding": "https://fixture.invalid/v1/embeddings",
        "rerank": "https://fixture.invalid/rerank",
    }
    for role, url in endpoint_urls.items():
        base["models"][role]["endpoint_sha256"] = hashlib.sha256(url.encode("utf-8")).hexdigest()
    runtime = {
        "schema_version": "support-retrieval-experiment-runtime-v2",
        "experiment": "retrieval",
        "owner_id": base["owner_id"],
        "answer_method": "stream_text",
        "models": {
            "chat_model": base["models"]["chat"]["model"],
            "chat_endpoint": endpoint_urls["chat"],
            "embedding_model": base["models"]["embedding"]["profile"]["model"],
            "embedding_endpoint": endpoint_urls["embedding"],
            "rerank_model": base["models"]["rerank"]["model"],
            "rerank_endpoint": endpoint_urls["rerank"],
        },
        "prompts": deepcopy(base["prompts"]),
        "tokenizer": {
            "tokenizer_id": "qwen3-sizing-fixture",
            "counting_method": "fixture-tokenizer-count",
        },
        "execution_policy": {
            "statement_timeout_ms": 45000,
            "case_timeout_seconds": 300,
            "max_input_tokens": 12000,
            "logical_call_limits": {"vector": 2, "hybrid": 2, "hybrid_rerank": 3},
        },
    }
    return assemble_runtime_experiment_config(base, runtime)


def _usage(input_tokens=10, output_tokens=5):
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }


def _provider_call(*, usage=None, status="completed"):
    return {
        "kind": "chat_stream",
        "status": status,
        "usage": deepcopy(usage),
        "attempts": [],
        "seconds": 0.01,
    }


def _row(case_id, scheme, *, status="completed", has_gold=True, usage_known=True):
    failed = status in {"failed", "timed_out"}
    return {
        "case_id": case_id,
        "scheme": scheme,
        "status": status,
        "retrieved_chunk_ids": ["fixture-chunk-1"] if has_gold and not failed else [],
        "recall_at_10": 0.0 if failed and has_gold else (1.0 if has_gold else None),
        "mrr": 0.0 if failed and has_gold else (1.0 if has_gold else None),
        "human_quality": None,
        "usage": _usage() if usage_known else None,
        "usage_known": usage_known,
        "provider_calls": [_provider_call(usage=_usage() if usage_known else None,
                                            status="failed" if failed else "completed")],
        "errors": ["case_timeout"] if status == "timed_out" else (["provider_error"] if failed else []),
    }


def result_value(*, rows=None, schemes=None, config=None, cases=None):
    config = bound_config() if config is None else deepcopy(config)
    cases = CASES if cases is None else deepcopy(cases)
    schemes = SCHEMES if schemes is None else list(schemes)
    if rows is None:
        rows = [
            _row(case["id"], scheme,
                 has_gold=case["id"] != "dev-gap-1")
            for case in cases for scheme in schemes
        ]
    base = config["base_config"]
    return {
        "schema_version": SCHEMA,
        "config_fingerprint": _sha_json(config),
        "dataset_fingerprint": _sha_json(cases),
        "index_snapshot_fingerprint": base["corpus"]["index_snapshot"]["fingerprint"],
        "corpus_snapshot_fingerprint": base["corpus"]["snapshot_fingerprint"],
        "owner_id": config["base_config"]["owner_id"],
        "split": "dev",
        "schemes": list(schemes),
        "rows": deepcopy(rows),
        "started_at": "2026-11-30T04:00:00+00:00",
        "finished_at": "2026-11-30T04:01:00+00:00",
        "formal_quality_evaluation": False,
        "human_reviewed": False,
    }


def validate(value, *, expected_config=None, expected_cases=None):
    return _module().validate_experiment_result(
        value, expected_config=expected_config, expected_cases=expected_cases,
    )


def test_valid_result_is_strict_json_and_returns_detached_copy():
    value = result_value()
    checked = validate(value, expected_config=bound_config(), expected_cases=CASES)
    assert checked == value and checked is not value
    checked["rows"][0]["status"] = "failed"
    assert value["rows"][0]["status"] == "completed"


def test_failure_rows_stay_in_denominator_and_empty_gold_is_not_zero():
    rows = [
        _row("dev-doc-1", "vector", status="failed", has_gold=True),
        _row("dev-doc-1", "hybrid"),
        _row("dev-doc-1", "hybrid_rerank"),
        _row("dev-gap-1", "vector", status="failed", has_gold=False, usage_known=False),
        _row("dev-gap-1", "hybrid", has_gold=False, usage_known=False),
        _row("dev-gap-1", "hybrid_rerank", has_gold=False, usage_known=False),
    ]
    checked = validate(result_value(rows=rows), expected_config=bound_config(), expected_cases=CASES)
    failed_gold = next(row for row in checked["rows"]
                       if row["case_id"] == "dev-doc-1" and row["scheme"] == "vector")
    failed_empty = next(row for row in checked["rows"]
                        if row["case_id"] == "dev-gap-1" and row["scheme"] == "vector")
    assert failed_gold["recall_at_10"] == 0.0 and failed_gold["mrr"] == 0.0
    assert failed_empty["recall_at_10"] is None and failed_empty["mrr"] is None
    assert all("recall_at_10" in row and "mrr" in row for row in checked["rows"])


def test_unknown_usage_remains_unknown_and_is_not_summed_or_invented():
    rows = result_value()["rows"]
    rows[0]["usage"] = None
    rows[0]["usage_known"] = False
    rows[0]["provider_calls"][0]["usage"] = None
    checked = validate(result_value(rows=rows), expected_config=bound_config(), expected_cases=CASES)
    assert checked["rows"][0]["usage"] is None
    assert checked["rows"][0]["usage_known"] is False
    assert "usage" not in checked or "total_usage" not in checked


@pytest.mark.parametrize("mutation", ["duplicate", "missing", "extra", "scheme_drift"])
def test_rows_must_be_exact_case_by_scheme_matrix(mutation):
    rows = result_value()["rows"]
    if mutation == "duplicate":
        rows[-1] = deepcopy(rows[0])
    elif mutation == "missing":
        rows.pop()
    elif mutation == "extra":
        rows.append(_row("unknown-case", "vector"))
    else:
        rows[0]["scheme"] = "keyword"
    with pytest.raises(ValueError):
        validate(result_value(rows=rows), expected_config=bound_config(), expected_cases=CASES)


@pytest.mark.parametrize("field", ["config_fingerprint", "dataset_fingerprint",
                                    "index_snapshot_fingerprint", "corpus_snapshot_fingerprint",
                                    "owner_id"])
def test_bound_identity_drift_is_rejected(field):
    value = result_value()
    if field.endswith("fingerprint"):
        value[field] = "0" * 64
    else:
        value[field] = "different-owner"
    with pytest.raises(ValueError):
        validate(value, expected_config=bound_config(), expected_cases=CASES)


def test_expected_config_and_cases_are_bound_without_external_row_completion():
    value = result_value()
    changed_config = bound_config()
    changed_config["base_config"]["owner_id"] = "other-owner"
    with pytest.raises(ValueError):
        validate(value, expected_config=changed_config, expected_cases=CASES)
    changed_cases = deepcopy(CASES)
    changed_cases[0]["id"] = "changed-case"
    with pytest.raises(ValueError):
        validate(value, expected_config=bound_config(), expected_cases=changed_cases)


def test_formal_quality_requires_human_review():
    value = result_value()
    value["formal_quality_evaluation"] = True
    value["human_reviewed"] = False
    with pytest.raises(ValueError):
        validate(value, expected_config=bound_config(), expected_cases=CASES)


@pytest.mark.parametrize("mutation", ["nan", "tuple", "unknown_field", "private_error"])
def test_result_rejects_non_json_or_private_unknown_fields(mutation):
    value = result_value()
    if mutation == "nan":
        value["rows"][0]["mrr"] = float("nan")
    elif mutation == "tuple":
        value["schemes"] = tuple(value["schemes"])
    elif mutation == "unknown_field":
        value["unlisted"] = "fixture"
    else:
        value["rows"][0]["errors"] = ["Authorization=fixture-secret"]
    with pytest.raises(ValueError):
        validate(value, expected_config=bound_config(), expected_cases=CASES)


def publish(value, output):
    return _module().write_experiment_result(value, output)


def test_writer_publishes_result_and_manifest_with_manifest_last(tmp_path, monkeypatch):
    output = tmp_path / "result-package"
    committed = []
    link = _module().os.link

    def observe(source, destination):
        destination = Path(destination)
        if destination.parent == output:
            assert not (output / "manifest.json").exists()
            committed.append(destination.name)
        return link(source, destination)

    monkeypatch.setattr(_module().os, "link", observe)
    value = result_value()
    before = deepcopy(value)
    returned = publish(value, output)
    assert returned == output
    assert {path.name for path in output.iterdir()} == {"result.json", "manifest.json"}
    assert committed[-1] == "manifest.json"
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["files"]["result.json"]["sha256"] == hashlib.sha256(
        (output / "result.json").read_bytes()).hexdigest()
    assert value == before


def test_writer_refuses_existing_output_before_validation_and_preserves_operator_files(tmp_path):
    output = tmp_path / "operator-owned"
    output.mkdir()
    marker = output / "keep.txt"
    marker.write_bytes(b"operator evidence")
    with pytest.raises(FileExistsError):
        publish(None, output)
    assert marker.read_bytes() == b"operator evidence"
    assert list(output.iterdir()) == [marker]


def test_writer_is_atomic_under_concurrent_publishers(tmp_path):
    output = tmp_path / "concurrent"
    value = result_value()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _publish_outcome(value, output), range(2)))
    assert sorted(results) == ["exists", "ok"]
    assert {path.name for path in output.iterdir()} == {"result.json", "manifest.json"}


def _publish_outcome(value, output):
    try:
        publish(value, output)
    except FileExistsError:
        return "exists"
    return "ok"


def test_writer_fsync_failure_leaves_no_partial_package_or_staging_files(tmp_path, monkeypatch):
    output = tmp_path / "fsync-failure"
    error = OSError("fixture fsync failure")

    def fail_fsync(fd):
        raise error

    monkeypatch.setattr(_module().os, "fsync", fail_fsync)
    with pytest.raises(OSError) as raised:
        publish(result_value(), output)
    assert raised.value is error
    assert not output.exists()
    assert not list(tmp_path.glob(f".{output.name}.*"))


def test_writer_link_failure_cleans_only_owned_staging_and_keeps_primary_error(tmp_path, monkeypatch):
    output = tmp_path / "link-failure"
    error = OSError("fixture link failure")

    def fail_link(source, destination):
        raise error

    monkeypatch.setattr(_module().os, "link", fail_link)
    with pytest.raises(OSError) as raised:
        publish(result_value(), output)
    assert raised.value is error
    assert not output.exists()
    assert not list(tmp_path.glob(f".{output.name}.*"))

