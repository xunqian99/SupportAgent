"""L4e current-review CLI: real file preflight, explicitly injected DB service.

No fixture below opens a database or constructs a model/network adapter. The
historical receipts and current index digest use the actual pure validators.
"""

import json
import sys
from copy import deepcopy
from types import SimpleNamespace

import pytest

from techresearch import cli
from techresearch.support import current_review
from techresearch.support.index_snapshot import build_index_snapshot
from techresearch.support.review import _fingerprint, _unsigned_identity

STAMP = "2026-11-29T10:00:00+00:00"
OWNER = "fixture-review-owner"
VERSION_IDS = [
    "11111111-1111-4111-8111-111111111111",
    "22222222-2222-4222-8222-222222222222",
]
PROFILE = {"model": "fixture-embedding", "dimensions": 1024, "profile_version": "fixture-v1"}


def sealed(value):
    result = deepcopy(value)
    result["fingerprint"] = _fingerprint(_unsigned_identity(result))
    return result


def save_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def candidate(case_id, aliases, category="doc_qa"):
    return {
        "id": case_id, "family": "family-" + case_id, "split": "dev", "category": category,
        "question": "问题" + case_id + "：怎样核对资料的适用边界？",
        "required_points": ["核对原文与适用范围"], "reference_sources": aliases,
        "expected_chunk_ids": [], "gold_bindings": [], "candidate_generated": True,
        "human_reviewed": False, "reviewer": None, "reviewed_at": None,
    }


def receipt(*, local):
    alias = "read-only-policy" if local else "worker-doc"
    row = {
        "alias": alias, "component": "SupportLab" if local else "Celery",
        "declared_version": "manual-1" if local else "5.5.3",
        "attribution": "Project-authored" if local else "BSD-3-Clause", "status": "ready",
        "source_id": "source-" + alias, "source_version_id": VERSION_IDS[int(local)],
        "job_id": "historical-job-" + alias, "parsed_artifact_id": "parsed-" + alias,
        "raw_hash": "a" * 64, "content_hash": "b" * 64,
        "index_status": "keyword_ready", "media_type": "text/markdown",
    }
    if local:
        row.update(
            uri="support-manual://supportlab/" + alias, imported_at=STAMP, title=alias,
            code_references=[{"path": "src/techresearch/supportlab_tasks.py", "sha256": "c" * 64}],
        )
    else:
        row.update(url="https://docs.celeryq.dev/en/stable/userguide/workers.html", fetched_at=STAMP)
    return sealed({
        "schema_version": "support-local-corpus-import-v1" if local else "support-corpus-import-v1",
        "owner_id": OWNER, "manifest_fingerprint": "d" * 64,
        "imported_at" if local else "fetched_at": STAMP, "status": "completed", "sources": [row],
    })


@pytest.fixture
def command(tmp_path, monkeypatch):
    records = [receipt(local=False), receipt(local=True)]
    record_paths = [tmp_path / "official.json", tmp_path / "local.json"]
    for path, record in zip(record_paths, records, strict=True):
        save_json(path, record)
    alias_map = sealed({
        "schema_version": "support-current-alias-map-v1", "mappings": [
            {"reference_alias": alias, "targets": [{
                "import_fingerprint": record["fingerprint"], "source_alias": record["sources"][0]["alias"],
            }]} for alias, record in zip(("technical", "policy"), records, strict=True)
        ],
    })
    aliases = tmp_path / "aliases.json"
    save_json(aliases, alias_map)
    index_snapshot = build_index_snapshot(
        OWNER, VERSION_IDS, "e" * 64, PROFILE,
        {"language": "simple", "tokenizer": "jieba", "tokenizer_version": "fixture-v1"},
        [{"version_id": version_id, "chunks": [{
            "chunk_id": "chunk-" + version_id, "ordinal": 0, "embedding_text": "fixture source",
            "embedding": [0.25] * 1024, "terms": "'fixture':1",
        }]} for version_id in VERSION_IDS],
    )
    index_path = tmp_path / "index.json"
    save_json(index_path, index_snapshot)
    cases = [candidate("doc", ["technical", "policy"]),
             candidate("boundary", ["policy"], "unanswerable"),
             candidate("excluded", ["deliberately-unmapped"])]
    cases[1]["coverage_notes"] = ["仅候选备注；来源覆盖仍待审核。"]
    dataset = tmp_path / "candidates.jsonl"

    def save_cases(rows):
        dataset.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")

    save_cases(cases)
    calls, sessions = [], object()
    config = SimpleNamespace(dashscope_api_key="")
    data_root, output = tmp_path / "sources", tmp_path / "review-output"
    state = SimpleNamespace(build_error=None, write_error=None, packet=None)

    def settings():
        calls.append(("settings",))
        return config

    def make_sessions(selected):
        assert selected is config
        calls.append(("database",))
        return sessions

    def owner(selected, username):
        assert selected is sessions
        calls.append(("owner", username))
        return OWNER

    class Service:
        def __init__(self, selected, root):
            assert selected is sessions and root == data_root
            calls.append(("service",))

        def build_packet(self, owner_id, import_records, indexed, mapping, all_cases, *, case_ids):
            calls.append(("build", owner_id, deepcopy(import_records), deepcopy(indexed),
                          deepcopy(mapping), deepcopy(all_cases), list(case_ids)))
            if state.build_error is not None:
                raise state.build_error
            selected = [row for row in all_cases if row["id"] in set(case_ids)]
            return {"status": "unreviewed", "human_reviewed": False, "cases": selected,
                    "selection": {"input_case_ids": [row["id"] for row in all_cases],
                                  "selected_case_ids": [row["id"] for row in selected],
                                  "excluded_case_ids": [row["id"] for row in all_cases if row not in selected]}}

    def writer(packet, destination):
        calls.append(("write",))
        assert destination == output
        if state.write_error is not None:
            raise state.write_error
        state.packet = deepcopy(packet)
        destination.mkdir()
        (destination / "fixture-marker.txt").write_text("unreviewed", encoding="utf-8")
        return destination

    monkeypatch.setattr(cli, "settings", settings)
    monkeypatch.setattr(cli, "make_sessions", make_sessions)
    monkeypatch.setattr(cli, "owner", owner)
    monkeypatch.setattr(current_review, "SupportCurrentReviewService", Service)
    monkeypatch.setattr(current_review, "write_current_review_packet", writer)
    for name in ("Bailian", "WebTools", "Library", "experiment_config", "write_json"):
        monkeypatch.setattr(cli, name, lambda *a, **k: pytest.fail("Review constructed a model/web/legacy path"))

    def invoke(*, case_ids=None, omit=None):
        arguments = {
            "username": ["reviewer-current"], "import-record": [str(path) for path in record_paths],
            "index-snapshot": [str(index_path)], "alias-map": [str(aliases)], "dataset": [str(dataset)],
            "case-id": ["boundary", "doc"] if case_ids is None else case_ids,
            "data-root": [str(data_root)], "output": [str(output)],
        }
        argv = ["support-agent", "support-current-review"]
        for name, values in arguments.items():
            if name != omit:
                for value in values:
                    argv.extend(["--" + name, value])
        monkeypatch.setattr(sys, "argv", argv)
        cli.main()

    return SimpleNamespace(
        invoke=invoke, calls=calls, records=records, record_paths=record_paths, aliases=aliases,
        alias_map=alias_map, index_path=index_path, index_snapshot=index_snapshot, cases=cases,
        dataset=dataset, save_cases=save_cases, data_root=data_root, output=output, state=state,
    )


def rejected_before_configuration(command, capsys, **kwargs):
    with pytest.raises(SystemExit) as exc:
        command.invoke(**kwargs)
    assert exc.value.code == 2
    assert command.calls == []
    assert not command.output.exists()
    assert capsys.readouterr().err.strip()


def test_current_review_routes_all_explicit_inputs_without_a_model_key(command, capsys):
    before = {path: path.read_bytes() for path in [
        *command.record_paths, command.aliases, command.index_path, command.dataset,
    ]}
    command.invoke()
    assert [row[0] for row in command.calls] == ["settings", "database", "owner", "service", "build", "write"]
    assert command.calls[2] == ("owner", "reviewer-current")
    built = command.calls[4]
    assert built[1:] == (OWNER, command.records, command.index_snapshot, command.alias_map,
                         command.cases, ["boundary", "doc"])
    assert {path: path.read_bytes() for path in before} == before
    assert all(row["index_status"] == "keyword_ready" for record in command.records for row in record["sources"])
    assert all(row["human_reviewed"] is False and row["gold_bindings"] == [] for row in command.state.packet["cases"])
    result = json.loads(capsys.readouterr().out)
    assert result == {"status": "unreviewed", "output": str(command.output), "selected_cases": 2, "excluded_cases": 1}


@pytest.mark.parametrize("bad", ["missing", "broken-json", "[]"])
def test_last_import_file_is_preflighted_before_settings_or_database(command, capsys, bad):
    last = command.record_paths[-1]
    if bad == "missing":
        last.unlink()
    else:
        last.write_text(bad, encoding="utf-8")
    rejected_before_configuration(command, capsys)


def test_last_receipt_fingerprint_is_really_validated_before_configuration(command, capsys):
    changed = deepcopy(command.records[-1])
    changed["sources"][0]["content_hash"] = "f" * 64
    save_json(command.record_paths[-1], changed)
    rejected_before_configuration(command, capsys)


@pytest.mark.parametrize("kind", ["map-fingerprint", "unresolved-target", "index-fingerprint"])
def test_map_and_index_preflight_rejects_structurally_invalid_inputs(command, capsys, kind):
    if kind == "index-fingerprint":
        changed = deepcopy(command.index_snapshot)
        changed["versions"][0]["terms_digest"] = "f" * 64
        save_json(command.index_path, changed)
    else:
        changed = deepcopy(command.alias_map)
        changed["mappings"][0]["targets"][0]["source_alias"] = "no-such-source"
        save_json(command.aliases, sealed(changed) if kind == "unresolved-target" else changed)
    rejected_before_configuration(command, capsys)


@pytest.mark.parametrize("ids", [["doc", "doc"], ["unknown"]])
def test_duplicate_and_unknown_case_selection_is_rejected_before_configuration(command, capsys, ids):
    rejected_before_configuration(command, capsys, case_ids=ids)


def test_signed_candidate_is_rejected_even_if_it_is_not_selected(command, capsys):
    changed = deepcopy(command.cases)
    changed[-1].update(human_reviewed=True, reviewer="fixture-reviewer", reviewed_at=STAMP)
    command.save_cases(changed)
    rejected_before_configuration(command, capsys)


def test_dataset_duplicate_ids_are_rejected_before_configuration(command, capsys):
    command.save_cases([*command.cases, deepcopy(command.cases[-1])])
    rejected_before_configuration(command, capsys)


def test_malformed_final_dataset_line_is_rejected_before_configuration(command, capsys):
    with command.dataset.open("a", encoding="utf-8") as stream:
        stream.write("{broken}\n")
    rejected_before_configuration(command, capsys)


@pytest.mark.parametrize("as_file", [False, True])
def test_existing_output_is_never_overwritten_or_followed_to_database(command, capsys, as_file):
    if as_file:
        command.output.write_bytes(b"existing-output-must-survive")
        existing = command.output
    else:
        command.output.mkdir()
        existing = command.output / "keep.txt"
        existing.write_bytes(b"existing-output-must-survive")
    with pytest.raises(SystemExit) as exc:
        command.invoke()
    assert exc.value.code == 2 and command.calls == []
    assert existing.read_bytes() == b"existing-output-must-survive"
    assert capsys.readouterr().err.strip()


@pytest.mark.parametrize("field", ["import-record", "index-snapshot", "alias-map", "case-id", "data-root"])
def test_current_review_requires_explicit_offline_inputs(command, capsys, field):
    rejected_before_configuration(command, capsys, omit=field)


@pytest.mark.parametrize("where", ["build_error", "write_error"])
def test_permission_and_export_io_errors_exit_safely_without_private_details(command, capsys, where):
    setattr(command.state, where, PermissionError("fixture-private-storage-path-and-secret"))
    with pytest.raises(SystemExit) as exc:
        command.invoke()
    assert exc.value.code == 2
    message = capsys.readouterr().err
    assert message.strip() and "fixture-private" not in message and "secret" not in message
    assert "Traceback" not in message and not command.output.exists()


def test_database_authorization_rejection_cannot_publish_a_review(command, capsys):
    command.state.build_error = ValueError("当前用户无权读取所选资料")
    with pytest.raises(SystemExit) as exc:
        command.invoke()
    assert exc.value.code == 2 and not command.output.exists()
    assert "write" not in [row[0] for row in command.calls]
    assert "无权" in capsys.readouterr().err
