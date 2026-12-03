"""Transport controls never fabricate events or import providers in dry-run."""

import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def driver(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "live"))
    return importlib.import_module("support_bailian_browser_fixture")


def test_dry_run_does_not_read_settings_create_resources_or_import_adapters(driver, tmp_path):
    code = """
import builtins, runpy, sys
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name.split('.')[0] in {'techresearch', 'sqlalchemy', 'uvicorn', 'support_bailian_recording'}:
        raise AssertionError('execution module imported')
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
sys.argv = ['browser-check']
runpy.run_path(TARGET, run_name='__main__')
""".replace("TARGET", repr(str(Path(driver.__file__).resolve())))
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True,
                            encoding="utf-8", timeout=15, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["actual_model_calls"] is False
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("armed", [False, True])
async def test_native_cut_delivers_real_frame_once_and_records_only_transport_metadata(driver, armed):
    delivered = []
    frame = {"type": "http.response.body", "body": b'data: {"type":"message.delta","seq":8}\n\n', "more_body": True}

    async def app(scope, receive, send):
        await send(frame)

    async def send(value):
        delivered.append(value)

    state = {"subscriptions": [], "cut_sse": armed, "cut_count": 0}
    wrapped = driver.CutSSE(app, state)
    scope = {"type": "http", "path": "/api/v2/runs/public-run/events", "query_string": b"after_seq=7",
             "headers": [(b"authorization", b"Bearer PRIVATE-TOKEN"), (b"last-event-id", b"7")]}
    if armed:
        with pytest.raises(RuntimeError, match="controlled_browser_SSE_transport_cut"):
            await wrapped(scope, None, send)
    else:
        await wrapped(scope, None, send)
    assert delivered == [frame] and state["cut_count"] == int(armed)
    record = state["subscriptions"][0]
    assert record["after_seq"] == 7 and record["last_event_id"] == "7"
    assert record["events"] == [{"type": "message.delta", "seq": 8}]
    assert "PRIVATE-TOKEN" not in json.dumps(state)


async def test_armed_cut_never_truncates_other_api_responses(driver):
    delivered = []

    async def app(scope, receive, send):
        await send({"body": b"actual response"})

    async def send(value):
        delivered.append(value)

    state = {"subscriptions": [], "cut_sse": True, "cut_count": 0}
    await driver.CutSSE(app, state)({"type": "http", "path": "/api/v2/conversations"}, None, send)
    assert delivered == [{"body": b"actual response"}] and state["subscriptions"] == []
