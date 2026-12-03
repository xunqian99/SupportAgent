"""Admission API behavior with explicit offline seams; no broker claim."""

from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from techresearch.supportlab_api import LabTaskService, create_api_app
from techresearch.supportlab_storage import LabTaskError


@pytest.fixture
def api():
    calls = []

    class Store:
        row = None
        fail_admit = False
        fail_get = False
        fail_published = False

        def admit(self, request_id, text):
            calls.append(("admit", request_id, text))
            if self.fail_admit:
                raise RuntimeError("postgresql://private-user:private-pass@db/private")
            if self.row is not None and self.row["input_text"] != text:
                raise LabTaskError("request_conflict", "相同请求对应不同文本")
            if self.row is None:
                self.row = {"id": str(uuid4()), "request_id": request_id, "input_text": text,
                    "status": "accepted", "publication_state": "pending", "result": None}
            return deepcopy(self.row)

        def get(self, task_id):
            if self.fail_get:
                raise RuntimeError("postgresql://private-user:private-pass@db/private")
            if not self.row or self.row["id"] != task_id:
                raise LabTaskError("not_found", "任务不存在")
            return deepcopy(self.row)

        def mark_publication(self, task_id, state):
            calls.append(("mark", task_id, state))
            if self.fail_published and state == "published":
                raise RuntimeError("private commit response lost")
            self.row["publication_state"] = state
            return deepcopy(self.row)

    class Publisher:
        fail = False
        race = False

        def publish(self, task_id):
            calls.append(("publish", task_id))
            if self.race:
                store.row.update(status="completed", result={"processed_text": "结果"})
            if self.fail:
                raise RuntimeError("redis://private-user:private-pass@broker/0")

    store, publisher = Store(), Publisher()
    service = LabTaskService(store, publisher)
    client = TestClient(create_api_app(service))
    return SimpleNamespace(store=store, publisher=publisher, service=service, client=client,
                           calls=calls, request_id=str(uuid4()), text="任务😀Straße")


def post(f, **changes):
    return f.client.post("/tasks", json={"request_id": f.request_id, "text": f.text, **changes})


def test_publish_is_after_durable_admission_and_before_202(api):
    response = post(api)
    assert response.status_code == 202
    value = response.json()
    assert value["id"] == api.store.row["id"] and value["publication_state"] == "published"
    assert [call[0] for call in api.calls] == ["admit", "publish", "mark"]


def test_broker_failure_is_unknown_503_and_same_request_can_retry(api):
    api.publisher.fail = True
    response = post(api)
    assert response.status_code == 503
    assert api.store.row["publication_state"] == "unknown"
    task_id = api.store.row["id"]
    assert "private" not in response.text and "redis://" not in response.text
    api.publisher.fail = False
    assert post(api).json()["id"] == task_id
    assert [call[1] for call in api.calls if call[0] == "publish"] == [task_id, task_id]


def test_publish_succeeded_but_marker_commit_failed_does_not_return_false_202(api):
    api.store.fail_published = True
    response = post(api)
    assert response.status_code == 503 and "private" not in response.text
    assert len([call for call in api.calls if call[0] == "publish"]) == 1
    original = api.store.row["id"]
    api.store.fail_published = False
    assert post(api).json()["id"] == original


def test_worker_finishing_before_publish_marker_cannot_be_regressed(api):
    api.publisher.race = True
    response = post(api)
    assert response.status_code == 202
    assert response.json()["status"] == "completed" and response.json()["result"] == {"processed_text": "结果"}


@pytest.mark.parametrize("status", ["accepted", "running", "completed", "failed"])
def test_duplicate_confirmed_or_executed_request_keeps_identity_without_republish(api, status):
    first = post(api)
    assert first.status_code == 202
    api.store.row["status"] = status
    if status != "accepted":
        api.store.row["publication_state"] = "unknown"
    before = deepcopy(api.store.row)
    response = post(api)
    assert response.status_code == 202 and response.json() == before
    assert len([call for call in api.calls if call[0] == "publish"]) == 1


def test_same_request_with_different_text_conflicts(api):
    assert post(api).status_code == 202
    assert post(api, text="changed input").status_code == 409
    assert len([call for call in api.calls if call[0] == "publish"]) == 1


@pytest.mark.parametrize("changes", [{"text": " "}, {"text": "\x00"}, {"text": "x" * 2001},
                                      {"text": 42}, {"request_id": "not-a-uuid"}, {"url": "http://elsewhere/work"},
                                      {"queue": "celery"}, {"scenario": "F01"}])
def test_invalid_input_never_reaches_store_or_publisher(api, changes):
    assert post(api, **changes).status_code == 422
    assert api.calls == []


def test_database_failure_before_admission_has_safe_503_and_no_publish(api):
    api.store.fail_admit = True
    response = post(api)
    assert response.status_code == 503 and "private" not in response.text
    assert not any(call[0] == "publish" for call in api.calls)


def test_task_get_reads_store_and_reports_safe_404_and_database_unavailable(api):
    assert api.client.get("/tasks/" + str(uuid4())).status_code == 404
    assert post(api).status_code == 202
    response = api.client.get("/tasks/" + api.store.row["id"])
    assert response.status_code == 200 and response.json() == api.store.row
    api.store.fail_get = True
    failed = api.client.get("/tasks/" + api.store.row["id"])
    assert failed.status_code == 503 and "private" not in failed.text


def test_health_only_claims_process_liveness_and_does_not_require_database(api):
    api.store.fail_admit = api.store.fail_get = True
    response = api.client.get("/health")
    assert response.status_code == 200 and response.json() == {"status": "alive", "service": "supportlab-api"}
    assert api.calls == []
