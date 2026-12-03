"""L4c command routing and full file preflight precede account/database reads."""

import json
import sys
from types import ModuleType, SimpleNamespace

import pytest

from techresearch import cli


@pytest.fixture
def command(tmp_path, monkeypatch):
    calls, sessions, prepared = [], object(), object()
    manifest = tmp_path / "manuals.json"
    manifest.write_text('{"schema_version":"fixture-local"}', encoding="utf-8")
    output = tmp_path / "import-record.json"
    roots = {name: tmp_path / name for name in ("manual-root", "code-root", "data-root")}
    state = {"status": "completed", "sources": [{"status": "ready"}], "fingerprint": "fixture-fingerprint"}
    module = ModuleType("techresearch.support.local_corpus")

    def prepare(value, manual_root, code_root):
        calls.append(("prepare", value, manual_root, code_root))
        assert manual_root == roots["manual-root"] and code_root == roots["code-root"]
        if value.get("invalid"):
            raise ValueError("本地文件或清单无效")
        return prepared

    class Importer:
        def __init__(self, selected, data_root, manual_root, code_root, **kwargs):
            assert selected is sessions and data_root == roots["data-root"]
            assert manual_root == roots["manual-root"] and code_root == roots["code-root"]
            calls.append(("importer",))

        def import_prepared(self, owner_id, value):
            assert owner_id == "owner" and value is prepared
            calls.append(("import_prepared",))
            return state

        def import_manifest(self, *args):
            pytest.fail("CLI reread files after database access")

    def write(value, path):
        calls.append(("write",))
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    module.prepare_local_manifest = prepare
    module.SupportLocalCorpusImporter = Importer
    module.write_local_import_record = write
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(cli, "settings", lambda: calls.append(("config",)) or object())
    monkeypatch.setattr(cli, "make_sessions", lambda config: calls.append(("database",)) or sessions)
    monkeypatch.setattr(cli, "owner", lambda selected, name: calls.append(("owner", name)) or "owner")
    for name in ("Bailian", "WebTools", "Library", "write_json"):
        monkeypatch.setattr(cli, name, lambda *args, **kwargs: pytest.fail("Manual import used model/web/legacy writer"))

    def invoke(*extra):
        args = ["support-agent", "support-import-manuals", "--username", "researcher",
                "--manifest", str(manifest), "--output", str(output)]
        for name, path in roots.items():
            args.extend(["--" + name, str(path)])
        monkeypatch.setattr(sys, "argv", [*args, *extra])
        cli.main()

    return SimpleNamespace(invoke=invoke, manifest=manifest, output=output, calls=calls,
                           state=state, module=module)


def test_manual_cli_routes_valid_input_after_full_file_preflight(command, capsys):
    command.invoke()
    names = [c[0] for c in command.calls]
    assert names.index("prepare") < names.index("config") < names.index("database") < names.index("import_prepared")
    assert ("owner", "researcher") in command.calls
    assert json.loads(command.output.read_text())["status"] == "completed"
    assert json.loads(capsys.readouterr().out)["sources"] == 1


@pytest.mark.parametrize("state", ["partial", "failed"])
def test_manual_cli_writes_failure_record_and_exits_two(command, capsys, state):
    command.state["status"] = state
    with pytest.raises(SystemExit) as error:
        command.invoke()
    assert error.value.code == 2
    assert json.loads(command.output.read_text())["status"] == state
    assert json.loads(capsys.readouterr().out)["status"] == state


@pytest.mark.parametrize("raw", ["broken-json", "[]", "null", '{"invalid":true}'])
def test_manual_cli_bad_request_cannot_reach_configuration_or_database(command, capsys, raw):
    command.manifest.write_text(raw, encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        command.invoke()
    assert error.value.code == 2
    assert not any(c[0] in {"config", "database", "owner", "import_prepared"} for c in command.calls)
    assert not command.output.exists()
    assert capsys.readouterr().err


def test_manual_cli_late_file_failure_precedes_database(command, monkeypatch, capsys):
    def invalid_last_file(*args):
        command.calls.append(("failed_last_file",))
        raise ValueError("本地文件hash不匹配")

    monkeypatch.setattr(command.module, "prepare_local_manifest", invalid_last_file)
    with pytest.raises(SystemExit) as error:
        command.invoke()
    assert error.value.code == 2
    assert ("failed_last_file",) in command.calls
    assert not any(c[0] == "database" for c in command.calls)
    assert not command.output.exists()
    assert "hash" in capsys.readouterr().err


def test_manual_cli_preserves_existing_record_and_avoids_database(command):
    command.output.write_bytes(b"keep-existing-record")
    with pytest.raises(SystemExit) as error:
        command.invoke()
    assert error.value.code == 2
    assert command.output.read_bytes() == b"keep-existing-record"
    assert not any(c[0] == "database" for c in command.calls)


def test_manual_cli_missing_manifest_is_safe(command, capsys):
    command.manifest.unlink()
    with pytest.raises(SystemExit) as error:
        command.invoke()
    assert error.value.code == 2
    assert not any(c[0] == "database" for c in command.calls)
    assert str(command.manifest) not in capsys.readouterr().err


def test_manual_cli_record_io_error_has_safe_message(command, monkeypatch, capsys):
    def failed(*args):
        raise OSError("private-path-and-credential")

    monkeypatch.setattr(command.module, "write_local_import_record", failed)
    with pytest.raises(SystemExit) as error:
        command.invoke()
    assert error.value.code == 2
    assert any(c[0] == "import_prepared" for c in command.calls)
    err = capsys.readouterr().err
    assert "写出失败" in err and "private-path" not in err


def test_manual_command_requires_every_explicit_scope_and_path(monkeypatch):
    monkeypatch.setattr(cli, "settings", lambda: pytest.fail("Missing arguments reached config"))
    monkeypatch.setattr(sys, "argv", ["support-agent", "support-import-manuals"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
