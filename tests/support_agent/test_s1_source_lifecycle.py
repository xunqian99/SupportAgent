"""Source identity, API read costs, chat availability and nonblocking SSE."""

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from starlette.requests import Request

from techresearch.api import create_app
from techresearch.config import Settings
from techresearch.storage import SupportArtifact, SupportChunk, SupportSourceVersion
from techresearch.support.events import SupportEventStore
from techresearch.support.ingestion import IngestionError, IngestionService
from techresearch.support.retrieval import SupportRetrievalService

from .test_s1_api import register


@pytest.fixture
def library(session_factory, tmp_path, support_sizing_counter):
    config = Settings(_env_file=None, data_dir=str(tmp_path / "raw"), dashscope_api_key="test-only")
    with TestClient(create_app(config, session_factory)) as api:
        api.headers["Authorization"] = "Bearer " + register(api, uuid4().hex)
        yield api, IngestionService(session_factory, tmp_path / "support-agent", counter=support_sizing_counter)


def upload(api, filename="a.txt", content=b"shared document", **kwargs):
    return api.post("/api/v2/sources/upload", files={"file": (filename, content, "text/plain")}, **kwargs)


def test_implicit_key_is_source_scoped_and_reupload_restores_visibility(library):
    api, service = library
    a = upload(api).json()
    service.run(a["job_id"])
    assert upload(api).json()["job_id"] == a["job_id"]
    assert upload(api, "b.txt").json()["source_id"] != a["source_id"]
    other = api.post("/api/v2/sources", json={
        "uri": "self://test", "title": "test", "text": "shared document", "media_type": "text/plain",
    }).json()
    assert other["source_id"] != a["source_id"]
    assert api.delete("/api/v2/sources/" + a["source_id"]).is_success
    assert upload(api).status_code == 202
    sources = api.get("/api/v2/sources").json()
    assert len(sources) == 3
    assert any(s["current_version_id"] == a["version_id"] for s in sources)


def test_explicit_key_cannot_replay_another_uri_or_media_type(library):
    api, _ = library
    headers = {"Idempotency-Key": "same"}
    assert upload(api, headers=headers).status_code == 202
    assert upload(api, "b.txt", headers=headers).status_code == 409
    assert api.post("/api/v2/sources", headers=headers, json={
        "uri": "local:a.txt", "title": "a.txt", "text": "shared document", "media_type": "text/markdown",
    }).status_code == 409


def test_different_format_has_a_distinct_failed_import_without_mutating_version(library, users):
    _, service = library
    common = (users[0], "self://format", "A", b"text")
    original = service.create_job(*common, "text/plain", idempotency_key="first")
    service.run(original.id)
    conflict = service.create_job(*common, "text/markdown", idempotency_key="second")
    assert conflict.status == "failed" and conflict.error_code == "media_type_conflict"
    assert service.create_job(*common, "text/markdown", idempotency_key="second").id == conflict.id
    assert service.get_source(users[0], original.source_id).current_version_id == original.version_id
    with pytest.raises(IngestionError, match="原始资料格式"):
        service.retry(users[0], conflict.id)


def test_concurrent_creation_has_one_identity(library, users):
    _, service = library
    barrier = threading.Barrier(4)

    def create(_):
        barrier.wait(timeout=5)
        return service.create_job(users[0], "self://one", "A", b"A", "text/plain", idempotency_key="one").id

    with ThreadPoolExecutor(4) as pool:
        assert len(set(pool.map(create, range(4)))) == 1


def test_raw_bytes_matching_earlier_normalized_text_cannot_break_enqueue(library, users):
    _, service = library
    a = service.create_job(users[0], "self://x", "A", b"first\r\nsecond", "text/plain", idempotency_key="a")
    service.run(a.id)
    b = service.create_job(users[0], "self://x", "B", b"first\nsecond", "text/plain", idempotency_key="b")
    with pytest.raises(IngestionError) as caught:
        service.run(b.id)
    assert caught.value.code == "normalized_content_conflict"


def test_read_ranges_only_read_requested_bytes_and_recheck_visibility(library, users, monkeypatch):
    _, service = library
    job = service.create_job(users[0], "self://range", "R", b"0123456789", "text/plain", idempotency_key="r")
    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", lambda _: pytest.fail("loading the entire original"))
        assert service.read_original(users[0], job.source_id, job.version_id, 4, 7) == b"456"
    service.delete_source(users[0], job.source_id)
    with pytest.raises(IngestionError, match="不存在"):
        service.read_original(users[0], job.source_id, job.version_id, 4, 7)


def test_bounded_version_and_chunk_queries(session_factory, library):
    api, service = library
    for i in range(5):
        job = upload(api, content=str(i).encode()).json()
        service.run(job["job_id"])
    with session_factory() as session:
        chunk = session.scalar(select(SupportChunk.id).where(SupportChunk.version_id == job["version_id"]))
    engine = session_factory.kw["bind"]
    queries = []

    def record(_conn, _cursor, sql, *_):
        if sql.startswith("SELECT") and "support_" in sql:
            queries.append(sql)

    event.listen(engine, "before_cursor_execute", record)
    try:
        versions = api.get("/api/v2/sources/" + job["source_id"] + "/versions").json()
        assert len(versions) == 5
        assert all([a["kind"] for a in v["artifacts"]] == ["original", "parsed"] for v in versions)
        assert len(queries) <= 3
        queries.clear()
        data = api.get("/api/v2/chunks/" + chunk).json()
        assert data["source"]["id"] == job["source_id"] and data["chunk"]["text"] == "4"
        assert len(queries) == 1
        assert "support_chunks.embedding," not in queries[0] and "support_chunks.terms" not in queries[0]
    finally:
        event.remove(engine, "before_cursor_execute", record)


def test_retrieval_status_is_for_current_profile_and_version(library, session_factory):
    api, service = library
    job = upload(api).json()
    url = "/api/v2/sources"

    def check(expected):
        assert api.get(url).json()[0]["retrieval_status"] == expected
        assert api.get(url + "/" + job["source_id"] + "/versions").json()[0]["retrieval_status"] == expected

    check("pending")
    service.run(job["job_id"])
    check("keyword_only")
    for model, status in (("old", "profile_mismatch"), ("text-embedding-v4", "chat_ready")):
        with session_factory.begin() as session:
            version = session.get(SupportSourceVersion, job["version_id"])
            version.index_status = "ready"
            version.embedding_profile = {**SupportRetrievalService.profile, "model": model}
        check(status)
    with TestClient(create_app(Settings(_env_file=None, dashscope_api_key=""), session_factory)) as no_key:
        response = no_key.get(url, headers={"Authorization": api.headers["Authorization"]})
        assert response.json()[0]["retrieval_status"] == "model_unconfigured"


def test_modified_snapshot_is_not_published_as_verified_content(library, session_factory):
    api, service = library
    job = upload(api).json()
    service.run(job["job_id"])
    url = "/api/v2/sources/" + job["source_id"]
    with session_factory() as session:
        artifacts = session.scalars(select(SupportArtifact).where(
            SupportArtifact.version_id == job["version_id"],
        )).all()
    for artifact in artifacts:
        path = Path(artifact.path)
        raw = path.read_bytes()
        assert b"shared" in raw
        path.write_bytes(raw.replace(b"shared", b"edited"))
        assert api.get(url + "/artifacts/" + artifact.id).status_code == 422
    assert api.get(url + "/versions/" + job["version_id"] + "/original").status_code == 422


def test_index_request_does_not_charge_for_an_unexpected_version(library, monkeypatch):
    api, service = library
    job = upload(api).json()
    service.run(job["job_id"])

    calls = []

    async def unexpected(*args, **kwargs):
        calls.append(args)
        return {}

    monkeypatch.setattr(SupportRetrievalService, "index_version", unexpected)
    response = api.post("/api/v2/sources/" + job["source_id"] + "/index?expected_version_id=older")
    assert response.status_code == 409 and not calls


async def test_sse_loads_first_page_once_outside_event_loop(session_factory, users, monkeypatch):
    owner = users[0]
    store = SupportEventStore(session_factory)
    run = store.append_user_message(owner, "replay", "test", uuid4().hex)
    app = create_app(Settings(_env_file=None), session_factory)
    endpoint = next(route.endpoint for route in app.routes if route.path == "/api/v2/runs/{run_id}/events")
    threads = []
    original = SupportEventStore.event_page

    def page(*args, **kwargs):
        threads.append(threading.get_ident())
        return original(*args, **kwargs)

    monkeypatch.setattr(SupportEventStore, "event_page", page)
    request = Request({"type": "http", "method": "GET", "path": "/"})
    response = await endpoint(run["run_id"], owner, request, after_seq=0, last_event_id=0, once=True)
    assert len([chunk async for chunk in response.body_iterator]) == 1
    assert len(threads) == 1 and threading.get_ident() not in threads
