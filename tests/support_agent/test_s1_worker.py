"""TC-S1-01/05: SupportAgent jobs are dispatched through the durable outbox."""

from types import SimpleNamespace

from techresearch import worker


def test_support_ingest_task_delegates_to_persistent_service(monkeypatch, tmp_path):
    calls = []

    class FakeService:
        def __init__(self, sessions, root):
            calls.append((sessions, root))

        def run(self, job_id):
            return SimpleNamespace(id=job_id, status="ready")

    config = SimpleNamespace(data_dir=str(tmp_path / "legacy"))
    monkeypatch.setattr(worker, "settings", lambda: config)
    monkeypatch.setattr(worker, "make_sessions", lambda current: "sessions")
    monkeypatch.setattr(worker, "IngestionService", FakeService)
    result = worker.support_ingest.run("job-1")
    assert result == {"job_id": "job-1", "status": "ready"}
    assert calls == [("sessions", tmp_path / "support-agent")]


def test_support_ingest_builds_vector_index_when_api_key_present(monkeypatch, tmp_path):
    indexed = []

    class FakeService:
        def __init__(self, sessions, root):
            pass

        def run(self, job_id):
            return SimpleNamespace(id=job_id, owner_id="owner-1", version_id="ver-1", status="ready")

    class FakeRetrieval:
        async def index_version(self, owner_id, version_id, provider):
            indexed.append((owner_id, version_id, provider))
            return {"version_id": version_id, "status": "ready"}

    config = SimpleNamespace(data_dir=str(tmp_path / "legacy"), dashscope_api_key="test-key")
    monkeypatch.setattr(worker, "settings", lambda: config)
    monkeypatch.setattr(worker, "make_sessions", lambda current: "sessions")
    monkeypatch.setattr(worker, "IngestionService", FakeService)
    monkeypatch.setattr(worker, "Bailian", lambda current: f"bailian:{current.dashscope_api_key}")
    monkeypatch.setattr(worker.SupportRetrievalService, "from_config", classmethod(lambda cls, s, c: FakeRetrieval()))

    result = worker.support_ingest.run("job-2")
    assert result == {"job_id": "job-2", "status": "ready"}
    assert indexed == [("owner-1", "ver-1", "bailian:test-key")]
