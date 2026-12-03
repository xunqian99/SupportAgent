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
