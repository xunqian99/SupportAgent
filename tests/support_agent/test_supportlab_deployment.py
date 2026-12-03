"""L2 deployment topology and read-only capabilities, without starting Docker."""

from pathlib import Path

import yaml


def services():
    return yaml.safe_load(Path("lab/compose.yaml").read_text(encoding="utf-8"))["services"]


def test_api_and_mcp_start_distinct_real_factories():
    data = services()
    assert "techresearch.supportlab_api:create_api_app" in data["supportlab-api"]["command"]
    assert "techresearch.supportlab_app:create_mcp_app" in data["supportlab-mcp"]["command"]
    assert "--factory" in data["supportlab-mcp"]["command"]
    assert "techresearch.supportlab_downstream:create_downstream_app" in data["supportlab-downstream"]["command"]


def test_mcp_has_only_probe_credentials_and_readonly_logs():
    data = services()
    env = data["supportlab-mcp"]["environment"]
    assert {"SUPPORTLAB_MCP_TOKEN", "SUPPORTLAB_DATABASE_PROBE_URL", "SUPPORTLAB_BROKER_PROBE_URL"} <= env.keys()
    assert not {"SUPPORTLAB_DATABASE_URL", "SUPPORTLAB_CONTROL_TOKEN", "DASHSCOPE_API_KEY", "DATABASE_URL"} & env.keys()
    assert "supportlab_probe" in env["SUPPORTLAB_DATABASE_PROBE_URL"]
    mounts = data["supportlab-mcp"]["volumes"]
    assert mounts and all(value.endswith(":ro") for value in mounts)
    assert not any("docker.sock" in value or ".env" in value or "../" in value for value in mounts)


def test_explicit_bootstrap_precedes_business_services_and_mcp():
    data = services()
    bootstrap = data["supportlab-bootstrap"]
    assert bootstrap["command"] == ["python", "-m", "techresearch.supportlab_bootstrap"]
    for name in ("supportlab-api", "supportlab-worker", "supportlab-mcp"):
        assert data[name]["depends_on"]["supportlab-bootstrap"]["condition"] == "service_completed_successfully"


def test_business_worker_has_its_own_runtime_and_internal_data_services():
    data = services()
    env = data["supportlab-worker"]["environment"]
    assert {"SUPPORTLAB_DATABASE_URL", "SUPPORTLAB_BROKER_URL", "SUPPORTLAB_DOWNSTREAM_URL"} <= env.keys()
    assert env["SUPPORTLAB_QUEUE"] == data["supportlab-mcp"]["environment"]["SUPPORTLAB_QUEUE"]
    assert env["SUPPORTLAB_WORKER_NAME"] == data["supportlab-mcp"]["environment"]["SUPPORTLAB_WORKER_NAME"]
    assert "ports" not in data["supportlab-postgres"] and "ports" not in data["supportlab-redis"]
    assert all("SUPPORTLAB_CONTROL_TOKEN" not in service.get("environment", {}) for service in data.values())
