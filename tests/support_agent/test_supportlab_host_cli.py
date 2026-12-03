"""CLI parsing reaches host-only registration/check without model or database."""

import json
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

from techresearch import cli, supportlab_host
from techresearch.supportlab_manifest import LabControlError


def test_host_check_parses_identity_and_prints_only_public_observation(monkeypatch, capsys, tmp_path):
    instance = uuid4().hex
    calls = []

    async def check(**kwargs):
        calls.append(kwargs)
        return {"schema_version": "supportlab-control-inspection-v1", "instance_id": instance, "resources": {}}

    def forbidden(*args, **kwargs):
        raise AssertionError("host check must not use model/database settings")

    monkeypatch.setattr(supportlab_host, "check_lab", check)
    monkeypatch.setattr(cli, "settings", forbidden)
    monkeypatch.setattr(cli, "make_sessions", forbidden)
    monkeypatch.setattr(sys, "argv", ["agent", "support-lab-host", "check", "--instance-id", instance,
                                     "--control-root", str(tmp_path)])
    cli.main()
    assert calls[0]["instance_id"] == instance and calls[0]["store"].root == tmp_path
    assert json.loads(capsys.readouterr().out)["instance_id"] == instance


def test_host_registration_requires_and_passes_exact_seven_resource_ids(monkeypatch, capsys, tmp_path):
    instance, owner = uuid4().hex, str(uuid4())
    ids = {role: format(i, "064x") for i, role in enumerate(("api", "mcp", "worker", "redis", "postgres", "downstream"), 1)}
    calls = []

    async def register(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(model_dump=lambda **options: {"instance_id": instance})

    args = ["agent", "support-lab-host", "register", "--control-root", str(tmp_path), "--instance-id", instance,
            "--project", "supportlab-cli", "--environment-id", "supportlab", "--owner-id", owner,
            "--queue", "supportlab.tasks", "--worker-name", "supportlab@worker", "--network-id", "f" * 64]
    for role, container in ids.items():
        args.extend(["--" + role + "-id", container])
    monkeypatch.setattr(supportlab_host, "register_lab", register)
    monkeypatch.setattr(sys, "argv", args)
    cli.main()
    assert calls[0]["container_ids"] == ids and calls[0]["network_id"] == "f" * 64
    assert calls[0]["owner_id"] == owner and calls[0]["store"].root == tmp_path
    assert json.loads(capsys.readouterr().out) == {"instance_id": instance}


@pytest.mark.parametrize("command", ["setup", "reset", "stop", "exec"])
def test_host_cli_rejects_unscoped_or_unsupported_mutations(monkeypatch, command):
    monkeypatch.setattr(sys, "argv", ["agent", "support-lab-host", command, "--instance-id", uuid4().hex])
    with pytest.raises(SystemExit) as failure:
        cli.main()
    assert failure.value.code == 2


def test_host_failure_prints_safe_error_and_exits_two(monkeypatch, capsys):
    async def fail(**kwargs):
        raise LabControlError("identity_mismatch")

    monkeypatch.setattr(supportlab_host, "check_lab", fail)
    monkeypatch.setattr(sys, "argv", ["agent", "support-lab-host", "check", "--instance-id", uuid4().hex])
    with pytest.raises(SystemExit) as failure:
        cli.main()
    captured = capsys.readouterr()
    assert failure.value.code == 2 and captured.err and not captured.out
    assert "Traceback" not in captured.err


def test_host_check_uses_platform_default_loop_for_windows_subprocess(monkeypatch, tmp_path):
    observed = []

    async def check(**kwargs):
        import asyncio
        observed.append(type(asyncio.get_running_loop()).__name__)
        return {}

    monkeypatch.setattr(supportlab_host, "check_lab", check)
    monkeypatch.setattr(sys, "argv", ["agent", "support-lab-host", "check", "--instance-id", uuid4().hex,
                                     "--control-root", str(tmp_path)])
    cli.main()
    if sys.platform == "win32":
        assert observed == ["ProactorEventLoop"]
    else:
        assert len(observed) == 1
