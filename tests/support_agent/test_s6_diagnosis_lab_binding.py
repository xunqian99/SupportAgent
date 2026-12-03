"""L6a independent account versus physical Lab binding, before resource work.

All data is declared in memory. No subclass constructor, Docker CLI, database,
MCP client or model is invoked. User existence and authorization are separate
real-database preconditions; a canonical UUID alone does not prove either.
"""

from __future__ import annotations

import importlib
import json
from copy import deepcopy
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import UUID

import pytest

ACCOUNT = "1a1d8b3d-8bc7-413a-94c7-3a9e217a16ee"
INSTANCE = "52bd0b1f23bc4f5092f16d5b403277c1"
ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")
MCP_ENVIRONMENT_KEYS = {
    "SUPPORTLAB_ENVIRONMENT_ID", "SUPPORTLAB_OWNER_ID", "SUPPORTLAB_MCP_TOKEN",
    "SUPPORTLAB_API_URL", "SUPPORTLAB_BROKER_PROBE_URL", "SUPPORTLAB_DATABASE_PROBE_URL",
    "SUPPORTLAB_DEPENDENCY_URL", "SUPPORTLAB_QUEUE", "SUPPORTLAB_WORKER_NAME",
    "SUPPORTLAB_LOG_DIR", "SUPPORTLAB_NETWORK_TIMEOUT_SECONDS", "SUPPORTLAB_PROBE_TIMEOUT_SECONDS",
    "SUPPORTLAB_ALLOWED_HOSTS", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "PYTHONUTF8",
    "PYTHONUNBUFFERED",
}


@pytest.fixture
def binding(monkeypatch):
    from pathlib import Path

    project = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(project / "tests/live"))
    return importlib.import_module("support_diagnosis_lab")


@pytest.fixture
def lab():
    project = "supportlab-l1d-" + INSTANCE[:12]
    return SimpleNamespace(
        owner=INSTANCE, agent_owner_id=ACCOUNT, project=project,
        environment_id="supportlab-l2-" + INSTANCE,
        queue="supportlab.l1d." + INSTANCE, worker_name="supportlab@l1d-" + INSTANCE,
        hosts={role: project + "-" + role for role in ROLES},
        resources={role: f"{index:064x}" for index, role in enumerate(("network", *ROLES), 1)},
        password="fixture-business-writer-password", probe_password="fixture-readonly-probe-password",
        mcp_token="fixture-readonly-mcp-token", control_token="fixture-private-control-token",
        control_root="operator-private-control-fixture", oracle="fixture-private-oracle",
    )


def test_canonical_account_is_preserved_without_authentication_claim(binding):
    assert binding.validate_agent_owner_id(ACCOUNT) == ACCOUNT


@pytest.mark.parametrize("value", [None, "", "  ", ACCOUNT.upper(), UUID(ACCOUNT).hex,
                                    " " + ACCOUNT, ACCOUNT + " ", 42, UUID(ACCOUNT),
                                    "not-an-account-uuid"])
def test_account_must_be_explicit_canonical_uuid_without_coercion(binding, value):
    with pytest.raises(ValueError):
        binding.validate_agent_owner_id(value)


def test_registration_preserves_instance_and_binds_independent_account_and_all_resources(binding, lab):
    before = deepcopy(vars(lab))
    assert ACCOUNT != str(UUID(lab.owner))
    arguments = binding.build_registration_arguments(lab)
    expected = ["--project", lab.project, "--environment-id", lab.environment_id,
                "--owner-id", ACCOUNT, "--queue", lab.queue, "--worker-name", lab.worker_name,
                "--network-id", lab.resources["network"]]
    for role in ROLES:
        expected.extend(("--" + role + "-id", lab.resources[role]))
    assert arguments == expected
    # The existing host_cli remains responsible for the random physical
    # --instance-id and private --control-root, never the account UUID.
    assert "--instance-id" not in arguments and "--control-root" not in arguments
    assert vars(lab) == before


@pytest.mark.parametrize("helper", ["build_registration_arguments", "diagnosis_mcp_environment"])
@pytest.mark.parametrize("account", [None, "", INSTANCE, "invalid"])
def test_configuration_never_falls_back_to_instance_as_account(binding, lab, helper, account):
    lab.agent_owner_id = account
    before = deepcopy(vars(lab))
    with pytest.raises(ValueError):
        getattr(binding, helper)(lab)
    assert vars(lab) == before


@pytest.mark.parametrize("helper", ["build_registration_arguments", "diagnosis_mcp_environment"])
def test_omitted_account_has_safe_validation_error(binding, lab, helper):
    del lab.agent_owner_id
    with pytest.raises(ValueError):
        getattr(binding, helper)(lab)


@pytest.mark.parametrize("kind", ["missing-role", "extra-role", "short-id", "upper-id", "duplicate-id"])
def test_registration_requires_complete_unique_full_resource_identities(binding, lab, kind):
    if kind == "missing-role":
        del lab.resources["mcp"]
    elif kind == "extra-role":
        lab.resources["unregistered"] = "a" * 64
    elif kind == "short-id":
        lab.resources["worker"] = "a" * 12
    elif kind == "upper-id":
        lab.resources["postgres"] = "A" * 64
    else:
        lab.resources["mcp"] = lab.resources["network"]
    before = deepcopy(vars(lab))
    with pytest.raises(ValueError):
        binding.build_registration_arguments(lab)
    assert vars(lab) == before


def test_mcp_binding_uses_account_and_keeps_physical_scope_unchanged(binding, lab):
    before = deepcopy(vars(lab))
    environment = binding.diagnosis_mcp_environment(lab)
    assert environment.get("SUPPORTLAB_OWNER_ID") == ACCOUNT
    assert environment.get("SUPPORTLAB_ENVIRONMENT_ID") == lab.environment_id
    assert environment.get("SUPPORTLAB_QUEUE") == lab.queue
    assert environment.get("SUPPORTLAB_WORKER_NAME") == lab.worker_name
    assert vars(lab) == before


def test_mcp_environment_has_only_readonly_runtime_configuration(binding, lab):
    environment = binding.diagnosis_mcp_environment(lab)
    assert set(environment) == MCP_ENVIRONMENT_KEYS
    assert all(type(value) is str for value in environment.values())
    serialized = json.dumps(environment, ensure_ascii=False)
    assert lab.password not in serialized and lab.control_token not in serialized
    assert lab.control_root not in serialized and lab.oracle not in serialized
    assert environment["SUPPORTLAB_MCP_TOKEN"] == lab.mcp_token


@pytest.mark.parametrize("field,role,scheme,port,path", [
    ("SUPPORTLAB_API_URL", "api", "http", 8000, "/health"),
    ("SUPPORTLAB_BROKER_PROBE_URL", "redis", "redis", 6379, "/0"),
    ("SUPPORTLAB_DEPENDENCY_URL", "downstream", "http", 8000, "/probe"),
])
def test_mcp_readonly_targets_keep_original_registered_lab_hosts(binding, lab, field, role, scheme, port, path):
    environment = binding.diagnosis_mcp_environment(lab)
    value = environment.get(field)
    assert type(value) is str
    parsed = urlsplit(value)
    assert (parsed.scheme, parsed.hostname, parsed.port, parsed.path) == (scheme, lab.hosts[role], port, path)
    assert parsed.username is None and parsed.password is None
    assert not parsed.query and not parsed.fragment


def test_mcp_database_target_uses_probe_role_and_never_business_writer_credentials(binding, lab):
    environment = binding.diagnosis_mcp_environment(lab)
    value = environment.get("SUPPORTLAB_DATABASE_PROBE_URL")
    assert type(value) is str
    parsed = urlsplit(value)
    assert (parsed.scheme, parsed.hostname, parsed.port, parsed.path) == (
        "postgresql", lab.hosts["postgres"], 5432, "/supportlab",
    )
    assert parsed.username == "supportlab_probe" and parsed.password == lab.probe_password
    assert lab.password not in value and not parsed.query and not parsed.fragment


def test_mcp_budget_and_mount_configuration_match_existing_readonly_lab_contract(binding, lab):
    environment = binding.diagnosis_mcp_environment(lab)
    assert environment.get("SUPPORTLAB_LOG_DIR") == "/app/l1d-logs"
    assert environment.get("SUPPORTLAB_NETWORK_TIMEOUT_SECONDS") == "1"
    assert environment.get("SUPPORTLAB_PROBE_TIMEOUT_SECONDS") == "5"
    assert environment.get("PYTHONPATH") == "/app/src"
    assert environment.get("PYTHONDONTWRITEBYTECODE") == "1"
    assert environment.get("PYTHONUTF8") == environment.get("PYTHONUNBUFFERED") == "1"
    allowed = environment.get("SUPPORTLAB_ALLOWED_HOSTS")
    assert type(allowed) is str
    assert json.loads(allowed) == ["127.0.0.1", "127.0.0.1:*", lab.hosts["mcp"], lab.hosts["mcp"] + ":*"]
