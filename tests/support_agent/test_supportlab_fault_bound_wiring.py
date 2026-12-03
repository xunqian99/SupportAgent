"""F04 CLI routing and deployment isolation, before wiring is implemented."""

import copy
import json
import shutil
import sys
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from support_agent.test_supportlab_delay_binding_host import environment as environment
from techresearch import cli, supportlab_fault_control
from techresearch.support.deployment import validate_clean_deployment
from techresearch.supportlab_fault_control import FaultController
from techresearch.supportlab_manifest import LabControlError

ROOT = Path(__file__).parents[2]
TARGET = "/app/supportlab-delay"
SOURCE = "${SUPPORTLAB_DELAY_DIRECTORY:?prepare an absolute delay directory first}"


@pytest.mark.parametrize("action", ["setup", "verify"])
def test_cli_accepts_fixed_f04_without_opening_models_or_database(monkeypatch, capsys, tmp_path, action):
    called = []

    class Controller:
        def __init__(self, store, journal):
            assert store.root == journal.root == tmp_path

        async def setup(self, identity, scenario, request_id):
            called.append((identity, scenario, request_id))
            return {"scenario": scenario, "action": "setup"}

        async def verify(self, identity, scenario=None):
            called.append((identity, scenario))
            return {"scenario": scenario, "action": "verify"}

    def forbidden(*args, **kwargs):
        raise AssertionError("host F04 commands must not call models or the Agent database")

    instance, request_id = uuid4().hex, str(uuid4())
    arguments = ["agent", "support-lab-host", action, "--instance-id", instance,
                 "--control-root", str(tmp_path), "--scenario", "F04"]
    if action == "setup":
        arguments.extend(["--request-id", request_id])
    monkeypatch.setattr(supportlab_fault_control, "FaultController", Controller)
    monkeypatch.setattr(cli, "settings", forbidden)
    monkeypatch.setattr(cli, "make_sessions", forbidden)
    monkeypatch.setattr(sys, "argv", arguments)
    cli.main()
    assert called == ([(instance, "F04", request_id)] if action == "setup" else [(instance, "F04")])
    assert json.loads(capsys.readouterr().out) == {"scenario": "F04", "action": action}


async def test_unbound_f04_is_refused_before_any_resource_change_or_observation(environment):
    env = environment
    controller = FaultController(env.store, env.journal, inspector=env.inspector)
    before = (env.runtime / "delay.json").read_bytes()
    with pytest.raises(LabControlError) as error:
        await controller.setup(env.manifest.instance_id, "F04", str(uuid4()))
    assert error.value.code == "delay_binding_missing"
    assert env.inspector.calls == [] and env.mounts.calls == []
    assert (env.runtime / "delay.json").read_bytes() == before
    assert not list((env.control / env.manifest.instance_id).glob("journal/*.json"))


def deployment_copy(tmp_path):
    for rel in ("compose.yaml", "Dockerfile", ".env.example", "docs/DEPLOYMENT.md", "lab/compose.yaml"):
        destination = tmp_path / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, destination)
    shutil.copytree(ROOT / "data/support-agent/sample-pack", tmp_path / "data/support-agent/sample-pack")
    path = tmp_path / "lab/compose.yaml"
    lab = yaml.safe_load(path.read_text(encoding="utf-8"))
    downstream = lab["services"]["supportlab-downstream"]
    downstream["environment"].update({"SUPPORTLAB_DELAY_DIR": TARGET,
                                      "SUPPORTLAB_INSTANCE_ID": "${SUPPORTLAB_INSTANCE_ID:?set instance}"})
    selection = {"type": "bind", "source": SOURCE, "target": TARGET,
                 "read_only": True, "bind": {"create_host_path": False}}
    downstream["volumes"] = [item for item in downstream["volumes"]
                              if not isinstance(item, dict) or item.get("target") != TARGET]
    downstream["volumes"].append(selection)
    return path, lab, selection


def test_project_declares_only_a_prepared_readonly_downstream_directory():
    result = validate_clean_deployment(ROOT)
    assert result["supportlab_delay_directory_mount"] is True
    assert result["supportlab_delay_mount_services"] == ["supportlab-downstream"]


@pytest.mark.parametrize("change", ["writable", "single_file", "autocreate", "share_mcp", "share_agent", "missing_env"])
def test_deployment_refuses_unsafe_delay_directory_wiring(tmp_path, change):
    path, lab, selected = deployment_copy(tmp_path)
    if change == "writable":
        selected["read_only"] = False
    elif change == "single_file":
        selected["source"] += "/delay.json"
        selected["target"] += "/delay.json"
    elif change == "autocreate":
        selected["bind"]["create_host_path"] = True
    elif change == "share_mcp":
        lab["services"]["supportlab-mcp"]["volumes"].append(copy.deepcopy(selected))
    elif change == "share_agent":
        agent_path = tmp_path / "compose.yaml"
        agent = yaml.safe_load(agent_path.read_text(encoding="utf-8"))
        agent["services"]["api"]["volumes"].append(copy.deepcopy(selected))
        agent_path.write_text(yaml.safe_dump(agent, allow_unicode=True), encoding="utf-8")
    else:
        lab["services"]["supportlab-downstream"]["environment"].pop("SUPPORTLAB_DELAY_DIR")
    path.write_text(yaml.safe_dump(lab, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ValueError, match="延迟|delay"):
        validate_clean_deployment(tmp_path)
