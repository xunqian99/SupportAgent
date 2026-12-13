"""S5 contracts: immutable SupportAgent report versions and safe downloads."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from techresearch.config import Settings
from techresearch.storage import SessionToken
from techresearch.support.events import SupportEventStore
from techresearch.support.reports import ReportConflict, SupportReportService
from techresearch.support.runtime import SupportRunRuntime


def _complete_run(store, owner_id: str):
    created = store.append_user_message(
        owner_id,
        "报告测试",
        "worker 为什么超时？",
        "report-client-1",
    )
    run_id = created["run_id"]
    claim = SupportRunRuntime(store.sessions).claim(owner_id, run_id)
    assistant = store.ensure_assistant_message(owner_id, run_id, expected_attempt=1, lease_token=claim.lease_token)
    store.append_event(
        owner_id,
        run_id,
        "retrieval.completed",
        {
            "query": "worker timeout",
            "count": 1,
            "citations": [
                {
                    "title": "Worker manual",
                    "uri": "javascript:alert(1)",
                    "version_id": "version-1",
                    "chunk_id": "chunk-1",
                    "quote": "worker timeout is controlled by socket_timeout.",
                    "start": 10,
                    "end": 57,
                    "page": 3,
                }
            ],
        },
        expected_attempt=1,
        lease_token=claim.lease_token,
    )
    store.append_message_delta(owner_id, run_id, assistant["id"], "根据资料，", expected_attempt=1, lease_token=claim.lease_token)
    store.finalize_message(
        owner_id,
        run_id,
        assistant["id"],
        "根据资料，worker 超时由 socket_timeout 控制。 <script>alert(1)</script>",
        status="completed",
        expected_attempt=1,
        lease_token=claim.lease_token,
    )
    store.append_event(owner_id, run_id, "run.completed", {"answer": "完成"}, expected_attempt=1, lease_token=claim.lease_token)
    return created


def _failed_run(store, owner_id: str):
    created = store.append_user_message(
        owner_id,
        "失败报告",
        "检查配置",
        "report-failure-1",
    )
    claim = SupportRunRuntime(store.sessions).claim(owner_id, created["run_id"])
    store.append_event(
        owner_id,
        created["run_id"],
        "run.failed",
        {"error": "ProviderError", "message": "缺少 DASHSCOPE_API_KEY"},
        expected_attempt=claim.attempt, lease_token=claim.lease_token,
    )
    return created


def test_report_service_is_immutable_and_operation_idempotent(session_factory, users):
    owner, _ = users
    store = SupportEventStore(session_factory)
    created = _complete_run(store, owner)
    service = SupportReportService(session_factory)

    first = service.create(owner, created["run_id"], operation_key="export-1")
    repeated = service.create(owner, created["run_id"], operation_key="export-1")

    assert first["version"] == repeated["version"] == 1
    assert "socket_timeout" in first["markdown"]
    assert "Worker manual" in first["markdown"]
    assert "&lt;script&gt;" in first["html"]
    assert "<script>" not in first["html"]
    assert 'href="javascript:' not in first["html"]
    assert 'href="#"' in first["html"]
    assert first["data"]["citations"][0]["version_id"] == "version-1"
    assert service.list_reports(owner, created["run_id"])[0]["version"] == 1

    with pytest.raises(ReportConflict, match="运行尚未结束"):
        queued = store.append_user_message(owner, "另一个报告", "仍在运行", "report-client-2")
        service.create(owner, queued["run_id"])


def test_failed_report_preserves_failure_reason(session_factory, users):
    owner, _ = users
    store = SupportEventStore(session_factory)
    created = _failed_run(store, owner)

    report = SupportReportService(session_factory).create(owner, created["run_id"], operation_key="failure-export-1")

    assert report["data"]["error"] == {
        "type": "ProviderError",
        "message": "缺少 DASHSCOPE_API_KEY",
    }
    assert "ProviderError" in report["markdown"]
    assert "缺少 DASHSCOPE_API_KEY" in report["html"]


@pytest.mark.parametrize("status, final", [
    ("cancelled", {}),
    ("failed", {}),
    ("timed_out", {}),
    ("awaiting_input", {}),
    ("partial", {}),
    ("completed", {"citations": []}),
    ("completed", {"citations": None}),
    ("partial", {"citations": [{"id": "D2", "quote": "最终引用原文"}]}),
])
def test_report_separates_retrieval_activity_from_answer_citations(session_factory, users, status, final):
    owner, _ = users
    store = SupportEventStore(session_factory)
    run_id = store.append_user_message(owner, "引用报告", "排查超时", "report-candidates")["run_id"]
    claim = SupportRunRuntime(session_factory).claim(owner, run_id)
    lease = {"expected_attempt": claim.attempt, "lease_token": claim.lease_token}
    store.append_event(owner, run_id, "retrieval.completed", {
        "query": "worker timeout", "count": 1, "citations": [{"quote": "未经采用的候选原文"}],
    }, **lease)
    if status in {"awaiting_input", "partial", "completed"}:
        content = "请补充版本" if status == "awaiting_input" else "保存的回答"
        store.finish_run(owner, run_id, status, content, final, **lease)
    else:
        store.append_event(owner, run_id, f"run.{status}", {}, **lease)

    report = SupportReportService(session_factory).create(owner, run_id)

    assert report["data"]["observations"] == [{"type": "retrieval", "query": "worker timeout", "count": 1}]
    assert report["data"]["citations"] == (final.get("citations") or [])
    for body in (report["markdown"], report["html"]):
        assert "worker timeout" in body
        assert "未经采用的候选原文" not in body
        assert ("最终引用原文" if final.get("citations") else "无已保存引用。") in body


def test_v2_report_endpoint_downloads_markdown_and_html_and_checks_owner(session_factory, tmp_path):
    from techresearch.api import create_app

    app = create_app(Settings(data_dir=str(tmp_path)), session_factory)
    with TestClient(app) as client:
        registered = client.post(
            "/api/v1/auth/register",
            json={"username": uuid4().hex, "password": "report-password-long"},
        )
        assert registered.status_code == 200
        token = registered.json()["token"]
        headers = {"Authorization": "Bearer " + token}
        with session_factory() as session:
            owner = session.scalar(
                select(SessionToken.user_id).where(
                    SessionToken.token_hash == __import__("hashlib").sha256(token.encode()).hexdigest()
                )
            )
        created = _complete_run(app.state.support_events, owner)
        run_id = created["run_id"]

        generated = client.post(
            f"/api/v2/runs/{run_id}/reports",
            headers=headers,
            json={"operation_key": "api-export-1"},
        )
        assert generated.status_code == 201, generated.text
        assert generated.json()["version"] == 1
        repeated = client.post(
            f"/api/v2/runs/{run_id}/reports",
            headers=headers,
            json={"operation_key": "api-export-1"},
        )
        assert repeated.status_code == 200
        assert repeated.json()["version"] == 1

        listing = client.get(f"/api/v2/runs/{run_id}/reports", headers=headers)
        assert listing.status_code == 200
        assert listing.json()[0]["version"] == 1
        markdown = client.get(
            f"/api/v2/runs/{run_id}/reports/1/download?format=md", headers=headers
        )
        assert markdown.status_code == 200
        assert markdown.headers["content-type"].startswith("text/markdown")
        assert "Worker manual" in markdown.text
        html = client.get(
            f"/api/v2/runs/{run_id}/reports/1/download?format=html", headers=headers
        )
        assert html.status_code == 200
        assert html.headers["content-type"].startswith("text/html")
        assert "&lt;script&gt;" in html.text

        other = client.post(
            "/api/v1/auth/register",
            json={"username": uuid4().hex, "password": "other-report-password"},
        )
        other_headers = {"Authorization": "Bearer " + other.json()["token"]}
        assert client.get(f"/api/v2/runs/{run_id}/reports", headers=other_headers).status_code == 404
        assert client.get(
            f"/api/v2/runs/{run_id}/reports/1/download?format=md", headers=other_headers
        ).status_code == 404
