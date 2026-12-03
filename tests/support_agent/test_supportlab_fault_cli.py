"""Finite host fault commands require explicit scenario and stable identity."""

import json
import sys
from uuid import uuid4

import pytest

from techresearch import cli, supportlab_fault_control


@pytest.mark.parametrize("action", ["setup", "verify", "reset"])
def test_cli_routes_fault_actions_without_model_or_pg(monkeypatch, capsys, tmp_path, action):
    instance, request = uuid4().hex, str(uuid4())
    called = []

    class Controller:
        def __init__(self, store, journal):
            assert store.root == journal.root == tmp_path

        async def setup(self, identity, scenario, request_id):
            called.append(("setup", identity, scenario, request_id))
            return {"phase": "faulted"}

        async def verify(self, identity, scenario=None):
            called.append(("verify", identity, scenario))
            return {"phase": "idle", "target_state_met": False}

        async def reset(self, identity, request_id):
            called.append(("reset", identity, request_id))
            return {"phase": "idle"}

    def forbidden(*args, **kwargs):
        raise AssertionError("host command cannot connect to model/PG")

    monkeypatch.setattr(supportlab_fault_control, "FaultController", Controller)
    monkeypatch.setattr(cli, "settings", forbidden)
    monkeypatch.setattr(cli, "make_sessions", forbidden)
    args = [
        "agent",
        "support-lab-host",
        action,
        "--instance-id",
        instance,
        "--control-root",
        str(tmp_path),
    ]
    if action == "setup":
        args.extend(["--scenario", "F02", "--request-id", request])
    elif action == "reset":
        args.extend(["--request-id", request])
    monkeypatch.setattr(sys, "argv", args)
    cli.main()
    expected = (
        ("setup", instance, "F02", request)
        if action == "setup"
        else ("reset", instance, request)
        if action == "reset"
        else ("verify", instance, None)
    )
    assert called == [expected]
    result = json.loads(capsys.readouterr().out)
    if action == "verify":
        assert result["target_state_met"] is False


@pytest.mark.parametrize(
    "arguments",
    [
        ["setup", "--scenario", "F01"],
        ["setup", "--request-id", "not-a-uuid"],
        ["reset"],
        ["setup", "--scenario", "F04", "--request-id", "not-a-uuid"],
        ["stop", "--role", "postgres"],
        ["exec", "--command", "anything"],
    ],
)
def test_cli_rejects_missing_request_or_free_commands_before_execution(monkeypatch, arguments):
    monkeypatch.setattr(
        sys, "argv", ["agent", "support-lab-host", *arguments, "--instance-id", uuid4().hex]
    )
    with pytest.raises(SystemExit) as failure:
        cli.main()
    assert failure.value.code == 2
