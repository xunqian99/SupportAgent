"""L4d index CLI routing; suppliers and storage are explicit injected fixtures."""

import json
import sys
from copy import deepcopy
from types import ModuleType, SimpleNamespace

import pytest

from techresearch import cli

VERSION_IDS = [
    "11111111-1111-4111-8111-111111111111",
    "22222222-2222-4222-8222-222222222222",
]
PROFILE = {
    "model": "fixture-actual-provider-model",
    "dimensions": 1024,
    "profile_version": "fixture-adapter-profile-v7",
}


@pytest.fixture
def command(tmp_path, monkeypatch):
    calls = []
    sessions = object()
    config = SimpleNamespace(
        dashscope_api_key="fixture-request-credential",
        embedding_model=PROFILE["model"],
        embedding_dimensions=PROFILE["dimensions"],
    )
    output, data_root = tmp_path / "new-index.json", tmp_path / "support-data"
    record = {
        "schema_version": "support-retrieval-index-build-v1",
        "owner_id": "fixture-owner",
        "version_ids": list(VERSION_IDS),
        "embedding_profile": deepcopy(PROFILE),
        "versions": [{"version_id": version_id, "status": "ready"} for version_id in VERSION_IDS],
        "status": "completed",
        "index_snapshot": {
            "schema_version": "support-retrieval-index-snapshot-v1",
            "fingerprint": "f" * 64,
        },
    }
    state = SimpleNamespace(record=record, failure=False, written=None)
    provider = SimpleNamespace(
        embedding_profile=deepcopy(PROFILE),
        calls=[{
            "kind": "embedding", "model": PROFILE["model"], "input_count": 2,
            "dimensions": 1024, "response_valid": True, "usage": {"total_tokens": 10},
        }],
    )
    module = ModuleType("techresearch.support.indexing")

    class IndexBuildError(ValueError):
        def __init__(self, message, *, record=None):
            super().__init__(message)
            self.record = deepcopy(record)

    class Service:
        def __init__(self, selected, root, *, profile):
            assert selected is sessions and root == data_root
            assert profile == provider.embedding_profile
            calls.append(("service", deepcopy(profile)))

        async def index_versions(self, owner_id, version_ids, selected_provider):
            assert owner_id == "fixture-owner" and selected_provider is provider
            assert sorted(version_ids) == VERSION_IDS and len(version_ids) == 2
            calls.append(("index", owner_id, list(version_ids)))
            if state.failure:
                raise IndexBuildError("fixture-private-provider-error-and-credential", record=state.record)
            return deepcopy(state.record)

    def write(value, path):
        calls.append(("write",))
        state.written = deepcopy(value)
        with path.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(value, ensure_ascii=False))
        return path

    module.IndexBuildError = IndexBuildError
    module.SupportCorpusIndexService = Service
    module.write_index_build_record = write
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(cli, "settings", lambda: calls.append(("config",)) or config)
    monkeypatch.setattr(cli, "make_sessions", lambda selected: calls.append(("database",)) or sessions)
    monkeypatch.setattr(cli, "owner", lambda selected, name: calls.append(("owner", name)) or "fixture-owner")

    def create_provider(selected):
        assert selected is config
        calls.append(("provider",))
        return provider

    monkeypatch.setattr(cli, "Bailian", create_provider)
    for name in ("WebTools", "Library", "write_json", "experiment_config"):
        monkeypatch.setattr(cli, name, lambda *args, **kwargs: pytest.fail("Index CLI used web/legacy/overwriting path"))

    def invoke(*, version_ids=None, omit=None):
        arguments = {
            "username": ["researcher"],
            "data-root": [str(data_root)],
            "version-id": list(reversed(VERSION_IDS)) if version_ids is None else version_ids,
            "output": [str(output)],
        }
        argv = ["support-agent", "support-index-corpus"]
        for name, values in arguments.items():
            if name != omit:
                for value in values:
                    argv.extend(["--" + name, value])
        monkeypatch.setattr(sys, "argv", argv)
        cli.main()

    return SimpleNamespace(
        invoke=invoke, calls=calls, output=output, data_root=data_root,
        module=module, config=config, provider=provider, state=state,
    )


def test_index_cli_routes_explicit_versions_using_actual_provider_profile(command, capsys):
    command.invoke()
    names = [row[0] for row in command.calls]
    assert {"config", "database", "owner", "provider", "service", "index", "write"} <= set(names)
    assert names.index("config") < names.index("index") < names.index("write")
    assert ("owner", "researcher") in command.calls
    assert next(row for row in command.calls if row[0] == "service")[1] == PROFILE
    saved = json.loads(command.output.read_text(encoding="utf-8"))
    assert saved["schema_version"] == "support-retrieval-index-build-v1"
    assert saved["version_ids"] == VERSION_IDS and saved["embedding_profile"] == PROFILE
    assert saved["index_snapshot"] == command.state.record["index_snapshot"]
    assert saved["adapter_calls"] == command.provider.calls
    assert json.loads(capsys.readouterr().out)["status"] == "completed"


def test_index_cli_rejects_duplicate_versions_before_configuration(command, capsys):
    with pytest.raises(SystemExit) as caught:
        command.invoke(version_ids=[VERSION_IDS[0], VERSION_IDS[0]])
    assert caught.value.code == 2
    assert not any(row[0] in {"config", "database", "provider", "index"} for row in command.calls)
    assert not command.output.exists()
    assert capsys.readouterr().err


def test_index_cli_preserves_existing_output_before_configuration(command):
    command.output.write_bytes(b"existing-index-record")
    with pytest.raises(SystemExit) as caught:
        command.invoke()
    assert caught.value.code == 2
    assert command.output.read_bytes() == b"existing-index-record"
    assert not any(row[0] in {"config", "database", "provider", "index"} for row in command.calls)


def test_index_cli_missing_key_does_not_construct_provider_or_access_database(command, capsys):
    command.config.dashscope_api_key = ""
    with pytest.raises(SystemExit) as caught:
        command.invoke()
    assert caught.value.code == 2
    assert ("config",) in command.calls
    assert not any(row[0] in {"database", "provider", "index", "write"} for row in command.calls)
    assert not command.output.exists()
    assert "DASHSCOPE_API_KEY" in capsys.readouterr().err


def test_index_cli_saves_failure_and_not_run_record_then_exits_two(command, capsys):
    command.state.failure = True
    command.state.record.update(status="failed", error_code="index_version_failed")
    command.state.record.pop("index_snapshot")
    command.state.record["versions"] = [
        {"version_id": VERSION_IDS[0], "status": "failed"},
        {"version_id": VERSION_IDS[1], "status": "not_run"},
    ]
    with pytest.raises(SystemExit) as caught:
        command.invoke()
    assert caught.value.code == 2
    assert any(row[0] == "index" for row in command.calls)
    saved = json.loads(command.output.read_text(encoding="utf-8"))
    assert saved["status"] == "failed" and saved["error_code"] == "index_version_failed"
    assert saved["versions"] == command.state.record["versions"]
    assert saved["adapter_calls"] == command.provider.calls
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "failed"
    assert "fixture-private-provider-error-and-credential" not in captured.out + captured.err + command.output.read_text()


def test_index_cli_output_io_failure_is_safe(command, monkeypatch, capsys):
    def failed_write(*args):
        raise OSError("fixture-private-file-path-and-credential")

    monkeypatch.setattr(command.module, "write_index_build_record", failed_write)
    with pytest.raises(SystemExit) as caught:
        command.invoke()
    assert caught.value.code == 2
    assert any(row[0] == "index" for row in command.calls)
    assert not command.output.exists()
    error = capsys.readouterr().err
    assert "写出失败" in error and "fixture-private" not in error


def test_index_cli_publication_race_keeps_the_other_complete_record(command, monkeypatch, capsys):
    def raced_write(*args):
        command.output.write_bytes(b"another-complete-index-record")
        raise FileExistsError("fixture-private-file-path-and-credential")

    monkeypatch.setattr(command.module, "write_index_build_record", raced_write)
    with pytest.raises(SystemExit) as caught:
        command.invoke()
    assert caught.value.code == 2
    assert command.output.read_bytes() == b"another-complete-index-record"
    assert "fixture-private" not in capsys.readouterr().err


@pytest.mark.parametrize("missing", ["username", "data-root", "version-id", "output"])
def test_index_cli_requires_explicit_scope_versions_and_destination(command, capsys, missing):
    with pytest.raises(SystemExit) as caught:
        command.invoke(omit=missing)
    assert caught.value.code == 2
    assert command.calls == []
    assert "--" + missing in capsys.readouterr().err
