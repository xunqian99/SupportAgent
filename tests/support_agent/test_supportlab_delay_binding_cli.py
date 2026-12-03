"""Host delay commands route fixed arguments without model or database access."""

import json
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from techresearch import cli, supportlab_delay_host


@pytest.mark.parametrize("action", ["prepare-delay", "bind-delay", "check-delay"])
def test_delay_cli_routes_fixed_operations_without_model_or_database(
    monkeypatch, capsys, tmp_path, action,
):
    instance = uuid4().hex
    runtime = tmp_path / "private-cli-runtime-directory"
    control = tmp_path / "private-cli-control-directory"
    calls = []
    preparation = {
        "schema_version": "supportlab-delay-preparation-v1",
        "instance_id": instance, "delay_ms": 0, "created": True,
    }
    binding = {
        "schema_version": "supportlab-delay-binding-result-v1",
        "action": "bind" if action == "bind-delay" else "check",
        "instance_id": instance, "binding_sha256": "a" * 64,
        "downstream_id": "b" * 64,
        "delay_ms": 5000 if action == "check-delay" else 0,
        "mount_verified": True,
    }

    def prepare(identity, directory, *, control_root):
        calls.append(("prepare", identity, directory, control_root))
        return preparation

    class Manager:
        def __init__(self, store, journal):
            assert store.root == journal.root == control
            calls.append(("manager",))

        async def bind(self, identity, directory):
            calls.append(("bind", identity, directory))
            return binding

        async def verify(self, identity):
            calls.append(("check", identity))
            return binding

    def forbidden(*args, **kwargs):
        raise AssertionError("host delay commands cannot connect to a model or database")

    monkeypatch.setattr(supportlab_delay_host, "prepare_delay_directory", prepare)
    monkeypatch.setattr(supportlab_delay_host, "DelayBindingManager", Manager)
    monkeypatch.setattr(cli, "settings", forbidden)
    monkeypatch.setattr(cli, "make_sessions", forbidden)
    monkeypatch.setattr(cli, "Bailian", forbidden)
    arguments = [
        "agent", "support-lab-host", action, "--instance-id", instance,
        "--control-root", str(control),
    ]
    if action != "check-delay":
        arguments.extend(["--delay-directory", str(runtime)])
    monkeypatch.setattr(sys, "argv", arguments)
    cli.main()
    if action == "prepare-delay":
        assert calls == [("prepare", instance, runtime, control)]
        expected = preparation
    elif action == "bind-delay":
        assert calls == [("manager",), ("bind", instance, runtime)]
        expected = binding
    else:
        assert calls == [("manager",), ("check", instance)]
        expected = binding
    captured = capsys.readouterr()
    assert captured.err == "" and json.loads(captured.out) == expected
    assert "private-cli" not in captured.out
    assert not control.exists() and not runtime.exists()


def test_prepare_cli_preserves_the_existing_default_control_root(monkeypatch, capsys, tmp_path):
    instance, runtime = uuid4().hex, tmp_path / "runtime"
    calls = []

    def prepare(identity, directory, *, control_root):
        calls.append((identity, directory, control_root))
        return {
            "schema_version": "supportlab-delay-preparation-v1",
            "instance_id": identity, "delay_ms": 0, "created": True,
        }

    def forbidden(*args, **kwargs):
        raise AssertionError("preparation must not construct a binding manager or access providers")

    monkeypatch.setattr(supportlab_delay_host, "prepare_delay_directory", prepare)
    monkeypatch.setattr(supportlab_delay_host, "DelayBindingManager", forbidden)
    monkeypatch.setattr(cli, "settings", forbidden)
    monkeypatch.setattr(cli, "make_sessions", forbidden)
    monkeypatch.setattr(sys, "argv", [
        "agent", "support-lab-host", "prepare-delay", "--instance-id", instance,
        "--delay-directory", str(runtime),
    ])
    cli.main()
    assert calls == [(instance, runtime, Path("data/supportlab/control"))]
    assert json.loads(capsys.readouterr().out)["created"] is True
    assert not runtime.exists()


@pytest.mark.parametrize(
    "arguments",
    [
        ["prepare-delay"],
        ["bind-delay"],
        ["check-delay", "--scenario", "F04"],
        ["bind-delay", "--delay-directory", "unused", "--request-id", str(uuid4())],
        ["check-delay", "--role", "downstream"],
    ],
)
def test_delay_cli_rejects_missing_directory_or_unrelated_control_arguments(
    monkeypatch, capsys, arguments,
):
    def forbidden(*args, **kwargs):
        raise AssertionError("invalid CLI input must fail before host execution")

    monkeypatch.setattr(supportlab_delay_host, "prepare_delay_directory", forbidden)
    monkeypatch.setattr(supportlab_delay_host, "DelayBindingManager", forbidden)
    monkeypatch.setattr(cli, "settings", forbidden)
    monkeypatch.setattr(cli, "make_sessions", forbidden)
    monkeypatch.setattr(sys, "argv", [
        "agent", "support-lab-host", *arguments, "--instance-id", uuid4().hex,
    ])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert capsys.readouterr().out == ""
