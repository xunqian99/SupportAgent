"""Native timeout probe events retain distinct phases in actual MCP log parsing."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from techresearch.supportlab_logs import LabEventLogger
from techresearch.supportlab_probes import SupportLabProbes


@pytest.mark.parametrize("phase", ["read", "connect"])
def test_native_timeout_probe_event_survives_fixed_log_contract(tmp_path, phase):
    logger = LabEventLogger(tmp_path, "api")
    logger.emit(f"probe.redis_{phase}_timeout", error_code=f"redis_{phase}_timeout", duration_ms=403)
    raw = (tmp_path / "api.jsonl").read_bytes().strip()
    probe = object.__new__(SupportLabProbes)
    probe.config = SimpleNamespace(worker_name="supportlab@worker")
    parsed = probe._log_record(raw, "api", datetime.min.replace(tzinfo=UTC), datetime.max.replace(tzinfo=UTC))
    assert parsed[1] == json.loads(raw)
    assert parsed[1]["event"].startswith("probe.") and "task_id" not in parsed[1]


def test_probe_does_not_gain_arbitrary_operational_events(tmp_path):
    with pytest.raises(ValueError):
        LabEventLogger(tmp_path, "api").emit("probe.anything", error_code="private_error")
    assert not (tmp_path / "api.jsonl").exists()
