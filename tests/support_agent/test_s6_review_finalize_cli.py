"""Offline CLI routing for human supplied reviewed packets.

The command must only validate and publish an already edited packet. It must not
load Settings, connect to PostgreSQL, call a model, or mutate the candidate set.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from techresearch import cli

from .test_s6_review_finalize import reviewed_packet


@pytest.fixture
def command(tmp_path, monkeypatch):
    source = tmp_path / "reviewed-packet.json"
    original = (Path(__file__).resolve().parents[2]
                / "artifacts/support-agent/S6/B07-L4e-current-review-first/service-review-36/packet.json")
    source.write_text(
        json.dumps(reviewed_packet(json.loads(original.read_text(encoding="utf-8"))),
                   ensure_ascii=False), encoding="utf-8",
    )
    output = tmp_path / "reviewed-output"
    calls = []

    def forbidden(*args, **kwargs):
        calls.append("forbidden")
        pytest.fail("review finalize CLI reached an external or legacy dependency")

    for name in ("settings", "make_sessions", "Bailian", "Library", "ResearchGraph", "write_json"):
        monkeypatch.setattr(cli, name, forbidden, raising=False)

    def invoke(*, input_path=source, output_path=output, source_path=original):
        monkeypatch.setattr(sys, "argv", [
            "support-agent", "support-review-finalize",
            "--source", str(source_path),
            "--input", str(input_path), "--output", str(output_path),
        ])
        cli.main()

    return SimpleNamespace(source=source, original=original, output=output,
                           calls=calls, invoke=invoke)


def test_review_finalize_cli_validates_and_publishes_without_external_dependencies(command, capsys):
    before = command.source.read_bytes()
    original_before = command.original.read_bytes()
    command.invoke()
    assert command.source.read_bytes() == before
    assert command.original.read_bytes() == original_before
    assert {path.name for path in command.output.iterdir()} == {"packet.json", "review.md", "manifest.json"}
    saved = json.loads((command.output / "packet.json").read_text(encoding="utf-8"))
    assert saved["status"] == "reviewed" and saved["human_reviewed"] is True
    result = json.loads(capsys.readouterr().out)
    insufficient = [case["id"] for case in saved["cases"]
                    if case["review_decision"] == "insufficient_evidence"]
    assert result == {"status": "reviewed", "output": str(command.output),
                      "cases": len(saved["cases"]), "coverage_complete": False,
                      "insufficient_case_ids": insufficient}
    assert command.calls == []


def test_review_finalize_cli_rejects_existing_output_before_reading_input(command, capsys):
    command.output.mkdir()
    marker = command.output / "operator-owned.txt"
    marker.write_bytes(b"keep")
    command.source.unlink()
    with pytest.raises(SystemExit) as exc:
        command.invoke()
    assert exc.value.code == 2 and marker.read_bytes() == b"keep"
    error = capsys.readouterr().err
    assert "已存在" in error and "Traceback" not in error


@pytest.mark.parametrize("kind", ["bad-json", "unreviewed", "invalid-utf8", "duplicate-keys", "array"])
def test_review_finalize_cli_rejects_invalid_packet_without_publishing(command, capsys, kind):
    if kind == "bad-json":
        command.source.write_text("{broken", encoding="utf-8")
    elif kind == "invalid-utf8":
        command.source.write_bytes(b"\xff\xfe\xfa")
    elif kind == "duplicate-keys":
        raw = command.source.read_text(encoding="utf-8")
        command.source.write_text('{"status":"unreviewed",' + raw[1:], encoding="utf-8")
    elif kind == "array":
        command.source.write_text("[]", encoding="utf-8")
    else:
        packet = json.loads(command.source.read_text(encoding="utf-8"))
        packet["status"] = "unreviewed"
        packet["human_reviewed"] = False
        command.source.write_text(json.dumps(packet, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        command.invoke()
    assert exc.value.code == 2 and not command.output.exists()
    error = capsys.readouterr().err
    assert error.strip() and "Traceback" not in error
    assert command.calls == []


def test_review_finalize_cli_does_not_echo_private_io_errors(command, monkeypatch, capsys):
    command.source.write_bytes(b"private-input-marker")
    monkeypatch.setattr(Path, "read_text", lambda *args, **kwargs: (_ for _ in ()).throw(
        PermissionError("private DSN and secret packet path"),
    ))
    with pytest.raises(SystemExit) as exc:
        command.invoke()
    assert exc.value.code == 2 and not command.output.exists()
    error = capsys.readouterr().err
    assert "private DSN" not in error and "secret packet path" not in error
    assert "Traceback" not in error


def test_review_finalize_cli_requires_readable_original_before_publishing(command, capsys, tmp_path):
    with pytest.raises(SystemExit) as exc:
        command.invoke(source_path=tmp_path / "missing-unsigned.json")
    assert exc.value.code == 2 and not command.output.exists()
    assert "Traceback" not in capsys.readouterr().err
    assert command.calls == []


def test_review_finalize_cli_hides_private_publication_errors(command, monkeypatch, capsys):
    from techresearch.support import review_finalize

    def fail(*args, **kwargs):
        raise PermissionError("private DSN and secret output path")

    monkeypatch.setattr(review_finalize, "write_reviewed_packet", fail)
    with pytest.raises(SystemExit) as exc:
        command.invoke()
    assert exc.value.code == 2 and not command.output.exists()
    error = capsys.readouterr().err
    assert "private DSN" not in error and "secret output path" not in error
    assert "Traceback" not in error


def test_review_finalize_cli_hides_private_output_preflight_errors(command, monkeypatch, capsys):
    exists = Path.exists

    def denied(path):
        if path == command.output:
            raise PermissionError("private DSN and secret preflight path")
        return exists(path)

    monkeypatch.setattr(Path, "exists", denied)
    with pytest.raises(SystemExit) as exc:
        command.invoke()
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert "private DSN" not in error and "secret preflight path" not in error
    assert "Traceback" not in error
