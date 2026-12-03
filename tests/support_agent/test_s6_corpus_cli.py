"""A4 current-product corpus commands; unit transport is deliberately injected."""

import json
import sys
from types import ModuleType, SimpleNamespace

import pytest

from techresearch import cli


@pytest.fixture
def command(tmp_path, monkeypatch):
    calls = []
    sessions = object()
    manifest = tmp_path / "sources.json"
    record = tmp_path / "import.json"
    dataset = tmp_path / "cases.jsonl"
    manifest.write_text('{"schema_version":"input-manifest"}', encoding="utf-8")
    record.write_text('{"schema_version":"input-record"}', encoding="utf-8")
    case = {"id": "q1", "family": "queues", "split": "dev", "category": "doc_qa",
            "question": "应监听哪个队列？", "required_points": ["核对队列"],
            "reference_sources": ["celery-workers"], "expected_chunk_ids": [],
            "human_reviewed": False, "reviewer": None, "reviewed_at": None}
    dataset.write_text(json.dumps(case, ensure_ascii=False) + "\n", encoding="utf-8")
    output = tmp_path / "new-output"
    state = {"status": "completed", "sources": [{"status": "ready"}], "fingerprint": "new-record"}
    monkeypatch.setattr(cli, "settings", lambda: SimpleNamespace(dashscope_api_key=""))
    monkeypatch.setattr(cli, "make_sessions", lambda config: calls.append(("database",)) or sessions)
    monkeypatch.setattr(cli, "owner", lambda selected, username: calls.append(("owner", username)) or "user")
    monkeypatch.setattr(cli, "WebTools", lambda config: "safe-web")
    for name in ("Library", "Bailian", "experiment_config", "write_json"):
        monkeypatch.setattr(cli, name, lambda *a, **k: pytest.fail("Used legacy/model/overwriting entry"))
    module = ModuleType("techresearch.support.corpus_import")

    def validate(value):
        calls.append(("validate", value))
        if value.get("invalid"):
            raise ValueError("来源清单无效")
        return value

    class Importer:
        def __init__(self, selected, root, web, **kwargs):
            assert selected is sessions and web == "safe-web"
            calls.append(("importer", str(root)))

        async def import_manifest(self, owner_id, value):
            calls.append(("import", owner_id, value))
            return state

    def save(value, path):
        calls.append(("write_import", value, str(path)))
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    module.validate_corpus_manifest = validate
    module.SupportCorpusImporter = Importer
    module.write_import_record = save
    monkeypatch.setitem(sys.modules, module.__name__, module)
    binding = ModuleType("techresearch.support.candidate_binding")

    class Binder:
        def __init__(self, selected, root):
            assert selected is sessions
            calls.append(("binder", str(root)))

        def build_packet(self, owner_id, imported, cases, *, category=None):
            calls.append(("bind", owner_id, imported, cases, category))
            return {"status": "unreviewed", "cases": cases,
                    "snapshot": {"fingerprint": "snapshot"},
                    "selection": {"category": category, "input_case_ids": ["q1"],
                                  "selected_case_ids": ["q1"], "excluded_case_ids": []}}

    binding.SupportCandidateBindingService = Binder
    binding.validate_import_record = lambda value: value
    monkeypatch.setitem(sys.modules, binding.__name__, binding)
    from techresearch.support import review

    monkeypatch.setattr(review, "write_review_packet",
        lambda packet, path: calls.append(("write_packet", packet, str(path))) or path)

    def invoke(kind="import", *extra):
        args = ["support-agent", "support-import-corpus" if kind == "import" else "support-bind-candidates",
                "--username", "researcher", "--data-root", str(tmp_path / "data"), "--output", str(output)]
        args += ["--manifest", str(manifest)] if kind == "import" else ["--import-record", str(record), "--dataset", str(dataset)]
        monkeypatch.setattr(sys, "argv", [*args, *extra])
        cli.main()

    return SimpleNamespace(invoke=invoke, calls=calls, manifest=manifest, record=record, dataset=dataset,
                           output=output, state=state, module=module)


def test_import_cli_validates_before_database_and_routes_to_current_ingestion(command, capsys):
    command.invoke()
    names = [row[0] for row in command.calls]
    assert names.index("validate") < names.index("database") < names.index("import")
    assert ("owner", "researcher") in command.calls
    assert json.loads(command.output.read_text())["status"] == "completed"
    assert json.loads(capsys.readouterr().out)["status"] == "completed"


@pytest.mark.parametrize("status", ["partial", "failed"])
def test_partial_or_failed_cli_saves_record_but_returns_failure(command, capsys, status):
    command.state["status"] = status
    with pytest.raises(SystemExit) as exc:
        command.invoke()
    assert exc.value.code == 2
    assert json.loads(command.output.read_text())["status"] == status
    assert json.loads(capsys.readouterr().out)["status"] == status


@pytest.mark.parametrize("value", ["broken-json", "[]", "null", '{"invalid":true}'])
def test_bad_manifest_stops_before_database_fetch_or_output(command, capsys, value):
    command.manifest.write_text(value, encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        command.invoke()
    assert exc.value.code == 2
    assert "database" not in [row[0] for row in command.calls]
    assert not command.output.exists()
    assert capsys.readouterr().err


def test_existing_import_output_stops_before_network_or_database(command):
    command.output.write_bytes(b"keep-existing")
    with pytest.raises(SystemExit) as exc:
        command.invoke()
    assert exc.value.code == 2
    assert "database" not in [row[0] for row in command.calls]
    assert command.output.read_bytes() == b"keep-existing"


@pytest.mark.parametrize("kind", ["import", "bind"])
def test_corpus_cli_reports_input_io_safely_before_database(command, monkeypatch, capsys, kind):
    selected = command.manifest if kind == "import" else command.record
    selected.unlink()
    with pytest.raises(SystemExit) as exc:
        command.invoke(kind)
    assert exc.value.code == 2
    assert not any(row[0] == "database" for row in command.calls)
    err = capsys.readouterr().err
    assert "读取" in err and str(selected) not in err


def test_bind_cli_keeps_explicit_scope_and_no_review_signature(command, capsys):
    command.invoke("bind", "--category", "doc_qa")
    bound = next(row for row in command.calls if row[0] == "bind")
    assert bound[1] == "user" and bound[2] == {"schema_version": "input-record"}
    assert bound[3][0]["human_reviewed"] is False and bound[4] == "doc_qa"
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "unreviewed" and result["cases"] == 1
    assert result["selection"]["category"] == "doc_qa"


def test_bind_cli_defaults_to_all_cases(command):
    command.invoke("bind")
    assert next(row for row in command.calls if row[0] == "bind")[4] is None


@pytest.mark.parametrize("target", ["record", "dataset"])
def test_invalid_binding_inputs_stop_before_database(command, target):
    getattr(command, target).write_text("broken-json", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        command.invoke("bind")
    assert exc.value.code == 2
    assert not any(row[0] == "database" for row in command.calls)


def test_import_cli_reports_output_io_safely(command, monkeypatch, capsys):
    def unavailable(*args):
        raise OSError("private-path-credential")

    monkeypatch.setattr(command.module, "write_import_record", unavailable)
    with pytest.raises(SystemExit) as exc:
        command.invoke()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "写出失败" in err and "private-path" not in err


def test_both_corpus_commands_require_explicit_identity_storage_and_outputs(monkeypatch):
    monkeypatch.setattr(cli, "settings", lambda: pytest.fail("Bad arguments reached database"))
    for name in ("support-import-corpus", "support-bind-candidates"):
        monkeypatch.setattr(sys, "argv", ["support-agent", name])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 2


def test_binding_dataset_decode_failure_is_safe_and_precedes_database(command, capsys):
    command.dataset.write_bytes(b"\xff\xfe")
    with pytest.raises(SystemExit) as exc:
        command.invoke("bind")
    assert exc.value.code == 2
    assert not any(row[0] == "database" for row in command.calls)
    assert "读取" in capsys.readouterr().err


def test_current_corpus_commands_run_real_ingestion_and_binding_without_models(
    session_factory, users, support_worker_sizing_counter, tmp_path, monkeypatch, capsys,
):
    from techresearch.storage import User

    class Web:
        async def fetch(self, url):
            assert url == "https://docs.celeryq.dev/en/v5.5.3/userguide/workers.html"
            return "# 队列\n\nworker监听登记队列。\n".encode(), "text/markdown"

    monkeypatch.setattr(cli, "make_sessions", lambda config: session_factory)
    monkeypatch.setattr(cli, "WebTools", lambda config: Web())
    monkeypatch.setattr(cli, "Bailian", lambda *a, **k: pytest.fail("Corpus preparation called model"))
    with session_factory() as session:
        username = session.get(User, users[0]).username
    manifest = tmp_path / "real-manifest.json"
    manifest.write_text(json.dumps({"schema_version": "support-agent.source-manifest.v1", "source_count": 1,
        "sources": [{"source_id": "celery-workers", "url": "https://docs.celeryq.dev/en/v5.5.3/userguide/workers.html",
                     "component": "Celery", "version": "5.5.3", "license_or_attribution": "BSD-3-Clause"}]}), encoding="utf-8")
    record = tmp_path / "real-record.json"
    root = tmp_path / "sources"
    monkeypatch.setattr(sys, "argv", ["support-agent", "support-import-corpus", "--username", username,
        "--manifest", str(manifest), "--data-root", str(root), "--output", str(record)])
    cli.main()
    assert json.loads(capsys.readouterr().out)["status"] == "completed"
    imported = json.loads(record.read_text(encoding="utf-8"))
    assert imported["sources"][0]["index_status"] == "keyword_ready"
    dataset = tmp_path / "cases.jsonl"
    case = {"id": "q1", "family": "queues", "split": "dev", "category": "doc_qa", "question": "worker监听哪里？",
            "required_points": ["队列配置"], "reference_sources": ["celery-workers"], "expected_chunk_ids": [],
            "human_reviewed": False, "reviewer": None, "reviewed_at": None}
    dataset.write_text(json.dumps(case, ensure_ascii=False) + "\n", encoding="utf-8")
    output = tmp_path / "bound-review"
    monkeypatch.setattr(sys, "argv", ["support-agent", "support-bind-candidates", "--username", username,
        "--import-record", str(record), "--dataset", str(dataset), "--data-root", str(root), "--output", str(output)])
    cli.main()
    assert json.loads(capsys.readouterr().out)["status"] == "unreviewed"
    exported = json.loads((output / "cases.jsonl").read_text(encoding="utf-8"))
    assert exported["reference_sources"] == [imported["sources"][0]["source_id"]]
    assert exported["gold_bindings"] == [] and exported["human_reviewed"] is False
