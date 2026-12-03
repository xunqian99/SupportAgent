"""The formal execute path must reject old v1 actual declarations."""

from __future__ import annotations

import json

import pytest

from techresearch import cli


def test_formal_execute_requires_runtime_v2_before_settings_or_provider(tmp_path, monkeypatch):
    actual = tmp_path / "actual.json"
    actual.write_text(json.dumps({"schema_version": "support-retrieval-experiment-config-v1"}), encoding="utf-8")
    output = tmp_path / "result.json"
    calls = []
    monkeypatch.setattr(cli, "settings", lambda: calls.append("settings"), raising=False)
    args = type("Args", (), {
        "execute": True, "allow_unreviewed": False, "username": "u",
        "actual": str(actual), "output": str(output), "reviewed_packet": None,
        "source_packet": None,
    })()
    with pytest.raises(ValueError, match="reviewed packet"):
        import asyncio
        asyncio.run(cli.support_evaluate(args))
    assert calls == [] and not output.exists()
