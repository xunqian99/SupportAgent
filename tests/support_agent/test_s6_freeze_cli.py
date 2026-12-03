"""L5a freeze CLI contracts use synthetic declarations, never a signed dataset.

All files are temporary fixtures. No database, model, tool, or legacy experiment
entry is allowed; success exercises the real pure builder and atomic writer.
"""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from techresearch import cli, experiment
from techresearch.support import evaluation

from .experiment_config_fixture import full_config

STAMP = "2026-11-29T10:00:00+00:00"


def fixture_case(case_id, *, split="dev", category="doc_qa"):
    return {
        "id": case_id, "family": "fixture-family-" + case_id, "split": split,
        "category": category, "question": "合成契约问题" + case_id + "：如何核对资料？",
        "required_points": ["核对合成资料的适用范围"],
        "reference_sources": ["fixture-source-1"],
        "expected_chunk_ids": [] if category in {"unanswerable", "conflict"} else ["fixture-chunk-1"],
        "human_reviewed": True, "reviewer": "synthetic-contract-fixture-not-a-human-signature",
        "reviewed_at": STAMP,
    }


@pytest.fixture
def command(tmp_path, monkeypatch):
    actual = tmp_path / "declared-config.json"
    config = full_config()
    actual.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    cases = [fixture_case("fixture-doc"),
             fixture_case("fixture-holdout", split="holdout"),
             fixture_case("fixture-boundary", category="unanswerable")]
    dataset, output = tmp_path / "synthetic-cases.jsonl", tmp_path / "new-freeze.json"

    def save_cases(rows):
        dataset.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")

    save_cases(cases)
    calls = []
    real_builder = evaluation.build_support_freeze

    def build(selected_cases, selected_actual, *, case_ids=None):
        calls.append((deepcopy(selected_cases), deepcopy(selected_actual), deepcopy(case_ids)))
        return real_builder(selected_cases, selected_actual, case_ids=case_ids)

    monkeypatch.setattr(evaluation, "build_support_freeze", build)

    def forbidden(*args, **kwargs):
        pytest.fail("Freeze/preflight reached settings, DB, provider, or a legacy experiment/writer")

    for name in ("settings", "make_sessions", "owner", "Bailian", "WebTools", "Library", "experiment_config", "write_json"):
        monkeypatch.setattr(cli, name, forbidden)
    monkeypatch.setattr(experiment, "run_experiment", forbidden)

    def invoke(*extra, case_ids=None, omit=None):
        arguments = {"dataset": [str(dataset)], "actual": [str(actual)], "output": [str(output)]}
        if case_ids is not None:
            arguments["case-id"] = case_ids
        argv = ["support-agent", "support-freeze"]
        for name, values in arguments.items():
            if name != omit:
                for value in values:
                    argv.extend(["--" + name, value])
        monkeypatch.setattr(sys, "argv", [*argv, *extra])
        cli.main()

    def execute(*, allow_unreviewed=False, username="fixture-reviewer", split="dev"):
        argv = ["support-agent", "support-evaluate", "--execute", "--dataset", str(dataset),
                "--split", split, "--actual", str(actual), "--output", str(output)]
        if username is not None:
            argv.extend(["--username", username])
        if allow_unreviewed:
            argv.append("--allow-unreviewed")
        monkeypatch.setattr(sys, "argv", argv)
        cli.main()

    return SimpleNamespace(
        invoke=invoke, execute=execute, calls=calls, actual=actual, config=config,
        cases=cases, dataset=dataset, output=output, save_cases=save_cases, root=tmp_path,
    )


def rejected(command, capsys, *, case_ids=None):
    with pytest.raises(SystemExit) as exc:
        command.invoke(case_ids=case_ids)
    assert exc.value.code == 2
    assert not command.output.exists()
    assert capsys.readouterr().err.strip()


def test_freeze_cli_writes_the_complete_new_wrapper_and_selects_all_by_default(command, capsys):
    before = {path: path.read_bytes() for path in (command.actual, command.dataset)}
    command.invoke()
    assert command.calls == [(command.cases, command.config, None)]
    saved = json.loads(command.output.read_text(encoding="utf-8"))
    assert set(saved) == {
        "schema_version", "frozen", "config", "config_fingerprint", "dataset_fingerprint",
        "split_counts", "families_fingerprint", "selection", "fingerprint",
    }
    assert saved["schema_version"] == "support-retrieval-freeze-v1" and saved["frozen"] is True
    assert saved["config"] == command.config
    assert saved["split_counts"] == {"dev": 2, "holdout": 1}
    assert saved["selection"] == {
        "input_case_ids": [row["id"] for row in command.cases],
        "selected_case_ids": [row["id"] for row in command.cases], "excluded_case_ids": [],
    }
    assert saved["dataset_fingerprint"] == evaluation.support_dataset_fingerprint(command.cases)
    assert all(type(saved[key]) is str and len(saved[key]) == 64 for key in (
        "fingerprint", "config_fingerprint", "families_fingerprint",
    ))
    assert {path: path.read_bytes() for path in before} == before
    assert capsys.readouterr().out.strip() == str(command.output)


def test_repeatable_case_id_arguments_are_passed_explicitly_and_saved_in_dataset_order(command):
    requested = ["fixture-holdout", "fixture-doc"]
    command.invoke(case_ids=requested)
    assert command.calls == [(command.cases, command.config, requested)]
    saved = json.loads(command.output.read_text(encoding="utf-8"))
    assert saved["selection"] == {
        "input_case_ids": ["fixture-doc", "fixture-holdout", "fixture-boundary"],
        "selected_case_ids": ["fixture-doc", "fixture-holdout"],
        "excluded_case_ids": ["fixture-boundary"],
    }
    assert saved["dataset_fingerprint"] == evaluation.support_dataset_fingerprint(command.cases)


@pytest.mark.parametrize("as_directory", [False, True])
def test_existing_output_is_rejected_before_reading_config_or_dataset(command, monkeypatch, capsys, as_directory):
    if as_directory:
        command.output.mkdir()
        preserved = command.output / "unknown-owned-file.txt"
    else:
        preserved = command.output
    preserved.write_bytes(b"original-output-must-survive")
    original_stat = preserved.stat()
    read_text = Path.read_text

    def no_input_read(path, *args, **kwargs):
        if path in {command.actual, command.dataset}:
            pytest.fail("Existing output must be refused before any input read")
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", no_input_read)
    with pytest.raises(SystemExit) as exc:
        command.invoke()
    assert exc.value.code == 2 and command.calls == []
    assert preserved.read_bytes() == b"original-output-must-survive"
    assert preserved.stat().st_mtime_ns == original_stat.st_mtime_ns
    assert capsys.readouterr().err.strip()


@pytest.mark.parametrize("bad", ["{broken}", "[]", "null", "{}", '{"snapshot":"old-partial-config"}'])
def test_invalid_or_partial_actual_declarations_never_write_output(command, capsys, bad):
    command.actual.write_text(bad, encoding="utf-8")
    rejected(command, capsys)


@pytest.mark.parametrize("which", ["actual", "dataset"])
def test_missing_input_files_exit_two_without_publishing_a_freeze(command, capsys, which):
    getattr(command, which).unlink()
    rejected(command, capsys)


@pytest.mark.parametrize("which", ["actual", "dataset"])
def test_input_permission_errors_are_safe_and_do_not_echo_storage_details(command, monkeypatch, capsys, which):
    protected = getattr(command, which)
    read_text = Path.read_text

    def denied(path, *args, **kwargs):
        if path == protected:
            raise PermissionError("fixture-private-path-password-sensitive")
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", denied)
    with pytest.raises(SystemExit) as exc:
        command.invoke()
    assert exc.value.code == 2 and not command.output.exists()
    error = capsys.readouterr().err
    assert error.strip() and "fixture-private" not in error and "password" not in error
    assert "Traceback" not in error


def test_bad_final_jsonl_line_is_not_silently_dropped(command, capsys):
    with command.dataset.open("a", encoding="utf-8") as stream:
        stream.write("{broken}\n")
    rejected(command, capsys)


@pytest.mark.parametrize("ids", [["fixture-doc", "fixture-doc"], ["no-such-fixture"]])
def test_duplicate_or_unknown_selected_ids_do_not_publish_a_freeze(command, capsys, ids):
    rejected(command, capsys, case_ids=ids)


def test_unselected_unreviewed_case_still_blocks_the_complete_dataset(command, capsys):
    changed = deepcopy(command.cases)
    changed[-1].update(human_reviewed=False, reviewer=None, reviewed_at=None)
    command.save_cases(changed)
    rejected(command, capsys, case_ids=["fixture-doc", "fixture-holdout"])


def test_duplicate_dataset_ids_are_rejected(command, capsys):
    command.save_cases([*command.cases, deepcopy(command.cases[0])])
    rejected(command, capsys)


@pytest.mark.parametrize("select_all", [False, True])
def test_selected_diagnosis_cannot_be_silently_frozen_as_retrieval(command, capsys, select_all):
    command.save_cases([*command.cases, fixture_case("fixture-diagnosis", category="diagnosis")])
    rejected(command, capsys, case_ids=None if select_all else ["fixture-diagnosis"])


def test_explicit_retrieval_selection_records_excluded_diagnosis_without_modifying_it(command):
    cases = [*command.cases, fixture_case("fixture-diagnosis", category="diagnosis")]
    command.save_cases(cases)
    before = command.dataset.read_bytes()
    command.invoke(case_ids=["fixture-doc", "fixture-holdout"])
    saved = json.loads(command.output.read_text(encoding="utf-8"))
    assert saved["selection"]["excluded_case_ids"] == ["fixture-boundary", "fixture-diagnosis"]
    assert saved["dataset_fingerprint"] == evaluation.support_dataset_fingerprint(cases)
    assert command.dataset.read_bytes() == before


def test_freeze_cli_requires_an_explicit_configuration_file(command, capsys):
    with pytest.raises(SystemExit) as exc:
        command.invoke(omit="actual")
    assert exc.value.code == 2 and command.calls == [] and not command.output.exists()
    assert "actual" in capsys.readouterr().err


def test_writer_io_failure_is_reported_safely_without_success_output(command, monkeypatch, capsys):
    def unavailable(freeze, path):
        assert freeze["schema_version"] == "support-retrieval-freeze-v1"
        assert freeze["config"] == command.config and Path(path) == command.output
        raise OSError("fixture-private-volume-token-sensitive")

    monkeypatch.setattr(evaluation, "write_support_freeze", unavailable, raising=False)
    with pytest.raises(SystemExit) as exc:
        command.invoke()
    assert exc.value.code == 2 and not command.output.exists()
    captured = capsys.readouterr()
    assert not captured.out.strip() and captured.err.strip()
    assert "fixture-private" not in captured.err and "sensitive" not in captured.err
    assert "Traceback" not in captured.err


def test_formal_executor_requires_an_original_bound_packet_before_external_entries(command, capsys):
    with pytest.raises(SystemExit) as exc:
        command.execute()
    assert exc.value.code == 2 and not command.output.exists()
    assert "reviewed packet" in capsys.readouterr().err


@pytest.mark.parametrize("allow_unreviewed", [False, True])
def test_real_execution_keeps_unreviewed_rejection_ahead_of_unconnected_executor(command, capsys, allow_unreviewed):
    changed = deepcopy(command.cases)
    changed[0].update(human_reviewed=False, reviewer=None, reviewed_at=None)
    command.save_cases(changed)
    with pytest.raises(SystemExit) as exc:
        command.execute(allow_unreviewed=allow_unreviewed)
    assert exc.value.code == 2 and not command.output.exists()
    message = capsys.readouterr().err
    assert "尚未接通" not in message
    assert "人工" in message or "未人审" in message


def test_required_username_check_precedes_unconnected_executor(command, capsys):
    with pytest.raises(SystemExit) as exc:
        command.execute(username=None)
    assert exc.value.code == 2 and not command.output.exists()
    message = capsys.readouterr().err
    assert "用户名" in message and "尚未接通" not in message


def test_atomic_writer_publishes_a_complete_builder_created_freeze(command):
    freeze = evaluation.build_support_freeze(command.cases, command.config)
    before = deepcopy(freeze)
    output = command.root / "new-parent" / "freeze.json"
    destination = evaluation.write_support_freeze(freeze, output)
    assert Path(destination) == output
    assert json.loads(output.read_text(encoding="utf-8")) == freeze == before
    assert {path.name for path in output.parent.iterdir()} == {"freeze.json"}


def test_atomic_writer_refuses_an_existing_file_and_preserves_unknown_siblings(command):
    freeze = evaluation.build_support_freeze(command.cases, command.config)
    command.output.write_bytes(b"original-freeze-file")
    unknown = command.root / "unknown.txt"
    unknown.write_bytes(b"unowned-sibling")
    before = {path.name: path.read_bytes() for path in command.root.iterdir() if path.is_file()}
    with pytest.raises(FileExistsError):
        evaluation.write_support_freeze(freeze, command.output)
    assert {path.name: path.read_bytes() for path in command.root.iterdir() if path.is_file()} == before


def test_atomic_writer_has_one_winner_for_concurrent_complete_freezes(command):
    first = evaluation.build_support_freeze(command.cases, command.config)
    other = deepcopy(command.config)
    other["models"]["chat"]["model"] = "fixture-other-chat"
    second = evaluation.build_support_freeze(command.cases, other)
    output = command.root / "race-parent" / "freeze.json"
    output.parent.mkdir()
    marker = output.parent / "unowned-marker.txt"
    marker.write_bytes(b"keep-marker")

    def write(freeze):
        try:
            return "published", evaluation.write_support_freeze(freeze, output)
        except FileExistsError:
            return "existing", None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, [first, second]))
    assert sorted(status for status, _ in results) == ["existing", "published"]
    assert json.loads(output.read_text(encoding="utf-8")) in [first, second]
    assert marker.read_bytes() == b"keep-marker"
    assert {path.name for path in output.parent.iterdir()} == {"freeze.json", "unowned-marker.txt"}


def test_successful_publication_stays_successful_if_only_temporary_cleanup_fails(command, monkeypatch):
    freeze = evaluation.build_support_freeze(command.cases, command.config)
    output = command.root / "cleanup-parent" / "freeze.json"
    original_unlink = Path.unlink

    def fail_only_after_publish(path, *args, **kwargs):
        if path.parent == output.parent and path.name.startswith(".freeze.json.") and output.exists():
            raise PermissionError("fixture-only temporary cleanup failure")
        return original_unlink(path, *args, **kwargs)

    with monkeypatch.context() as scope:
        scope.setattr(Path, "unlink", fail_only_after_publish)
        assert evaluation.write_support_freeze(freeze, output) == output
    assert json.loads(output.read_text(encoding="utf-8")) == freeze
    temporary = [path for path in output.parent.iterdir() if path != output]
    assert len(temporary) == 1
    assert temporary[0].read_bytes() == output.read_bytes()


def test_failure_before_publication_leaves_no_destination_or_owned_temporary(command, monkeypatch):
    import os

    freeze = evaluation.build_support_freeze(command.cases, command.config)
    output = command.root / "failed-sync-parent" / "freeze.json"

    def fail_sync(descriptor):
        raise OSError("fixture-only fsync failure")

    monkeypatch.setattr(os, "fsync", fail_sync)
    with pytest.raises(OSError):
        evaluation.write_support_freeze(freeze, output)
    assert not output.exists()
    assert list(output.parent.iterdir()) == []
