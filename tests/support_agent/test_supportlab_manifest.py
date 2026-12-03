"""L3a manifest and ownership contracts; every inspect value is explicit test data.

These tests perform no Docker, network, database or filesystem operations.
They cannot establish that any actual deployment is healthy or correctly owned.
"""

import copy
import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest

from techresearch.supportlab_manifest import (
    LabControlError,
    LabManifest,
    capture_manifest,
    parse_manifest,
    verify_manifest,
)

ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")
INSTANCE = "86b3e64822b64ac4be430cd0fcaeec10"
OWNER = "b10342d0-4bdf-4ab2-8202-f6a91933f804"
PROJECT = "supportlab-manifest-test"
DAEMON = "explicit-test-daemon-v1"
NETWORK_NAME = "supportlab-manifest-test-network"
SECRET = "postgresql://private-user:private-password@private-host/private-database"


def identity(label):
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


NETWORK_ID = identity("network")
CONTAINER_IDS = {role: identity("container-" + role) for role in ROLES}
IMAGE_IDS = {role: "sha256:" + identity("image-" + role) for role in ROLES}


def labels(role):
    return {
        "techresearch.acceptance_owner": INSTANCE,
        "techresearch.acceptance_role": role,
        "com.docker.compose.project": PROJECT,
    }


def topology():
    containers = {
        role: {
            "Id": CONTAINER_IDS[role],
            "Name": "/" + PROJECT + "-" + role,
            "Image": IMAGE_IDS[role],
            "State": {
                "Running": True, "Status": "running", "Paused": False,
                "Restarting": False, "Dead": False,
            },
            "Config": {"Labels": labels(role), "Env": ["PRIVATE_CONNECTION=" + SECRET]},
            "HostConfig": {
                "NetworkMode": NETWORK_ID, "RestartPolicy": {"Name": "no"},
            },
            "NetworkSettings": {"Networks": {
                NETWORK_NAME: {"NetworkID": NETWORK_ID, "EndpointID": identity(role + "-endpoint"),
                               "IPAddress": "172.29.0.2"},
            }},
        }
        for role in ROLES
    }
    network = {
        "Id": NETWORK_ID, "Name": NETWORK_NAME, "Labels": labels("network"),
        "Containers": {CONTAINER_IDS[role]: {"Name": PROJECT + "-" + role} for role in ROLES},
    }
    return {"daemon_id": DAEMON, "network": network, "containers": containers}


def capture_arguments():
    return {
        "instance_id": INSTANCE, "project": PROJECT, "environment_id": "supportlab-test",
        "owner_id": OWNER, "queue": "supportlab.manifest-test", "worker_name": "supportlab@manifest-test",
    }


def manifest_payload():
    return {
        "schema_version": "supportlab-control-manifest-v1",
        **capture_arguments(),
        "daemon_id": DAEMON, "network_id": NETWORK_ID,
        "created_at": "2026-11-24T05:00:00+00:00",
        "resources": {role: {"container_id": CONTAINER_IDS[role], "image_id": IMAGE_IDS[role]} for role in ROLES},
    }


def encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")


def valid_manifest():
    # Construct a trusted model directly so guard cases do not depend on capture.
    return LabManifest.model_validate_json(encoded(manifest_payload()))


def assert_control_error(call, *, code=None):
    with pytest.raises(LabControlError) as exc:
        call()
    if code is not None:
        assert exc.value.code == code
    assert SECRET not in str(exc.value)
    return exc.value


def test_capture_returns_white_listed_manifest_without_mutating_inspect_inputs():
    actual = topology()
    before = copy.deepcopy(actual)
    started = datetime.now(UTC)
    manifest = capture_manifest(**capture_arguments(), **actual)
    assert isinstance(manifest, LabManifest)
    public = manifest.model_dump(mode="json")
    expected = manifest_payload()
    assert public.keys() == expected.keys()
    assert {key: value for key, value in public.items() if key != "created_at"} == {
        key: value for key, value in expected.items() if key != "created_at"
    }
    assert started <= manifest.created_at <= datetime.now(UTC)
    assert manifest.created_at.utcoffset() == timedelta(0)
    assert SECRET not in json.dumps(public) and "Env" not in json.dumps(public)
    assert actual == before


def test_manifest_roundtrip_is_strict_and_preserves_full_resource_identities():
    original = valid_manifest()
    parsed = parse_manifest(original.model_dump_json().encode("utf-8"))
    assert isinstance(parsed, LabManifest)
    assert parsed.model_dump(mode="json") == original.model_dump(mode="json")
    assert parsed.created_at.utcoffset() == timedelta(0)
    assert set(parsed.resources) == set(ROLES)
    assert len({parsed.network_id, *(item.container_id for item in parsed.resources.values())}) == 7


def test_parser_accepts_exact_64kib_but_rejects_one_more_byte():
    raw = encoded(manifest_payload())
    exact = raw + b" " * (65536 - len(raw))
    assert parse_manifest(exact).network_id == NETWORK_ID
    assert_control_error(lambda: parse_manifest(exact + b" "), code="manifest_invalid")


@pytest.mark.parametrize("raw", [
    b"", b"{}", b"[]", b"null", b"true", b"1", b"{", b"\xff",
    b"[" * 1100 + b"0" + b"]" * 1100,
])
def test_parser_rejects_invalid_or_non_manifest_json_as_safe_contract_error(raw):
    assert_control_error(lambda: parse_manifest(raw), code="manifest_invalid")


@pytest.mark.parametrize("raw", [None, {}, "{}", 1, True, bytearray(b"{}")])
def test_parser_requires_actual_bytes_without_input_coercion(raw):
    assert_control_error(lambda: parse_manifest(raw), code="manifest_invalid")


@pytest.mark.parametrize("where", ["top", "resource"])
def test_duplicate_json_keys_are_rejected_even_when_the_value_is_identical(where):
    raw = encoded(manifest_payload())
    if where == "top":
        raw = raw.replace(b'{"schema_version":', b'{"schema_version":"supportlab-control-manifest-v1","schema_version":', 1)
    else:
        key = b'"container_id": "' + CONTAINER_IDS["api"].encode() + b'"'
        raw = raw.replace(key, key + b", " + key, 1)
    assert_control_error(lambda: parse_manifest(raw), code="manifest_invalid")


@pytest.mark.parametrize("constant", [b"NaN", b"Infinity", b"-Infinity"])
def test_non_finite_json_constants_are_rejected(constant):
    raw = encoded(manifest_payload()).replace(b'"daemon_id": "' + DAEMON.encode() + b'"', b'"daemon_id": ' + constant)
    assert_control_error(lambda: parse_manifest(raw), code="manifest_invalid")


@pytest.mark.parametrize(("field", "bad"), [
    ("schema_version", "supportlab-control-manifest-v2"),
    ("instance_id", "../escape"), ("instance_id", INSTANCE.upper()), ("instance_id", "86b3e648-22b6-4ac4-be43-0cd0fcaeec10"),
    ("project", "techresearch"), ("project", "supportlab-" + "x" * 70),
    ("environment_id", "../environment"), ("owner_id", "demo-user"), ("owner_id", OWNER.upper()),
    ("queue", "celery"), ("worker_name", "supportlab@%h"),
    ("daemon_id", ""), ("daemon_id", "x" * 129), ("daemon_id", "line\nbreak"), ("daemon_id", "中文"),
    ("network_id", NETWORK_ID[:12]), ("network_id", NETWORK_ID.upper()),
    ("created_at", "2026-11-24T05:00:00"), ("created_at", "not-a-date"), ("created_at", 1795496400),
    ("resources", []), ("instance_id", True), ("owner_id", 1),
])
def test_manifest_rejects_invalid_identity_metadata_and_implicit_coercion(field, bad):
    payload = manifest_payload()
    payload[field] = bad
    assert_control_error(lambda: parse_manifest(encoded(payload)), code="manifest_invalid")


@pytest.mark.parametrize("project", ["supportlab", "supportlab-" + "x" * 69])
def test_valid_project_name_boundaries_are_accepted(project):
    payload = manifest_payload()
    payload["project"] = project
    assert parse_manifest(encoded(payload)).project == project


@pytest.mark.parametrize("where", ["manifest", "resource"])
def test_unknown_fields_and_embedded_credentials_are_not_silently_ignored(where):
    payload = manifest_payload()
    target = payload if where == "manifest" else payload["resources"]["api"]
    target["database_url"] = SECRET
    assert_control_error(lambda: parse_manifest(encoded(payload)), code="manifest_invalid")


@pytest.mark.parametrize("change", ["missing", "extra", "duplicate", "network_reused", "short_id", "bad_image", "extra_resource_field"])
def test_manifest_requires_exactly_six_distinct_complete_container_identities(change):
    payload = manifest_payload()
    resources = payload["resources"]
    if change == "missing":
        resources.pop("worker")
    elif change == "extra":
        resources["bootstrap"] = {"container_id": identity("bootstrap"), "image_id": IMAGE_IDS["api"]}
    elif change == "duplicate":
        resources["worker"]["container_id"] = CONTAINER_IDS["api"]
    elif change == "network_reused":
        resources["worker"]["container_id"] = NETWORK_ID
    elif change == "short_id":
        resources["worker"]["container_id"] = CONTAINER_IDS["worker"][:12]
    elif change == "bad_image":
        resources["worker"]["image_id"] = "latest"
    else:
        resources["worker"]["command"] = "delete-everything"
    assert_control_error(lambda: parse_manifest(encoded(payload)), code="manifest_invalid")


def test_shared_application_image_is_allowed_without_weakening_container_uniqueness():
    payload = manifest_payload()
    for role in ("api", "mcp", "worker", "downstream"):
        payload["resources"][role]["image_id"] = IMAGE_IDS["api"]
    result = parse_manifest(encoded(payload))
    assert result.resources["api"].image_id == result.resources["worker"].image_id
    assert result.resources["api"].container_id != result.resources["worker"].container_id


@pytest.mark.parametrize("role", ROLES)
def test_initial_capture_requires_every_business_container_running(role):
    actual = topology()
    actual["containers"][role]["State"].update(Running=False, Status="exited")
    actual["network"]["Containers"].pop(CONTAINER_IDS[role])
    assert_control_error(lambda: capture_manifest(**capture_arguments(), **actual))


def test_verified_observation_exposes_only_documented_facts_and_preserves_inputs():
    manifest = valid_manifest()
    actual = topology()
    before = copy.deepcopy(actual)
    started = datetime.now(UTC)
    observed = verify_manifest(manifest, **actual)
    assert set(observed) == {"schema_version", "observed_at", "instance_id", "daemon_id", "network", "resources"}
    assert observed["schema_version"] == "supportlab-control-inspection-v1"
    assert observed["instance_id"] == INSTANCE and observed["daemon_id"] == DAEMON
    timestamp = datetime.fromisoformat(observed["observed_at"].replace("Z", "+00:00"))
    assert started <= timestamp <= datetime.now(UTC) and timestamp.utcoffset() == timedelta(0)
    assert observed["network"] == {
        "network_id": NETWORK_ID, "name": NETWORK_NAME, "member_ids": sorted(CONTAINER_IDS.values()),
    }
    assert observed["resources"] == {role: {
        "container_id": CONTAINER_IDS[role], "image_id": IMAGE_IDS[role], "running": True, "status": "running",
    } for role in ROLES}
    public = json.dumps(observed, allow_nan=False)
    assert SECRET not in public and "Env" not in public and "IPAddress" not in public and "EndpointID" not in public
    assert actual == before


@pytest.mark.parametrize("network_mode", [NETWORK_ID, NETWORK_NAME])
def test_network_attachment_can_be_identified_by_full_id_or_actual_name(network_mode):
    actual = topology()
    for value in actual["containers"].values():
        value["HostConfig"]["NetworkMode"] = network_mode
    assert verify_manifest(valid_manifest(), **actual)["network"]["network_id"] == NETWORK_ID


@pytest.mark.parametrize("still_listed", [False, True])
def test_exited_registered_container_needs_no_ip_or_endpoint_and_may_leave_member_list(still_listed):
    actual = topology()
    worker = actual["containers"]["worker"]
    worker["State"].update(Running=False, Status="exited")
    worker["NetworkSettings"]["Networks"][NETWORK_NAME] = {
        "NetworkID": NETWORK_ID, "EndpointID": "", "IPAddress": "",
    }
    if not still_listed:
        actual["network"]["Containers"].pop(CONTAINER_IDS["worker"])
    observed = verify_manifest(valid_manifest(), **actual)
    assert observed["resources"]["worker"] == {
        "container_id": CONTAINER_IDS["worker"], "image_id": IMAGE_IDS["worker"], "running": False, "status": "exited",
    }


@pytest.mark.parametrize("target", ["container_id", "image", "owner", "role", "project", "missing_label", "missing_role", "extra_role"])
def test_replaced_or_relabelled_container_cannot_be_adopted_by_a_saved_manifest(target):
    actual = topology()
    worker = actual["containers"]["worker"]
    if target == "container_id":
        worker["Id"] = identity("same-name-replacement")
    elif target == "image":
        worker["Image"] = "sha256:" + identity("replacement-image")
    elif target in {"owner", "role", "project"}:
        key = {"owner": "techresearch.acceptance_owner", "role": "techresearch.acceptance_role", "project": "com.docker.compose.project"}[target]
        worker["Config"]["Labels"][key] = SECRET
    elif target == "missing_label":
        worker["Config"]["Labels"].pop("techresearch.acceptance_owner")
    elif target == "missing_role":
        actual["containers"].pop("worker")
    else:
        actual["containers"]["bootstrap"] = copy.deepcopy(worker)
    assert_control_error(lambda: verify_manifest(valid_manifest(), **actual))


@pytest.mark.parametrize("target", ["daemon", "network_id", "network_owner", "network_role", "network_project", "network_mode", "attachment_id", "extra_attachment", "foreign_member", "missing_running_member"])
def test_changed_daemon_or_network_topology_prevents_using_the_manifest(target):
    actual = topology()
    network = actual["network"]
    worker = actual["containers"]["worker"]
    if target == "daemon":
        actual["daemon_id"] = "different-daemon"
    elif target == "network_id":
        network["Id"] = identity("replacement-network")
    elif target.startswith("network_") and target != "network_mode":
        key = {"network_owner": "techresearch.acceptance_owner", "network_role": "techresearch.acceptance_role", "network_project": "com.docker.compose.project"}[target]
        network["Labels"][key] = SECRET
    elif target == "network_mode":
        worker["HostConfig"]["NetworkMode"] = "bridge"
    elif target == "attachment_id":
        worker["NetworkSettings"]["Networks"][NETWORK_NAME]["NetworkID"] = identity("other-network")
    elif target == "extra_attachment":
        worker["NetworkSettings"]["Networks"]["other"] = {"NetworkID": identity("other-network")}
    elif target == "foreign_member":
        network["Containers"][identity("unregistered-sidecar")] = {"Name": "same-looking-sidecar"}
    else:
        network["Containers"].pop(CONTAINER_IDS["worker"])
    assert_control_error(lambda: verify_manifest(valid_manifest(), **actual))


@pytest.mark.parametrize("change", ["paused", "restarting", "dead", "created", "running_false", "exited_true", "boolean_coercion"])
def test_only_consistent_running_or_exited_states_are_accepted(change):
    actual = topology()
    state = actual["containers"]["worker"]["State"]
    if change in {"paused", "restarting", "dead"}:
        state[change.capitalize()] = True
    elif change == "created":
        state.update(Running=False, Status="created")
    elif change == "running_false":
        state["Running"] = False
    elif change == "exited_true":
        state["Status"] = "exited"
    else:
        state["Running"] = 1
    assert_control_error(lambda: verify_manifest(valid_manifest(), **actual))


@pytest.mark.parametrize("location", ["container", "network"])
def test_malformed_inspect_values_are_safe_errors_instead_of_attribute_or_key_errors(location):
    actual = topology()
    if location == "container":
        actual["containers"]["worker"] = {"Id": SECRET}
    else:
        actual["network"] = {"Labels": SECRET}
    assert_control_error(lambda: verify_manifest(valid_manifest(), **actual))


def test_unknown_error_code_cannot_echo_an_input_connection_string():
    assert SECRET not in str(LabControlError(SECRET))
