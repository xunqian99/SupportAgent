"""B07-L4a: saved diagnostic observations remain scoped and independently checkable.

TC-S3-02/03/06, TC-S4-06 and TC-S6-01. These are data/file contracts,
not actual MCP, model, human-review or diagnosis-quality acceptance.
"""

import hashlib
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from techresearch.support.observation_packages import (
    ObservationPackageError,
    build_observation_package,
    export_observation_package,
    load_observation_package,
    validate_observation_package,
)

OWNER = "owner-a"
ENVIRONMENT = "supportlab"
START = "2026-11-24T10:00:00+00:00"
OBSERVED = "2026-11-24T10:00:02+00:00"
CAPTURED = "2026-11-24T10:00:03+00:00"
FINISH = "2026-11-24T10:01:00+00:00"
TASK = "00f575c6-e399-4b90-91da-45c17fbd864b"
PACKAGE = "34fc6575-67fa-4ed5-9fa7-b81a56116412"
INVALID = "observation_package_invalid"
CORRUPT = "observation_package_corrupt"
SCOPE = "observation_scope_mismatch"


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")


def fingerprint(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def observation(*, result=None, tool="get_worker_status", arguments=None):
    return {
        "kind": "tool", "observation_id": str(uuid4()),
        "environment_id": ENVIRONMENT, "observed_at": OBSERVED, "captured_at": CAPTURED,
        "tool_name": tool,
        "arguments": {"environment_id": ENVIRONMENT} if arguments is None else arguments,
        "result": {"status": "ok", "observed_at": OBSERVED, "responding": True}
        if result is None else result,
    }


def inputs(*, observations=None, **changes):
    data = {
        "owner_id": OWNER, "environment_id": ENVIRONMENT, "started_at": START,
        "finished_at": FINISH, "task_ids": [TASK], "package_id": PACKAGE,
        "observations": [observation()] if observations is None else observations,
    }
    return {**data, **changes}


def package(**changes):
    return build_observation_package(**inputs(**changes))


def validate(value, **scope):
    return validate_observation_package(
        value, owner_id=scope.get("owner_id", OWNER),
        environment_id=scope.get("environment_id", ENVIRONMENT),
    )


def resign(value):
    value["fingerprint"] = fingerprint({k: v for k, v in value.items() if k != "fingerprint"})
    return value


def rejected(code, callback):
    with pytest.raises(ObservationPackageError) as failure:
        callback()
    assert failure.value.code == code
    return failure.value


def export(value, output):
    return export_observation_package(value, output, owner_id=OWNER, environment_id=ENVIRONMENT)


def load(output, **scope):
    return load_observation_package(
        output, owner_id=scope.get("owner_id", OWNER),
        environment_id=scope.get("environment_id", ENVIRONMENT),
    )


def rewrite_manifest(output, raw, *, package_id=PACKAGE):
    """Rehash changed bytes so loader tests exercise validation beyond transport hash."""
    (output / "package.json").write_bytes(raw)
    (output / "manifest.json").write_bytes(canonical({
        "schema_version": "support-observation-export-v1", "package_id": package_id,
        "package_sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw),
    }))


def result_sized(byte_size):
    result = {"status": "ok", "observed_at": OBSERVED, "padding": ""}
    result["padding"] = "x" * (byte_size - len(canonical(result)))
    assert len(canonical(result)) == byte_size
    return result


def test_build_preserves_source_json_values_and_independent_hashes():
    # Given a graph-shaped observed result, When captured, Then no result value changes.
    original = observation(result={
        "status": "ok", "observed_at": OBSERVED, "responding": True,
        "logs": [{"task_id": TASK, "message": "中文🙂\n原文", "latency_ms": 0}],
        "measurements": [None, False, 1.25, {"name": "Straße"}],
    })
    given = inputs(observations=[original])
    before = deepcopy(given)
    actual = build_observation_package(**given)
    assert given == before
    assert actual["schema_version"] == "support-observation-package-v1"
    assert actual["package_id"] == PACKAGE
    assert actual["owner_id"] == OWNER and actual["environment_id"] == ENVIRONMENT
    assert actual["task_ids"] == [TASK]
    assert actual["observations"][0]["result"] == original["result"]
    assert actual["observations"][0]["result_sha256"] == fingerprint(original["result"])
    assert actual["fingerprint"] == fingerprint({k: v for k, v in actual.items() if k != "fingerprint"})
    saved = deepcopy(actual)
    assert validate(actual) == saved and actual == saved
    original["result"]["logs"][0]["message"] = "caller mutation"
    assert actual == saved


def test_default_identity_is_canonical_and_same_tool_repeated_sampling_keeps_order():
    first, second = observation(), observation()
    second["result"]["responding"] = False
    actual = package(package_id=None, task_ids=None, observations=[first, second])
    assert str(UUID(actual["package_id"])) == actual["package_id"]
    assert actual["task_ids"] == []
    assert [o["observation_id"] for o in actual["observations"]] == [first["observation_id"], second["observation_id"]]
    assert [o["result"]["responding"] for o in actual["observations"]] == [True, False]


def test_error_result_is_preserved_without_fabricating_health_or_a_review_signature():
    result = {"status": "error", "observed_at": OBSERVED, "error_code": "probe_timeout", "message": "探针超时"}
    actual = package(observations=[observation(result=result)])
    assert actual["observations"][0]["result"] == result
    assert "root_cause" not in actual and "human_reviewed" not in actual
    assert "reviewer" not in actual and "gold_answer" not in actual


def test_equivalent_timezone_instants_are_valid_and_raw_result_time_is_preserved():
    sampled = observation()
    sampled["result"]["observed_at"] = "2026-11-24T18:00:02+08:00"
    actual = package(observations=[sampled])
    assert actual["observations"][0]["result"]["observed_at"] == "2026-11-24T18:00:02+08:00"
    assert validate(actual) == actual


@pytest.mark.parametrize("field,value", [
    ("owner_id", ""), ("owner_id", " owner-a"), ("owner_id", "a" * 101),
    ("environment_id", "supportlab "), ("environment_id", True),
    ("package_id", PACKAGE.upper()), ("package_id", PACKAGE.replace("-", "")),
    ("task_ids", [TASK, TASK]), ("task_ids", [TASK.upper()]), ("task_ids", ["unknown-task"]),
    ("task_ids", [str(uuid4()) for _ in range(33)]),
])
def test_invalid_identity_and_task_scope_shape_is_rejected(field, value):
    rejected(INVALID, lambda: package(**{field: value}))


@pytest.mark.parametrize("count", [0, 33])
def test_observation_count_bounds_reject_empty_or_over_limit(count):
    rejected(INVALID, lambda: package(observations=[observation() for _ in range(count)]))


def test_thirty_two_observations_and_task_ids_are_allowed():
    actual = package(
        observations=[observation() for _ in range(32)],
        task_ids=[str(uuid4()) for _ in range(32)],
    )
    assert len(actual["observations"]) == len(actual["task_ids"]) == 32


def test_duplicate_observation_id_and_non_tool_observation_are_rejected():
    first = observation()
    rejected(INVALID, lambda: package(observations=[first, deepcopy(first)]))
    first["kind"] = "retrieval"
    rejected(INVALID, lambda: package(observations=[first]))


@pytest.mark.parametrize("location", ["observation", "arguments", "result", "nested_result"])
def test_environment_mismatch_is_rejected_at_each_observed_scope(location):
    sampled = observation()
    if location == "observation":
        sampled["environment_id"] = "other-environment"
    elif location == "arguments":
        sampled["arguments"]["environment_id"] = "other-environment"
    elif location == "result":
        sampled["result"]["environment_id"] = "other-environment"
    else:
        sampled["result"]["rows"] = [{"environment_id": "other-environment"}]
    rejected(SCOPE, lambda: package(observations=[sampled]))


def test_nested_task_id_must_be_explicitly_related_to_the_package():
    sampled = observation(result={"status": "ok", "observed_at": OBSERVED, "logs": [{"task_id": str(uuid4())}]})
    rejected(SCOPE, lambda: package(observations=[sampled]))
    matching = observation(result={"status": "ok", "observed_at": OBSERVED, "task_id": TASK})
    assert package(observations=[matching])["observations"][0]["result"]["task_id"] == TASK


@pytest.mark.parametrize("scope", [{"owner_id": "owner-b"}, {"environment_id": "other-environment"}])
def test_validation_requires_explicit_caller_scope(scope):
    actual = package()
    before = deepcopy(actual)
    rejected(SCOPE, lambda: validate(actual, **scope))
    assert actual == before


@pytest.mark.parametrize("where,stamp", [
    ("started_at", "2026-11-24T10:02:00+00:00"),
    ("finished_at", "2026-11-24T11:00:01+00:00"),
    ("started_at", "2026-11-24T10:00:00"),
    ("observed_at", "2026-11-24T09:59:59+00:00"),
    ("captured_at", "2026-11-24T10:00:01+00:00"),
    ("captured_at", "2026-11-24T10:01:01+00:00"),
    ("result_time", "2026-11-24T10:00:01+00:00"),
])
def test_sampling_window_and_result_clock_must_agree(where, stamp):
    given = inputs()
    if where in {"started_at", "finished_at"}:
        given[where] = stamp
    elif where == "result_time":
        given["observations"][0]["result"]["observed_at"] = stamp
    else:
        given["observations"][0][where] = stamp
    rejected(INVALID, lambda: build_observation_package(**given))


def test_equal_sampling_instant_and_one_hour_outer_boundary_are_accepted():
    sampled = observation()
    sampled["captured_at"] = OBSERVED
    exact = package(started_at=OBSERVED, finished_at=OBSERVED, observations=[sampled])
    assert validate(exact) == exact
    one_hour = package(finished_at="2026-11-24T11:00:00+00:00")
    assert validate(one_hour) == one_hour


@pytest.mark.parametrize("tool,arguments", [
    ("execute_shell", {"environment_id": ENVIRONMENT, "command": "whoami"}),
    ("get_service_health", {"environment_id": ENVIRONMENT}),
    ("get_worker_status", {"environment_id": ENVIRONMENT, "url": "http://example.invalid"}),
    ("get_queue_status", {"environment_id": ENVIRONMENT, "queue_name": ""}),
    ("get_recent_logs", {"environment_id": ENVIRONMENT, "service_id": "worker", "since": START, "until": FINISH, "limit": True}),
    ("get_recent_logs", {"environment_id": ENVIRONMENT, "service_id": "worker", "since": START, "until": FINISH, "limit": 201}),
    ("get_recent_logs", {"environment_id": ENVIRONMENT, "service_id": "worker", "since": FINISH, "until": START}),
    ("get_recent_logs", {"environment_id": ENVIRONMENT, "service_id": "worker", "since": "2026-11-24T09:59:59+00:00", "until": FINISH}),
])
def test_only_local_readonly_tool_schema_and_log_window_are_accepted(tool, arguments):
    rejected(INVALID, lambda: package(observations=[observation(tool=tool, arguments=arguments)]))


def test_all_six_local_tool_contracts_can_be_saved_without_requiring_six_per_package():
    params = {
        "get_service_health": {"environment_id": ENVIRONMENT, "service_id": "api"},
        "get_queue_status": {"environment_id": ENVIRONMENT, "queue_name": "supportlab.tasks"},
        "get_worker_status": {"environment_id": ENVIRONMENT},
        "check_database_connection": {"environment_id": ENVIRONMENT},
        "get_recent_logs": {"environment_id": ENVIRONMENT, "service_id": "worker", "since": START, "until": FINISH, "limit": 200},
        "get_dependency_status": {"environment_id": ENVIRONMENT, "dependency_id": "downstream"},
    }
    actual = package(observations=[observation(tool=t, arguments=a) for t, a in params.items()])
    assert {o["tool_name"] for o in actual["observations"]} == set(params)


@pytest.mark.parametrize("result", [
    {"status": "healthy", "observed_at": OBSERVED},
    {"status": "ok"},
    {"status": "error", "observed_at": OBSERVED},
    {"status": "error", "observed_at": OBSERVED, "error_code": " "},
])
def test_invalid_or_unexplained_result_status_is_not_turned_into_success(result):
    rejected(INVALID, lambda: package(observations=[observation(result=result)]))


@pytest.mark.parametrize("key", [
    "scenario", "fault_id", "oracle", "gold_answer", "control_root",
    "binding_sha256", "journal", "Authorization", "password", "token", "database_url",
    "SUPPORTLAB_MCP_TOKEN", "SUPPORTLAB_DATABASE_PASSWORD", "SUPPORTLAB_PROBE_DATABASE_PASSWORD",
    "SUPPORTLAB_DATABASE_URL", "SUPPORTLAB_DATABASE_PROBE_URL", "SUPPORTLAB_BROKER_URL",
    "SUPPORTLAB_BROKER_PROBE_URL",
])
def test_control_answers_and_credentials_are_rejected_recursively(key):
    marker = "private-value-must-not-be-returned"
    sampled = observation()
    sampled["result"]["metadata"] = [{key: marker}]
    error = rejected(INVALID, lambda: package(observations=[sampled]))
    assert marker not in str(error)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), {1: "non-string-key"}, b"not-json"])
def test_non_strict_json_values_are_rejected(value):
    sampled = observation()
    sampled["result"]["value"] = value
    rejected(INVALID, lambda: package(observations=[sampled]))


def test_json_cycle_and_excessive_depth_fail_safely():
    cyclic = []
    cyclic.append(cyclic)
    sampled = observation()
    sampled["result"]["value"] = cyclic
    rejected(INVALID, lambda: package(observations=[sampled]))
    deep = "leaf"
    for _ in range(34):
        deep = {"nested": deep}
    sampled["result"]["value"] = deep
    rejected(INVALID, lambda: package(observations=[sampled]))


def test_result_utf8_byte_budget_includes_exact_boundary_and_rejects_one_more_byte():
    result = result_sized(64 * 1024)
    assert package(observations=[observation(result=result)])["observations"][0]["result"] == result
    result["padding"] += "x"
    rejected(INVALID, lambda: package(observations=[observation(result=result)]))
    result = result_sized(64 * 1024 - 2)
    result["padding"] += "中"
    assert len(canonical(result)) == 64 * 1024 + 1
    rejected(INVALID, lambda: package(observations=[observation(result=result)]))


def test_whole_package_budget_applies_even_when_each_result_is_legal():
    result = result_sized(64 * 1024)
    legal = package(observations=[observation(result=deepcopy(result)) for _ in range(31)])
    assert len(canonical(legal)) < 2 * 1024 * 1024
    rejected(INVALID, lambda: package(observations=[observation(result=deepcopy(result)) for _ in range(32)]))


@pytest.mark.parametrize("change", ["body", "result_hash", "package_hash"])
def test_content_tampering_cannot_be_validated_by_reusing_a_previous_hash(change):
    actual = package()
    if change == "body":
        actual["observations"][0]["result"]["responding"] = False
    elif change == "result_hash":
        actual["observations"][0]["result_sha256"] = "0" * 64
        resign(actual)
    else:
        actual["fingerprint"] = "0" * 64
    rejected(CORRUPT, lambda: validate(actual))


def test_rehashing_does_not_legalize_unknown_fields_or_out_of_scope_content():
    actual = package()
    actual["diagnosis"] = "invented answer"
    resign(actual)
    rejected(INVALID, lambda: validate(actual))
    actual = package()
    actual["observations"][0]["environment_id"] = "other-environment"
    resign(actual)
    rejected(SCOPE, lambda: validate(actual))


def test_export_writes_two_fixed_files_with_actual_byte_manifest_and_loads_unchanged(tmp_path):
    actual = package()
    before = deepcopy(actual)
    output = tmp_path / "public-package"
    assert export(actual, output) == output
    assert actual == before
    assert {p.name for p in output.iterdir()} == {"package.json", "manifest.json"}
    raw = (output / "package.json").read_bytes()
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == {
        "schema_version": "support-observation-export-v1", "package_id": PACKAGE,
        "package_sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw),
    }
    assert load(output) == actual
    assert "scenario" not in raw.decode("utf-8") and "reviewer" not in raw.decode("utf-8")


def test_export_never_overwrites_existing_directory_or_file(tmp_path):
    actual = package()
    output = tmp_path / "existing"
    output.mkdir()
    marker = output / "keep.bin"
    marker.write_bytes(b"old-immutable-evidence")
    rejected("observation_export_exists", lambda: export(actual, output))
    assert marker.read_bytes() == b"old-immutable-evidence" and len(list(output.iterdir())) == 1
    file = tmp_path / "existing-file"
    file.write_bytes(b"keep-file")
    rejected("observation_export_exists", lambda: export(actual, file))
    assert file.read_bytes() == b"keep-file"


def test_invalid_package_cannot_leave_a_committed_export(tmp_path):
    actual = package()
    actual["fingerprint"] = "0" * 64
    output = tmp_path / "invalid"
    rejected(CORRUPT, lambda: export(actual, output))
    assert not output.exists()


def test_manifest_publication_failure_cleans_only_this_export_and_preserves_neighbor(tmp_path, monkeypatch):
    actual = package()
    output = tmp_path / "failed-export"
    neighbor = tmp_path / "unrelated-evidence.bin"
    neighbor.write_bytes(b"do-not-remove")
    original = Path.open

    def denied(path, *args, **kwargs):
        mode = args[0] if args else kwargs.get("mode", "r")
        if path.name == "manifest.json" and any(c in mode for c in "wax"):
            raise OSError("private-volume-diagnostic")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", denied)
    error = rejected("observation_export_failed", lambda: export(actual, output))
    assert "private-volume-diagnostic" not in str(error)
    assert not output.exists()
    assert neighbor.read_bytes() == b"do-not-remove"


def test_missing_export_and_uncommitted_directory_are_not_loadable(tmp_path):
    rejected("observation_package_missing", lambda: load(tmp_path / "missing"))
    incomplete = tmp_path / "incomplete"
    incomplete.mkdir()
    (incomplete / "package.json").write_bytes(canonical(package()))
    rejected("observation_package_missing", lambda: load(incomplete))


@pytest.mark.parametrize("change", ["package_bytes", "manifest_hash", "manifest_size", "manifest_identity", "extra_file"])
def test_saved_export_integrity_is_checked_before_its_contents_are_accepted(tmp_path, change):
    output = tmp_path / "saved"
    export(package(), output)
    path = output / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if change == "package_bytes":
        with (output / "package.json").open("ab") as stream:
            stream.write(b" ")
    elif change == "manifest_hash":
        manifest["package_sha256"] = "0" * 64
    elif change == "manifest_size":
        manifest["byte_size"] += 1
    elif change == "manifest_identity":
        manifest["package_id"] = str(uuid4())
    else:
        (output / "unexpected.json").write_text("{}", encoding="utf-8")
    path.write_bytes(canonical(manifest))
    rejected(CORRUPT, lambda: load(output))


def test_rehashed_file_still_requires_semantic_validity_and_explicit_scope(tmp_path):
    output = tmp_path / "saved"
    actual = package()
    export(actual, output)
    rejected(SCOPE, lambda: load(output, owner_id="owner-b"))
    actual["observations"][0]["captured_at"] = "2026-11-24T10:01:01+00:00"
    resign(actual)
    rewrite_manifest(output, canonical(actual))
    rejected(INVALID, lambda: load(output))


@pytest.mark.parametrize("target", ["package.json", "manifest.json"])
def test_loader_file_budgets_reject_oversized_saved_data(tmp_path, target):
    output = tmp_path / "saved"
    export(package(), output)
    size = 2 * 1024 * 1024 + 1 if target == "package.json" else 4 * 1024 + 1
    (output / target).write_bytes(b" " * size)
    rejected(CORRUPT, lambda: load(output))


def test_naive_or_malformed_result_clock_cannot_be_accepted_via_valid_outer_clock():
    for stamp in ("2026-11-24T10:00:02", "not-a-clock", 123):
        sampled = observation()
        sampled["result"]["observed_at"] = stamp
        rejected(INVALID, lambda sampled=sampled: package(observations=[sampled]))


def test_log_window_may_be_equal_but_cannot_exceed_one_hour():
    arguments = {"environment_id": ENVIRONMENT, "service_id": "worker", "since": START, "until": START, "limit": 1}
    assert package(observations=[observation(tool="get_recent_logs", arguments=arguments)])
    arguments["until"] = (datetime.fromisoformat(START) + timedelta(hours=1, seconds=1)).astimezone(UTC).isoformat()
    rejected(INVALID, lambda: package(observations=[observation(tool="get_recent_logs", arguments=arguments)]))


@pytest.mark.parametrize("status", [[], {}])
def test_non_scalar_status_is_a_safe_contract_error(status):
    sampled = observation(result={"status": status, "observed_at": OBSERVED})
    rejected(INVALID, lambda: package(observations=[sampled]))


def test_export_parent_occupied_by_file_is_io_failure_and_keeps_existing_bytes(tmp_path):
    parent = tmp_path / "occupied-parent"
    parent.write_bytes(b"keep-existing-parent")
    rejected("observation_export_failed", lambda: export(package(), parent / "new-export"))
    assert parent.read_bytes() == b"keep-existing-parent"


@pytest.mark.parametrize("target", ["package.json", "manifest.json"])
def test_duplicate_json_keys_are_rejected_even_with_matching_transport_hash(tmp_path, target):
    output = tmp_path / "duplicate-keys"
    actual = package()
    export(actual, output)
    if target == "package.json":
        raw = canonical(actual)
        duplicated = b'{"schema_version":"support-observation-package-v1",' + raw[1:]
        rewrite_manifest(output, duplicated)
    else:
        raw = (output / target).read_bytes()
        duplicated = b'{"schema_version":"support-observation-export-v1",' + raw[1:]
        (output / target).write_bytes(duplicated)
    rejected(CORRUPT, lambda: load(output))


def test_directory_cannot_stand_in_for_a_saved_package_file(tmp_path):
    output = tmp_path / "not-regular-file"
    export(package(), output)
    (output / "package.json").unlink()
    (output / "package.json").mkdir()
    rejected(CORRUPT, lambda: load(output))
