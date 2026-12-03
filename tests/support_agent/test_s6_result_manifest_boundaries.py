"""Adversarial boundaries for the result package's declared contracts.

These tests use only declared fixtures and temporary files. They do not invoke
a database, model or network service; root runs the red/green checks.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

import pytest

from .test_s6_result_manifest import CASES, _sha_json, bound_config, publish, result_value, validate


def test_manifest_hashes_and_sizes_cover_result_without_recursive_self_entry(tmp_path):
    output = publish(result_value(), tmp_path / "result-bundle")
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest["files"]) == {"result.json"}
    for name, identity in manifest["files"].items():
        raw = (output / name).read_bytes()
        assert identity == {"sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw)}


def test_known_usage_requires_actual_usage_values():
    value = result_value()
    value["rows"][0]["usage_known"] = True
    value["rows"][0]["usage"] = None
    with pytest.raises(ValueError):
        validate(value, expected_config=bound_config(), expected_cases=CASES)


def test_unknown_result_status_is_rejected():
    value = result_value()
    value["rows"][0]["status"] = "invented-success"
    with pytest.raises(ValueError):
        validate(value, expected_config=bound_config(), expected_cases=CASES)


@pytest.mark.parametrize("recall,mrr", [(-0.1, 0.5), (0.5, 1.1), (None, 0.5), (0.5, None)])
def test_metrics_must_be_paired_and_inside_unit_interval(recall, mrr):
    value = result_value()
    value["rows"][0].update(recall_at_10=recall, mrr=mrr)
    with pytest.raises(ValueError):
        validate(value, expected_config=bound_config(), expected_cases=CASES)


def test_expected_cases_enforce_matrix_even_without_expected_config():
    value = result_value()
    value["rows"].pop()
    with pytest.raises(ValueError):
        validate(value, expected_cases=CASES)


def test_rehashed_invalid_runtime_config_is_still_rejected():
    config = deepcopy(bound_config())
    config["runtime"]["answer_method"] = "generate"
    value = result_value()
    value["config_fingerprint"] = _sha_json(config)
    with pytest.raises(ValueError):
        validate(value, expected_config=config, expected_cases=CASES)


def test_technical_answer_and_quote_can_name_authentication_fields():
    value = result_value()
    quote = "配置字段 password 与 Authorization 名称用于文档说明。"
    value["rows"][0]["answer"] = "文档描述 password 配置项以及 Authorization 请求头。"
    value["rows"][0]["citations"] = [{
        "source_version_id": "fixture-version", "artifact_id": "fixture-artifact",
        "chunk_id": "fixture-chunk-1", "quote": quote, "start": 0, "end": len(quote),
        "page": None, "provenance": [],
    }]
    assert validate(value, expected_config=bound_config(), expected_cases=CASES) == value
