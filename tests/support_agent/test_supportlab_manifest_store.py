"""Host-only, immutable manifest publication and bounded loading."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest

from techresearch import supportlab_manifest as control


def manifest(**updates):
    value = {
        "schema_version": "supportlab-control-manifest-v1", "instance_id": uuid4().hex,
        "project": "supportlab-store-test", "environment_id": "supportlab",
        "owner_id": str(uuid4()), "queue": "supportlab.tasks", "worker_name": "supportlab@worker",
        "daemon_id": "fixture-daemon", "network_id": "f" * 64,
        "created_at": datetime.now(UTC).isoformat(),
        "resources": {role: {"container_id": format(i, "064x"), "image_id": "sha256:" + format(i + 20, "064x")}
                      for i, role in enumerate(("api", "mcp", "worker", "redis", "postgres", "downstream"), 1)},
    }
    return control.LabManifest.model_validate_json(json.dumps(value | updates))


def test_store_publishes_complete_manifest_and_can_reload_it(tmp_path):
    item = manifest()
    store = control.ManifestStore(tmp_path / "operator-control")
    store.save(item)
    path = tmp_path / "operator-control" / item.instance_id / "manifest.json"
    assert path.is_file()
    assert store.load(item.instance_id).model_dump(mode="json") == item.model_dump(mode="json")
    assert {p.relative_to(path.parent).as_posix() for p in path.parent.iterdir()} == {"manifest.json"}


def test_register_is_exclusive_even_when_content_is_identical(tmp_path):
    item = manifest()
    store = control.ManifestStore(tmp_path)
    store.save(item)
    path = tmp_path / item.instance_id / "manifest.json"
    before = path.read_bytes(), path.stat().st_mtime_ns
    with pytest.raises(control.LabControlError) as failure:
        store.save(item)
    assert failure.value.code == "manifest_exists"
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_competing_publishers_produce_one_complete_registration(tmp_path):
    item = manifest()
    barrier = Barrier(2)

    def publish():
        barrier.wait(timeout=5)
        try:
            control.ManifestStore(tmp_path).save(item)
            return "saved"
        except control.LabControlError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(publish) for _ in range(2)]
        results = [future.result(timeout=5) for future in futures]
    assert sorted(results) == ["manifest_exists", "saved"]
    assert control.ManifestStore(tmp_path).load(item.instance_id) == item


@pytest.mark.parametrize("instance", ["../outside", ".", "", "a" * 31, "A" * 32, True])
def test_store_rejects_invalid_instance_paths_without_creating_them(tmp_path, instance):
    store = control.ManifestStore(tmp_path / "new-root")
    with pytest.raises(control.LabControlError) as failure:
        store.load(instance)
    assert failure.value.code == "control_path_invalid"
    assert not (tmp_path / "new-root").exists()


def test_missing_load_does_not_create_a_fake_registration(tmp_path):
    with pytest.raises(control.LabControlError) as failure:
        control.ManifestStore(tmp_path / "missing").load(uuid4().hex)
    assert failure.value.code == "manifest_missing"
    assert not (tmp_path / "missing").exists()


def test_loaded_manifest_must_belong_to_requested_instance(tmp_path):
    item = manifest()
    requested = uuid4().hex
    folder = tmp_path / requested
    folder.mkdir()
    (folder / "manifest.json").write_text(item.model_dump_json(), encoding="utf-8")
    with pytest.raises(control.LabControlError) as failure:
        control.ManifestStore(tmp_path).load(requested)
    assert failure.value.code == "identity_mismatch"


@pytest.mark.parametrize("body", [b"{", b"x" * 65537, b'[]', b'\xff', b'{"instance_id":NaN}'])
def test_load_rejects_broken_or_oversized_files_safely(tmp_path, body):
    instance = uuid4().hex
    folder = tmp_path / instance
    folder.mkdir()
    (folder / "manifest.json").write_bytes(body)
    with pytest.raises(control.LabControlError) as failure:
        control.ManifestStore(tmp_path).load(instance)
    assert failure.value.code == "manifest_invalid"
    assert "NaN" not in str(failure.value)


def test_load_rejects_directory_instead_of_regular_file(tmp_path):
    instance = uuid4().hex
    (tmp_path / instance / "manifest.json").mkdir(parents=True)
    with pytest.raises(control.LabControlError) as failure:
        control.ManifestStore(tmp_path).load(instance)
    assert failure.value.code == "control_path_invalid"


def symlink_or_skip(link: Path, target: Path, *, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError:
        pytest.skip("Native symlink permission unavailable; Linux host gate checks links separately")


def test_control_root_symlink_is_rejected_before_writes(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    linked = tmp_path / "control"
    symlink_or_skip(linked, outside, directory=True)
    with pytest.raises(control.LabControlError) as failure:
        control.ManifestStore(linked).save(manifest())
    assert failure.value.code == "control_path_invalid" and not list(outside.iterdir())


def test_manifest_symlink_cannot_redirect_a_load(tmp_path):
    item = manifest()
    outside = tmp_path / "outside.json"
    outside.write_text(item.model_dump_json(), encoding="utf-8")
    folder = tmp_path / item.instance_id
    folder.mkdir()
    symlink_or_skip(folder / "manifest.json", outside)
    with pytest.raises(control.LabControlError) as failure:
        control.ManifestStore(tmp_path).load(item.instance_id)
    assert failure.value.code == "control_path_invalid"


def test_failed_durable_write_never_publishes_a_partial_manifest(tmp_path, monkeypatch):
    def fail_sync(descriptor):
        raise OSError("private-path-and-secret-must-not-escape")

    monkeypatch.setattr(os, "fsync", fail_sync)
    item = manifest()
    with pytest.raises(control.LabControlError) as failure:
        control.ManifestStore(tmp_path).save(item)
    assert failure.value.code == "control_storage_error"
    assert "private-path" not in str(failure.value)
    assert not list(tmp_path.rglob("*.json"))
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


def test_read_handle_close_failure_does_not_expose_private_filesystem_error(tmp_path, monkeypatch):
    item = manifest()
    store = control.ManifestStore(tmp_path)
    store.save(item)
    original_close = os.close

    def failed_close(descriptor):
        original_close(descriptor)
        raise OSError("private-filesystem-close-details")

    with monkeypatch.context() as patch:
        patch.setattr(os, "close", failed_close)
        with pytest.raises(control.LabControlError) as failure:
            store.load(item.instance_id)
    assert failure.value.code == "control_storage_error"
    assert "private-filesystem" not in str(failure.value)
    assert store.load(item.instance_id) == item
