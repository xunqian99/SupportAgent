"""Public capability declarations and availability need no probes or database.

These tests cover declared scope, not a successful network observation, intent
classification, graph coverage enforcement, or diagnostic answer quality.
"""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from techresearch.config import Settings
from techresearch.support.context import ContextError, EnvironmentCatalog, RegisteredEnvironment
from techresearch.support.diagnostic_metadata import (
    CoverageMetadata,
    DiagnosticProfile,
    ProbeCapability,
)
from techresearch.support.mcp_client import ScopedDiagnosticTools

OWNER = "metadata-owner"
OTHER_OWNER = "metadata-other-owner"
ENVIRONMENT = "metadata-environment"
SERVICES = ["api", "worker", "redis", "postgres", "downstream"]
TOKEN = "metadata-private-readonly-token"
MCP_URL = "http://metadata-diagnostic.invalid/mcp"
WINDOW = {"since": "2026-12-02T00:00:00Z", "until": "2026-12-02T00:30:00Z"}


def capability(identifier="worker_control", tool="get_worker_status", subject=None, **changes):
    return {
        "id": identifier,
        "tool_name": tool,
        "subject": subject,
        "vantage": "diagnostic_process",
        "description": "A bounded observation from the declared diagnostic process.",
        **changes,
    }


def profile(identifier="worker_current", **changes):
    return {
        "id": identifier,
        "title": "Current worker observation",
        "service_ids": ["worker"],
        "required_capability_ids": ["worker_control"],
        "requires_document_retrieval": False,
        **changes,
    }


def metadata():
    return {
        "schema_version": "diagnostic-coverage-v1",
        "capabilities": [
            capability(),
            capability("database_readonly", "check_database_connection"),
            capability("api_health", "get_service_health", "api"),
            capability("worker_health", "get_service_health", "worker"),
            capability("redis_health", "get_service_health", "redis"),
            capability("queue_backlog", "get_queue_status", "supportlab.tasks"),
            capability("downstream_probe", "get_dependency_status", "downstream"),
            capability("api_logs", "get_recent_logs", "api"),
            capability("worker_logs", "get_recent_logs", "worker"),
            capability("downstream_logs", "get_recent_logs", "downstream"),
        ],
        "profiles": [
            profile(),
            profile(
                "task_diagnosis",
                title="Task path diagnosis with documents",
                service_ids=SERVICES.copy(),
                required_capability_ids=[
                    "worker_control", "queue_backlog", "downstream_probe", "worker_logs",
                ],
                requires_document_retrieval=True,
            ),
        ],
    }


def registration(*, declaration=True, **changes):
    value = {
        "id": ENVIRONMENT,
        "title": "Public metadata environment",
        "owner_ids": [OWNER],
        "service_ids": SERVICES.copy(),
    }
    if declaration:
        value["coverage_metadata"] = metadata()
    return {**value, **changes}


def scoped_tools(*, context=None, owner=OWNER, declaration=True, connected=True):
    config = Settings(
        _env_file=None,
        support_environments=[registration(declaration=declaration)],
        support_mcp_connections=[{
            "environment_id": ENVIRONMENT, "url": MCP_URL, "token": TOKEN,
        }] if connected else [],
    )
    # Deliberately bypass __init__: no sessions, dispatcher, client or claim DB
    # service exists. Reading public metadata must depend only on these values.
    tools = ScopedDiagnosticTools.__new__(ScopedDiagnosticTools)
    tools.settings_loader = lambda: config
    tools.claim = SimpleNamespace(owner_id=owner)
    tools.context = deepcopy(context if context is not None else {"environment_id": ENVIRONMENT})
    return tools, config


def indexed_capabilities(view):
    return {row["id"]: row for row in view["capabilities"]}


def test_public_metadata_roundtrips_without_changing_its_input_or_default_version():
    value = metadata()
    before = deepcopy(value)
    parsed = CoverageMetadata.model_validate(value)
    assert parsed.model_dump(mode="json") == value == before
    without_version = deepcopy(value)
    without_version.pop("schema_version")
    assert CoverageMetadata.model_validate(without_version).model_dump(mode="json") == value
    assert CoverageMetadata.model_validate_json(parsed.model_dump_json()) == parsed


@pytest.mark.parametrize("tool", ["get_worker_status", "check_database_connection"])
def test_environment_only_tools_have_no_caller_selected_subject(tool):
    assert ProbeCapability.model_validate(capability(tool=tool)).subject is None
    with pytest.raises(ValidationError):
        ProbeCapability.model_validate(capability(tool=tool, subject="worker"))


@pytest.mark.parametrize("tool,subject", [
    ("get_service_health", "api"),
    ("get_queue_status", "supportlab.tasks"),
    ("get_recent_logs", "worker"),
    ("get_dependency_status", "downstream"),
])
def test_targeted_tools_require_their_explicit_public_subject(tool, subject):
    assert ProbeCapability.model_validate(capability(tool=tool, subject=subject)).subject == subject
    with pytest.raises(ValidationError):
        ProbeCapability.model_validate(capability(tool=tool))


@pytest.mark.parametrize("changes", [
    {"id": True}, {"id": 1}, {"id": ""}, {"id": "i" * 101},
    {"id": " worker"}, {"id": "worker\ncontrol"},
    {"tool_name": "get_database_records"}, {"tool_name": True},
    {"subject": True}, {"subject": 1},
    {"vantage": False}, {"vantage": ""}, {"vantage": "v" * 101},
    {"vantage": "diagnostic_process\x00"},
    {"description": True}, {"description": ""}, {"description": "d" * 501},
    {"description": "unbounded explanation "},
])
def test_capability_rejects_coercions_unknown_tools_and_unbounded_public_text(changes):
    with pytest.raises(ValidationError):
        ProbeCapability.model_validate(capability(**changes))


def test_public_text_exact_bounds_accept_unicode_without_byte_counting():
    parsed = ProbeCapability.model_validate(capability(
        identifier="标" * 100, vantage="视" * 100, description="说" * 500,
    ))
    assert len(parsed.id) == len(parsed.vantage) == 100 and len(parsed.description) == 500


@pytest.mark.parametrize("changes", [
    {"requires_document_retrieval": 1}, {"requires_document_retrieval": "false"},
    {"service_ids": "worker"}, {"service_ids": ("worker",)}, {"service_ids": [True]},
    {"service_ids": ["worker", "worker"]}, {"service_ids": [" worker"]},
    {"required_capability_ids": "worker_control"},
    {"required_capability_ids": ("worker_control",)},
    {"required_capability_ids": [False]},
    {"required_capability_ids": ["worker_control", "worker_control"]},
    {"required_capability_ids": ["worker_control\n"]},
    {"id": True}, {"title": ""}, {"title": "t" * 201},
    {"title": " task"},
])
def test_profile_rejects_coerced_requirements_duplicate_targets_and_nonlists(changes):
    with pytest.raises(ValidationError):
        DiagnosticProfile.model_validate(profile(**changes))


def test_profile_must_require_a_probe_or_document_retrieval():
    with pytest.raises(ValidationError):
        DiagnosticProfile.model_validate(profile(required_capability_ids=[]))
    parsed = DiagnosticProfile.model_validate(profile(
        required_capability_ids=[], requires_document_retrieval=True,
    ))
    assert parsed.requires_document_retrieval is True and parsed.required_capability_ids == []


@pytest.mark.parametrize("field", ["service_ids", "required_capability_ids"])
def test_profile_identifier_lists_are_bounded(field):
    values = [f"public-{index}" for index in range(32)]
    assert len(getattr(DiagnosticProfile.model_validate(profile(**{field: values})), field)) == 32
    with pytest.raises(ValidationError):
        DiagnosticProfile.model_validate(profile(**{field: [*values, "overflow"]}))


@pytest.mark.parametrize("model,payload", [
    (ProbeCapability, capability()),
    (DiagnosticProfile, profile()),
    (CoverageMetadata, metadata()),
])
def test_public_models_forbid_private_extra_fields_and_frozen_field_assignment(model, payload):
    with pytest.raises(ValidationError):
        model.model_validate({**payload, "control_root": "private-control-directory"})
    parsed = model.model_validate(payload)
    field = "schema_version" if model is CoverageMetadata else "id"
    with pytest.raises(ValidationError):
        setattr(parsed, field, "mutated")


@pytest.mark.parametrize("field,value", [
    ("schema_version", "diagnostic-coverage-v2"), ("schema_version", True),
    ("capabilities", []), ("capabilities", (capability(),)),
    ("profiles", (profile(),)),
])
def test_metadata_rejects_wrong_version_empty_capabilities_and_nonlist_payloads(field, value):
    with pytest.raises(ValidationError):
        CoverageMetadata.model_validate({**metadata(), field: value})


def test_metadata_capability_and_profile_limits_accept_boundary_and_reject_overflow():
    capabilities = [capability(identifier=f"worker-{index}", tool="get_service_health", subject=f"service-{index}")
                    for index in range(32)]
    profiles = [profile(identifier=f"profile-{index}", service_ids=["service-0"], required_capability_ids=["worker-0"])
                for index in range(16)]
    boundary = {"capabilities": capabilities, "profiles": profiles}
    assert len(CoverageMetadata.model_validate(boundary).capabilities) == 32
    assert len(CoverageMetadata.model_validate(boundary).profiles) == 16
    with pytest.raises(ValidationError):
        CoverageMetadata.model_validate({**boundary, "capabilities": [*capabilities, capability("overflow")]})
    with pytest.raises(ValidationError):
        CoverageMetadata.model_validate({**boundary, "profiles": [*profiles, profile(
            identifier="overflow", service_ids=["service-0"], required_capability_ids=["worker-0"],
        )]})


@pytest.mark.parametrize("kind", ["capability-id", "profile-id", "dangling-reference", "profile-service"])
def test_metadata_rejects_ambiguous_identity_dangling_requirement_and_out_of_profile_service(kind):
    value = metadata()
    if kind == "capability-id":
        value["capabilities"].append(deepcopy(value["capabilities"][0]))
    elif kind == "profile-id":
        value["profiles"].append(deepcopy(value["profiles"][0]))
    elif kind == "dangling-reference":
        value["profiles"][0]["required_capability_ids"] = ["nonexistent_probe"]
    else:
        value["profiles"][0]["required_capability_ids"] = ["api_health"]
    with pytest.raises(ValidationError):
        CoverageMetadata.model_validate(value)


@pytest.mark.parametrize("tool", ["get_service_health", "get_recent_logs"])
def test_registration_rejects_a_service_probe_outside_its_operator_authorization(tool):
    value = metadata()
    value["capabilities"].append(capability("foreign_service", tool, "foreign-service"))
    with pytest.raises(ValidationError):
        RegisteredEnvironment.model_validate(registration(coverage_metadata=value))


def test_registration_rejects_a_profile_that_expands_the_environment_service_grant():
    value = metadata()
    value["profiles"][0]["service_ids"].append("foreign-service")
    with pytest.raises(ValidationError):
        RegisteredEnvironment.model_validate(registration(coverage_metadata=value))


def test_queue_and_dependency_subjects_are_not_misread_as_service_ids():
    value = {
        "capabilities": [
            capability("backlog", "get_queue_status", "supportlab.unlisted-as-service"),
            capability("downstream", "get_dependency_status", "dependency-unlisted-as-service"),
        ],
        "profiles": [profile(required_capability_ids=["backlog", "downstream"])],
    }
    parsed = RegisteredEnvironment.model_validate(registration(coverage_metadata=value))
    assert parsed.coverage_metadata is not None
    assert parsed.coverage_metadata.validate_services(parsed.service_ids) is parsed.coverage_metadata


def test_catalog_returns_fresh_public_metadata_without_changing_legacy_visible_shape():
    catalog = EnvironmentCatalog([
        registration(),
        registration(id="foreign-environment", owner_ids=[OTHER_OWNER]),
    ])
    visible = [{"id": ENVIRONMENT, "title": "Public metadata environment", "service_ids": sorted(SERVICES)}]
    assert catalog.visible(OWNER) == visible
    first = catalog.coverage_metadata(OWNER, {"environment_id": ENVIRONMENT})
    assert first == metadata()
    assert "owner_ids" not in json.dumps(first)
    first["capabilities"][0]["description"] = "caller changed a returned view"
    first["profiles"][0]["service_ids"].append("foreign-service")
    assert catalog.coverage_metadata(OWNER, {"environment_id": ENVIRONMENT}) == metadata()
    assert catalog.visible(OWNER) == visible


@pytest.mark.parametrize("owner,context", [
    (OTHER_OWNER, {"environment_id": ENVIRONMENT}),
    (OWNER, {"environment_id": "unknown-environment"}),
    (OWNER, {"environment_id": ENVIRONMENT, "service_id": "foreign-service"}),
    (OWNER, {"service_id": "worker"}),
])
def test_catalog_validates_owner_environment_and_service_before_releasing_metadata(owner, context):
    catalog = EnvironmentCatalog([registration()])
    with pytest.raises(ContextError):
        catalog.coverage_metadata(owner, context)


def test_legacy_environment_and_unselected_environment_return_none_without_added_ui_fields():
    catalog = EnvironmentCatalog([registration(declaration=False)])
    assert catalog.coverage_metadata(OWNER, {"environment_id": ENVIRONMENT}) is None
    assert catalog.coverage_metadata(OWNER, {}) is None
    assert catalog.visible(OWNER) == [{
        "id": ENVIRONMENT, "title": "Public metadata environment", "service_ids": sorted(SERVICES),
    }]
    tools, _ = scoped_tools(declaration=False)
    assert tools.coverage_metadata is None
    unselected, _ = scoped_tools(context={})
    assert unselected.coverage_metadata is None


def test_scope_view_is_plain_json_and_declared_availability_is_not_a_probe_result():
    tools, config = scoped_tools(context={"environment_id": ENVIRONMENT, "time_range": WINDOW})
    before = config.model_dump(mode="json")
    view = tools.coverage_metadata
    assert json.loads(json.dumps(view)) == view
    assert view["environment_id"] == ENVIRONMENT
    assert view["schema_version"] == "diagnostic-coverage-v1"
    assert view["profiles"] == metadata()["profiles"]
    assert all(row["available"] is True and row["unavailable_reason"] is None for row in view["capabilities"])
    assert all(not {"status", "observed_at", "reachable"} & row.keys() for row in view["capabilities"])
    wire = json.dumps(view)
    for private in (TOKEN, MCP_URL, OWNER, "owner_ids", "support_mcp_connections"):
        assert private not in wire
    assert config.model_dump(mode="json") == before
    view["capabilities"][0]["available"] = False
    assert tools.coverage_metadata["capabilities"][0]["available"] is True


def test_confirmed_service_filters_only_service_probe_targets_without_losing_declared_requirements():
    tools, _ = scoped_tools(context={
        "environment_id": ENVIRONMENT, "service_id": "worker", "time_range": WINDOW,
    })
    view = tools.coverage_metadata
    rows = indexed_capabilities(view)
    for identifier in ("api_health", "redis_health", "api_logs", "downstream_logs"):
        assert rows[identifier]["available"] is False
        assert rows[identifier]["unavailable_reason"] == "service_scope"
    for identifier in (
        "worker_control", "database_readonly", "worker_health", "worker_logs", "queue_backlog", "downstream_probe",
    ):
        assert rows[identifier]["available"] is True
        assert rows[identifier]["unavailable_reason"] is None
    assert view["profiles"] == metadata()["profiles"], "Scope must not silently delete unsatisfied requirements"


def test_missing_log_window_is_unavailable_and_service_scope_takes_precedence():
    tools, _ = scoped_tools(context={"environment_id": ENVIRONMENT, "service_id": "worker"})
    rows = indexed_capabilities(tools.coverage_metadata)
    assert rows["worker_logs"]["available"] is False
    assert rows["worker_logs"]["unavailable_reason"] == "time_scope"
    assert rows["api_logs"]["unavailable_reason"] == "service_scope"
    assert rows["downstream_logs"]["unavailable_reason"] == "service_scope"
    assert rows["worker_control"]["available"] is True


def test_environment_wide_scope_requires_a_time_window_only_for_logs():
    tools, _ = scoped_tools()
    for row in tools.coverage_metadata["capabilities"]:
        assert row["available"] is (row["tool_name"] != "get_recent_logs")
        assert row["unavailable_reason"] == ("time_scope" if row["tool_name"] == "get_recent_logs" else None)


def test_missing_mcp_connection_keeps_goals_visible_but_cannot_authorize_any_probe():
    tools, _ = scoped_tools(connected=False)
    view = tools.coverage_metadata
    assert view["profiles"] == metadata()["profiles"] and tools.allowed_tools == set()
    assert len(view["capabilities"]) == len(metadata()["capabilities"])
    assert all(row["available"] is False and row["unavailable_reason"] == "tool_not_allowed"
               for row in view["capabilities"])


@pytest.mark.parametrize("owner,context", [
    (OTHER_OWNER, {"environment_id": ENVIRONMENT}),
    (OWNER, {"environment_id": "unknown-environment"}),
    (OWNER, {"environment_id": ENVIRONMENT, "service_id": "foreign-service"}),
])
def test_scoped_metadata_cannot_bypass_owner_or_confirmed_environment_permissions(owner, context):
    tools, _ = scoped_tools(owner=owner, context=context)
    with pytest.raises(ContextError):
        _ = tools.coverage_metadata


def test_scoped_metadata_rechecks_current_owner_grants_instead_of_retaining_an_old_view():
    tools, config = scoped_tools()
    assert tools.coverage_metadata is not None
    tools.settings_loader = lambda: config.model_copy(update={"support_environments": []})
    with pytest.raises(ContextError):
        _ = tools.coverage_metadata


def test_one_public_tool_selector_cannot_claim_two_distinct_vantages_or_capabilities():
    value = metadata()
    original = deepcopy(value["capabilities"][0])
    value["capabilities"].append({**original, "id": "second-view", "vantage": "other-business-process"})
    with pytest.raises(ValidationError, match="选择器"):
        CoverageMetadata.model_validate(value)
