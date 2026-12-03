"""R01: a local, clearly labelled sample pack makes the demo self-contained."""

from uuid import uuid4

from fastapi.testclient import TestClient


def test_sample_pack_import_is_idempotent_and_does_not_require_user_documents(session_factory, tmp_path):
    from techresearch.api import create_app
    from techresearch.config import Settings

    app = create_app(Settings(data_dir=str(tmp_path)), session_factory)
    with TestClient(app) as client:
        registered = client.post(
            "/api/v1/auth/register",
            json={"username": uuid4().hex, "password": "sample-pack-password"},
        )
        headers = {"Authorization": "Bearer " + registered.json()["token"]}
        first = client.post("/api/v2/sample-pack/import", headers=headers)
        assert first.status_code == 202, first.text
        assert first.json()["jobs"]
        second = client.post("/api/v2/sample-pack/import", headers=headers)
        assert second.status_code == 202
        assert [job["version_id"] for job in first.json()["jobs"]] == [
            job["version_id"] for job in second.json()["jobs"]
        ]
