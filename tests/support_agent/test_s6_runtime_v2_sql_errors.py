"""Runtime collection must hide real SQLAlchemy exception details.

The injected exception is SQLAlchemy's real OperationalError type. All database
and credential text is a fixture marker; these tests never connect to a DB.
"""

from __future__ import annotations

import pytest
from sqlalchemy.exc import OperationalError

from techresearch import cli

from .test_s6_runtime_v2_cli import runtime_v2_command as runtime_v2_command


@pytest.mark.parametrize("boundary", ["make_sessions", "owner"])
def test_runtime_v2_sqlalchemy_connection_and_owner_failures_are_safe(
    runtime_v2_command, monkeypatch, capsys, boundary,
):
    exception = OperationalError(
        "SELECT private_sql_marker FROM secret_table WHERE token=:token",
        {"token": "credential_parameter_marker"},
        Exception("private_dsn_marker password=credential_driver_marker"),
    )

    def unavailable(*args, **kwargs):
        raise exception

    monkeypatch.setattr(cli, boundary, unavailable)
    with pytest.raises(SystemExit) as raised:
        runtime_v2_command.invoke()

    assert raised.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == "完整Support配置采集失败，请检查数据库、资料、tokenizer和目录权限。"
    assert all(marker not in captured.err for marker in (
        "Traceback", "OperationalError", "SELECT", "private_sql_marker", "secret_table",
        "private_dsn_marker", "password", "credential_parameter_marker", "credential_driver_marker",
    ))
    assert not runtime_v2_command.output.exists()
    assert runtime_v2_command.engine.disposed == (1 if boundary == "owner" else 0)
    assert runtime_v2_command.calls == (["settings", "sessions"] if boundary == "owner" else ["settings"])
    assert runtime_v2_command.snapshot_calls == []
    assert runtime_v2_command.base_collector_calls == []
    assert runtime_v2_command.collector_calls == []
