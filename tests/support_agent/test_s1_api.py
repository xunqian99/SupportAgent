"""TC-S1-01/06: asynchronous source API and owner isolation."""

from fastapi.testclient import TestClient
from sqlalchemy import select

from techresearch.api import create_app
from techresearch.config import Settings
from techresearch.storage import SupportArtifact, SupportChunk
from techresearch.support.ingestion import IngestionService


def client(session_factory, tmp_path):
    config = Settings(
        database_url="postgresql+psycopg://research:research@127.0.0.1:55433/research_test",
        data_dir=str(tmp_path / "legacy"),
        cors_origins=["http://testserver"],
    )
    return TestClient(create_app(config, session_factory))


def register(client, username):
    response = client.post("/api/v1/auth/register", json={"username": username, "password": "password-123456"})
    assert response.status_code == 200
    return response.json()["token"]


def test_v2_source_import_returns_async_job_and_is_idempotent(session_factory, tmp_path):
    api = client(session_factory, tmp_path)
    token = register(api, "support-api-owner")
    body = {"uri": "self://api/queue", "title": "Queue", "text": "# Queue\n\nworker timeout", "media_type": "text/markdown"}
    headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "api-request-1"}
    first = api.post("/api/v2/sources", json=body, headers=headers)
    second = api.post("/api/v2/sources", json=body, headers=headers)
    assert first.status_code == 202 and second.status_code == 202
    assert first.json()["job_id"] == second.json()["job_id"]
    assert first.json()["status"] == "queued"
    status = api.get(f"/api/v2/ingestions/{first.json()['job_id']}", headers=headers)
    assert status.status_code == 200
    assert status.json()["version_id"] == first.json()["version_id"]


def test_v2_source_and_job_are_owner_scoped(session_factory, tmp_path):
    api = client(session_factory, tmp_path)
    owner = register(api, "support-api-owner-a")
    other = register(api, "support-api-owner-b")
    response = api.post(
        "/api/v2/sources",
        json={"uri": "self://api/private", "title": "Private", "text": "private", "media_type": "text/plain"},
        headers={"Authorization": f"Bearer {owner}", "Idempotency-Key": "private-1"},
    )
    job_id = response.json()["job_id"]
    assert api.get(f"/api/v2/ingestions/{job_id}", headers={"Authorization": f"Bearer {other}"}).status_code == 404
    assert api.get("/api/v2/sources", headers={"Authorization": f"Bearer {other}"}).json() == []
    assert api.get("/api/v2/sources", headers={"Authorization": f"Bearer {owner}"}).json()[0]["title"] == "Private"


def test_v2_cancel_and_retry_are_explicit(session_factory, tmp_path):
    api = client(session_factory, tmp_path)
    token = register(api, "support-api-cancel")
    headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "cancel-1"}
    response = api.post(
        "/api/v2/sources",
        json={"uri": "self://api/cancel", "title": "Cancel", "text": "cancel", "media_type": "text/plain"},
        headers=headers,
    )
    job_id = response.json()["job_id"]
    cancelled = api.post(f"/api/v2/ingestions/{job_id}/cancel", headers={"Authorization": f"Bearer {token}"})
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    retried = api.post(f"/api/v2/ingestions/{job_id}/retry", headers={"Authorization": f"Bearer {token}"})
    assert retried.status_code == 200
    assert retried.json()["job_id"] != job_id and retried.json()["status"] == "queued"


def test_v2_rejects_invalid_media_and_oversized_upload_before_enqueue(session_factory, tmp_path):
    api = client(session_factory, tmp_path)
    token = register(api, "support-api-validation")
    headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "invalid-1"}
    unsupported = api.post(
        "/api/v2/sources",
        json={"uri": "self://api/binary", "title": "Binary", "text": "x", "media_type": "application/octet-stream"},
        headers=headers,
    )
    assert unsupported.status_code == 422 and unsupported.json()["code"] == "unsupported_media_type"
    oversized = api.post(
        "/api/v2/sources",
        json={"uri": "self://api/large", "title": "Large", "text": "x" * (20 * 1024 * 1024 + 1), "media_type": "text/plain"},
        headers={**headers, "Idempotency-Key": "large-1"},
    )
    assert oversized.status_code == 413 and oversized.json()["code"] == "file_too_large"


def test_v2_original_endpoint_supports_authenticated_ranges(session_factory, tmp_path):
    api = client(session_factory, tmp_path)
    token = register(api, "support-api-range")
    headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "range-1"}
    imported = api.post(
        "/api/v2/sources",
        json={"uri": "self://api/original", "title": "Original", "text": "0123456789", "media_type": "text/plain"},
        headers=headers,
    ).json()
    service = IngestionService(session_factory, tmp_path / "support-agent")
    service.run(imported["job_id"])
    ranged = api.get(
        f"/api/v2/sources/{imported['source_id']}/versions/{imported['version_id']}/original",
        headers={"Authorization": f"Bearer {token}", "Range": "bytes=2-5"},
    )
    assert ranged.status_code == 206
    assert ranged.content == b"2345"
    assert ranged.headers["content-range"].startswith("bytes 2-5/")
    full = api.get(
        f"/api/v2/sources/{imported['source_id']}/versions/{imported['version_id']}/original",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert full.status_code == 200 and full.content == b"0123456789"


def test_v2_source_evidence_preview_is_versioned_and_owner_scoped(session_factory, tmp_path):
    api = client(session_factory, tmp_path)
    owner = register(api, "support-api-evidence-owner")
    other = register(api, "support-api-evidence-other")
    imported = api.post(
        "/api/v2/sources",
        json={
            "uri": "self://api/evidence",
            "title": "Evidence",
            "text": "# Queue\n\nworker timeout depends on socket_timeout.",
            "media_type": "text/markdown",
        },
        headers={"Authorization": f"Bearer {owner}", "Idempotency-Key": "evidence-1"},
    ).json()
    IngestionService(session_factory, tmp_path / "support-agent").run(imported["job_id"])

    versions = api.get(
        f"/api/v2/sources/{imported['source_id']}/versions",
        headers={"Authorization": f"Bearer {owner}"},
    )
    assert versions.status_code == 200
    assert versions.json()[0]["id"] == imported["version_id"]
    assert versions.json()[0]["status"] == "ready"
    assert versions.json()[0]["indexed_chunk_count"] == 0
    assert any(item["kind"] == "parsed" for item in versions.json()[0]["artifacts"])

    with session_factory() as session:
        parsed = session.scalar(
            select(SupportArtifact).where(
                SupportArtifact.version_id == imported["version_id"], SupportArtifact.kind == "parsed"
            )
        )
        chunk = session.scalar(select(SupportChunk).where(SupportChunk.version_id == imported["version_id"]))
        assert parsed is not None and chunk is not None
        parsed_id, chunk_id = parsed.id, chunk.id

    artifact = api.get(
        f"/api/v2/sources/{imported['source_id']}/artifacts/{parsed_id}",
        headers={"Authorization": f"Bearer {owner}"},
    )
    assert artifact.status_code == 200
    assert artifact.json()["artifact"]["kind"] == "parsed"
    assert artifact.json()["document"]["body"].startswith("Queue")

    preview = api.get(f"/api/v2/chunks/{chunk_id}", headers={"Authorization": f"Bearer {owner}"})
    assert preview.status_code == 200
    assert preview.json()["chunk"]["id"] == chunk_id
    assert preview.json()["citation"]["start"] < preview.json()["citation"]["end"]

    other_headers = {"Authorization": f"Bearer {other}"}
    assert api.get(
        f"/api/v2/sources/{imported['source_id']}/versions", headers=other_headers
    ).status_code == 404
    assert api.get(f"/api/v2/chunks/{chunk_id}", headers=other_headers).status_code == 404


def test_v2_multipart_upload_supports_pdf_and_validates_files(session_factory, tmp_path):
    api = client(session_factory, tmp_path)
    token = register(api, "support-api-upload")
    headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "upload-pdf-1"}
    payload = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n"
    first = api.post(
        "/api/v2/sources/upload",
        files={"file": ("worker手册.pdf", payload, "application/pdf")},
        headers=headers,
    )
    second = api.post(
        "/api/v2/sources/upload",
        files={"file": ("worker手册.pdf", payload, "application/pdf")},
        headers=headers,
    )
    assert first.status_code == 202 and second.status_code == 202
    assert first.json()["job_id"] == second.json()["job_id"]
    versions = api.get(
        f"/api/v2/sources/{first.json()['source_id']}/versions",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert versions.status_code == 200
    assert versions.json()[0]["media_type"] == "application/pdf"

    unsupported = api.post(
        "/api/v2/sources/upload",
        files={"file": ("manual.docx", b"PK\x03\x04", "application/octet-stream")},
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "upload-bad-1"},
    )
    assert unsupported.status_code == 422 and unsupported.json()["code"] == "unsupported_media_type"

    oversized = api.post(
        "/api/v2/sources/upload",
        files={"file": ("big.pdf", b"x" * (20 * 1024 * 1024 + 1), "application/pdf")},
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "upload-big-1"},
    )
    assert oversized.status_code == 413 and oversized.json()["code"] == "file_too_large"


def test_v2_conversation_auto_titles_first_message_and_supports_rename(session_factory, tmp_path):
    api = client(session_factory, tmp_path)
    owner = register(api, "support-conv-owner")
    other = register(api, "support-conv-other")
    headers = {"Authorization": f"Bearer {owner}"}

    created = api.post("/api/v2/conversations", json={"title": "新的技术研究"}, headers=headers)
    assert created.status_code == 201
    conv_id = created.json()["id"]

    sent = api.post(
        f"/api/v2/conversations/{conv_id}/messages",
        json={"content": "Celery worker 启动后一直不消费队列任务怎么排查？请结合超长上下文再说明下细节。", "client_message_id": "m-auto-1"},
        headers=headers,
    )
    assert sent.status_code == 202
    auto_title = sent.json()["conversation_title"]
    assert auto_title != "新的技术研究" and auto_title.endswith("...")

    listed = api.get("/api/v2/conversations", headers=headers).json()
    assert listed[0]["title"] == auto_title

    renamed = api.patch(
        f"/api/v2/conversations/{conv_id}",
        json={"title": "Celery 队列排查记录"},
        headers=headers,
    )
    assert renamed.status_code == 200 and renamed.json()["title"] == "Celery 队列排查记录"
    assert api.get(f"/api/v2/conversations/{conv_id}/snapshot", headers=headers).json()["conversation"]["title"] == "Celery 队列排查记录"

    assert api.patch(
        f"/api/v2/conversations/{conv_id}",
        json={"title": "   "},
        headers=headers,
    ).status_code == 409
    assert api.patch(
        f"/api/v2/conversations/{conv_id}",
        json={"title": "越权改名"},
        headers={"Authorization": f"Bearer {other}"},
    ).status_code == 404


def test_v2_source_delete_is_owner_scoped_and_allows_reupload(session_factory, tmp_path):
    api = client(session_factory, tmp_path)
    owner = register(api, "support-delete-owner")
    other = register(api, "support-delete-other")
    owner_headers = {"Authorization": f"Bearer {owner}"}

    uploaded = api.post(
        "/api/v2/sources/upload",
        files={"file": ("worker_note.md", b"# Worker\n\nheartbeat timeout", "text/markdown")},
        headers={**owner_headers, "Idempotency-Key": "del-upload-1"},
    )
    assert uploaded.status_code == 202
    source_id = uploaded.json()["source_id"]
    IngestionService(session_factory, tmp_path / "support-agent").run(uploaded.json()["job_id"])
    assert len(api.get("/api/v2/sources", headers=owner_headers).json()) == 1

    assert api.delete(f"/api/v2/sources/{source_id}", headers={"Authorization": f"Bearer {other}"}).status_code == 404
    deleted = api.delete(f"/api/v2/sources/{source_id}", headers=owner_headers)
    assert deleted.status_code == 200 and deleted.json()["deleted"] is True
    assert api.get("/api/v2/sources", headers=owner_headers).json() == []
    assert api.get(f"/api/v2/sources/{source_id}/versions", headers=owner_headers).status_code == 404

    reuploaded = api.post(
        "/api/v2/sources/upload",
        files={"file": ("worker_note.md", b"# Worker\n\nheartbeat timeout", "text/markdown")},
        headers={**owner_headers, "Idempotency-Key": "del-upload-2"},
    )
    assert reuploaded.status_code == 202
    assert len(api.get("/api/v2/sources", headers=owner_headers).json()) == 1


def test_v2_conversation_delete_blocks_active_run_and_cascades_finished_runs(session_factory, tmp_path):
    api = client(session_factory, tmp_path)
    owner = register(api, "support-conv-del-owner")
    other = register(api, "support-conv-del-other")
    owner_headers = {"Authorization": f"Bearer {owner}"}

    conv_id = api.post("/api/v2/conversations", json={"title": "待删会话"}, headers=owner_headers).json()["id"]
    sent = api.post(
        f"/api/v2/conversations/{conv_id}/messages",
        json={"content": "检查队列堆积", "client_message_id": "del-conv-msg-1"},
        headers=owner_headers,
    )
    assert sent.status_code == 202
    run_id = sent.json()["run_id"]

    assert api.delete(f"/api/v2/conversations/{conv_id}", headers={"Authorization": f"Bearer {other}"}).status_code == 404
    assert api.delete(f"/api/v2/conversations/{conv_id}", headers=owner_headers).status_code == 409

    assert api.post(f"/api/v2/runs/{run_id}/cancel", headers=owner_headers).status_code == 200
    assert api.post(f"/api/v2/runs/{run_id}/reports", json={}, headers=owner_headers).status_code == 201

    deleted = api.delete(f"/api/v2/conversations/{conv_id}", headers=owner_headers)
    assert deleted.status_code == 200 and deleted.json() == {"id": conv_id, "deleted": True}
    assert api.get("/api/v2/conversations", headers=owner_headers).json() == []
    assert api.get(f"/api/v2/conversations/{conv_id}/snapshot", headers=owner_headers).status_code == 409
    assert api.delete(f"/api/v2/conversations/{conv_id}", headers=owner_headers).status_code == 404
