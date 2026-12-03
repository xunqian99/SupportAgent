"""The review CLI routes to current Support services, without model credentials."""

import json
import sys
from types import ModuleType, SimpleNamespace

import pytest

from techresearch import cli


def candidate():
    return {"id": "q1", "family": "worker-queues", "split": "dev", "category": "doc_qa",
            "question": "worker 监听哪些队列？", "required_points": ["核对队列"],
            "reference_sources": ["source-current"], "expected_chunk_ids": [],
            "human_reviewed": False, "reviewer": None, "reviewed_at": None}


@pytest.fixture
def review_cli(tmp_path, monkeypatch):
    dataset = tmp_path / "cases.jsonl"
    dataset.write_text(json.dumps(candidate(), ensure_ascii=False) + "\n", encoding="utf-8")
    output = tmp_path / "review-output"
    calls = []
    sessions = object()
    monkeypatch.setattr(cli, "settings", lambda: SimpleNamespace(dashscope_api_key=""))
    monkeypatch.setattr(cli, "make_sessions", lambda config: sessions)
    monkeypatch.setattr(cli, "owner", lambda selected, name: calls.append(("owner", selected is sessions, name)) or "owner-current")
    for name in ("Library", "Bailian", "experiment_config", "write_json"):
        monkeypatch.setattr(cli, name, lambda *a, **k: pytest.fail("Review used a legacy/model/overwriting entry"))
    module = ModuleType("techresearch.support.review")

    class Service:
        def __init__(self, selected, data_root):
            calls.append(("service", selected is sessions, str(data_root)))

        def capture_snapshot(self, owner_id, version_ids):
            calls.append(("capture", owner_id, version_ids))
            return {"fingerprint": "snapshot-current"}

        def build_review_packet(self, owner_id, snapshot, cases, bindings):
            calls.append(("build", owner_id, snapshot, cases, bindings))
            return {"status": "unreviewed", "snapshot": snapshot, "cases": cases}

    def write(packet, destination):
        calls.append(("write", packet, str(destination)))
        return destination

    module.SupportReviewService = Service
    module.write_review_packet = write
    monkeypatch.setitem(sys.modules, module.__name__, module)

    def invoke(*extra):
        monkeypatch.setattr(sys, "argv", ["support-agent", "support-review", "--username", "review-owner",
            "--version-id", "v2", "--version-id", "v1", "--data-root", str(tmp_path),
            "--dataset", str(dataset), "--output", str(output), *extra])
        cli.main()

    return SimpleNamespace(invoke=invoke, calls=calls, dataset=dataset, output=output, root=tmp_path)


def test_review_command_captures_explicit_current_support_versions_without_model(review_cli, capsys):
    f = review_cli
    f.invoke()
    assert ("capture", "owner-current", ["v2", "v1"]) in f.calls
    assert [row[0] for row in f.calls] == ["owner", "service", "capture", "build", "write"]
    built = next(row for row in f.calls if row[0] == "build")
    assert built[2] == {"fingerprint": "snapshot-current"}
    assert built[3] == [candidate()] and built[4] == {}
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "unreviewed" and result["cases"] == 1
    assert result["output"] == str(f.output)


def test_review_command_passes_explicit_gold_bindings_without_fabricating_labels(review_cli):
    f = review_cli
    bindings = {"q1": [{"chunk_id": "real-chunk", "quote": "已保存原文"}]}
    path = f.root / "bindings.json"
    path.write_text(json.dumps(bindings, ensure_ascii=False), encoding="utf-8")
    f.invoke("--bindings", str(path))
    built = next(row for row in f.calls if row[0] == "build")
    assert built[4] == bindings
    assert built[3][0]["human_reviewed"] is False
    assert built[3][0]["reviewer"] is None and built[3][0]["expected_chunk_ids"] == []


@pytest.mark.parametrize("bad", ["[]", "null", "broken-json"])
def test_invalid_binding_file_stops_before_database_or_output(review_cli, capsys, bad):
    f = review_cli
    path = f.root / "bad-bindings.json"
    path.write_text(bad, encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        f.invoke("--bindings", str(path))
    assert exc.value.code == 2
    assert not f.calls and not f.output.exists()
    assert "绑定" in capsys.readouterr().err


def test_malformed_dataset_stops_before_database_or_output(review_cli, capsys):
    f = review_cli
    f.dataset.write_text("{broken}\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        f.invoke()
    assert exc.value.code == 2
    assert not f.calls and not f.output.exists()
    assert "JSON" in capsys.readouterr().err


def test_review_command_requires_explicit_versions_and_data_root(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["support-agent", "support-review", "--username", "n",
        "--dataset", str(tmp_path / "cases.jsonl"), "--output", str(tmp_path / "output")])
    monkeypatch.setattr(cli, "settings", lambda: pytest.fail("Invalid CLI reached database settings"))
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2


def test_review_cli_reports_export_io_failure_without_storage_details(review_cli, monkeypatch, capsys):
    def unavailable(*args):
        raise OSError("private-storage-path-and-credential-detail")

    monkeypatch.setattr(sys.modules["techresearch.support.review"], "write_review_packet", unavailable)
    with pytest.raises(SystemExit) as exc:
        review_cli.invoke()
    assert exc.value.code == 2
    message = capsys.readouterr().err
    assert "写出失败" in message and "private-storage" not in message
    assert not review_cli.output.exists()


def test_review_cli_exports_real_saved_support_documents_without_model(
    session_factory, users, support_sizing_counter, tmp_path, monkeypatch, capsys
):
    from techresearch.storage import User
    from techresearch.support.ingestion import IngestionService

    owner_id = users[0]
    library = IngestionService(session_factory, tmp_path / "sources", counter=support_sizing_counter)
    job = library.create_job(owner_id, "self://review-cli", "CLI自建资料", "# 队列\n\nworker按登记队列消费任务。\n".encode(), "text/markdown", idempotency_key="review-cli")
    assert library.run(job.id).status == "ready"
    row = candidate()
    row["reference_sources"] = [job.source_id]
    dataset = tmp_path / "real-cases.jsonl"
    dataset.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    with session_factory() as session:
        username = session.get(User, owner_id).username
    output = tmp_path / "real-review"
    monkeypatch.setattr(cli, "settings", lambda: SimpleNamespace(dashscope_api_key=""))
    monkeypatch.setattr(cli, "make_sessions", lambda config: session_factory)
    monkeypatch.setattr(cli, "Bailian", lambda *a, **k: pytest.fail("Review must not call a model"))
    monkeypatch.setattr(sys, "argv", ["support-agent", "support-review", "--username", username,
        "--version-id", job.version_id, "--data-root", str(library.data_root),
        "--dataset", str(dataset), "--output", str(output)])
    cli.main()
    assert {"snapshot.json", "cases.jsonl", "review.md", "manifest.json"} <= {p.name for p in output.iterdir()}
    saved = json.loads((output / "snapshot.json").read_text(encoding="utf-8"))
    assert saved["version_ids"] == [job.version_id]
    assert "worker按登记队列消费任务" in saved["versions"][0]["body"]
    assert row["question"] in (output / "review.md").read_text(encoding="utf-8")
    exported = json.loads((output / "cases.jsonl").read_text(encoding="utf-8"))
    assert exported["human_reviewed"] is False and not exported.get("reviewer")
    assert json.loads(capsys.readouterr().out)["status"] == "unreviewed"
