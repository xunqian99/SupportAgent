"""Explicit real-process timeout check; no fake worker and no implicit downloads."""

import json
import time
from pathlib import Path

import pytest

from techresearch.support import pdf
from techresearch.support.parsers import ParseError


def test_real_pdf_child_is_terminated_and_waited_after_hard_timeout(monkeypatch):
    root = Path(__file__).resolve().parents[2]
    children = []
    original = pdf.subprocess.Popen

    class ObservedProcess(original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            children.append(self)

    monkeypatch.setattr(pdf.subprocess, "Popen", ObservedProcess)
    started = time.monotonic()
    with pytest.raises(ParseError) as error:
        pdf.parse_pdf((root / "data/support-agent/parser-fixtures/native-reference.pdf").read_bytes(), timeout_seconds=3)
    elapsed = time.monotonic() - started
    assert error.value.code == "parse_timeout"
    assert children and all(child.poll() is not None for child in children)
    assert elapsed < 15
    (root / "artifacts/support-agent/S1/C3-hard-timeout-live.json").write_text(json.dumps({
        "status": "passed", "scope": "actual_child_process_deadline_not_vendor_fake",
        "budget_seconds": 3, "elapsed_seconds": elapsed,
        "children": [{"pid": child.pid, "returncode": child.returncode} for child in children],
        "all_children_reaped": True,
    }, indent=2), encoding="utf-8")
