"""Immutable private delay bindings: exact versions, safe paths and storage.

These contracts use explicit temporary host files. They do not establish an
actual Docker mount, F04 timeout or the later versioned control journal.
"""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from hashlib import sha256
from threading import Barrier
from uuid import uuid4

import pytest

from techresearch.supportlab_delay_binding import (
    DelayBinding,
    DelayBindingStore,
    binding_bytes,
    binding_fingerprint,
    directory_identity,
    native_directory,
)
from techresearch.supportlab_manifest import LabControlError

PRIVATE = "private-binding-storage-detail-must-not-escape"


def binding(tmp_path, **updates):
    directory = tmp_path / "runtime"
    directory.mkdir(exist_ok=True)
    facts = directory.stat()
    values = {
        "schema_version": "supportlab-delay-binding-v1",
        "instance_id": uuid4().hex,
        "manifest_sha256": "a" * 64,
        "daemon_id": "binding-test-daemon",
        "downstream_id": "b" * 64,
        "runtime_directory": str(directory),
        "directory_device": facts.st_dev,
        "directory_inode": facts.st_ino,
        "mount_source": str(directory),
        "mount_destination": "/app/supportlab-delay",
        "mount_type": "bind",
        "read_only": True,
        "created_at": datetime(2026, 11, 24, tzinfo=UTC),
    }
    return DelayBinding.model_validate(values | updates)


def canonical(item):
    return json.dumps(
        item.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8") + b"\n"


def location(root, item):
    return root / item.instance_id / "delay-binding-v1.json"


def rejected(code, operation, *arguments):
    with pytest.raises(LabControlError) as error:
        operation(*arguments)
    assert error.value.code == code
    assert PRIVATE not in str(error.value)
    return error.value


def symlink_or_skip(link, target, *, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314 or error.errno in {1, 13, 38, 95}:
            pytest.skip("Native symlink permission unavailable; requires separate Linux file gate")
        raise


def test_model_shape_validation_does_not_create_runtime_directory(tmp_path):
    item = binding(tmp_path)
    missing = tmp_path / "not-created-by-model"
    values = item.model_dump() | {"runtime_directory": str(missing), "mount_source": str(missing)}
    checked = DelayBinding.model_validate(values)
    assert checked.runtime_directory == str(missing) and not missing.exists()


@pytest.mark.parametrize(
    "field,value",
    [
        ("directory_device", True),
        ("directory_inode", 0),
        ("read_only", 1),
        ("read_only", False),
        ("mount_type", "volume"),
        ("mount_destination", "/app/supportlab-delay/delay.json"),
        ("created_at", datetime(2026, 11, 24, tzinfo=timezone(timedelta(hours=8)))),
        ("extra_instruction", PRIVATE),
    ],
)
def test_binding_model_rejects_coercion_permission_changes_and_unknown_fields(tmp_path, field, value):
    values = binding(tmp_path).model_dump() | {field: value}
    with pytest.raises(ValueError) as error:
        DelayBinding.model_validate(values)
    assert PRIVATE not in str(error.value)


@pytest.mark.parametrize("kind", ["relative", "root", "parent", "nul", "unicode", "unc"])
def test_native_directory_refuses_unsafe_or_non_native_shapes_without_writes(tmp_path, kind):
    value = {
        "relative": "relative-binding-runtime",
        "root": tmp_path.anchor,
        "parent": str(tmp_path / "child" / ".." / "runtime"),
        "nul": str(tmp_path / PRIVATE) + "\x00",
        "unicode": str(tmp_path / PRIVATE) + "\ud800",
        "unc": "\\\\unverified-server\\share\\runtime",
    }[kind]
    rejected("delay_binding_mismatch", native_directory, value)
    assert not (tmp_path / "child").exists()


def test_directory_identity_is_actual_and_refuses_regular_files(tmp_path):
    directory = tmp_path / "runtime"
    directory.mkdir()
    facts = directory.stat()
    assert native_directory(directory) == directory
    assert directory_identity(directory) == (facts.st_dev, facts.st_ino)
    regular = tmp_path / "not-a-directory"
    regular.write_bytes(b"preserve")
    rejected("delay_binding_mismatch", directory_identity, regular)
    assert regular.read_bytes() == b"preserve"


def test_binding_hash_names_the_exact_canonical_persisted_version(tmp_path):
    item = binding(tmp_path)
    expected = canonical(item)
    assert binding_bytes(item) == expected
    assert binding_fingerprint(item) == sha256(expected).hexdigest()
    assert expected.endswith(b"\n") and json.loads(expected) == item.model_dump(mode="json")


def test_store_publishes_complete_canonical_binding_and_reloads_it(tmp_path):
    item = binding(tmp_path)
    root = tmp_path / "private-control"
    store = DelayBindingStore(root)
    result = store.save(item)
    target = location(root, item)
    assert result == target and target.read_bytes() == canonical(item)
    assert store.load(item.instance_id).model_dump(mode="json") == item.model_dump(mode="json")
    assert {path.name for path in target.parent.iterdir()} == {"delay-binding-v1.json"}


def test_duplicate_save_never_overwrites_or_adopts_a_new_binding(tmp_path):
    item = binding(tmp_path)
    store = DelayBindingStore(tmp_path / "control")
    target = store.save(item)
    before = target.read_bytes(), target.stat().st_mtime_ns
    changed = item.model_copy(update={"manifest_sha256": "c" * 64})
    rejected("delay_binding_exists", store.save, changed)
    assert (target.read_bytes(), target.stat().st_mtime_ns) == before


def test_two_publishers_produce_one_complete_binding(tmp_path):
    item = binding(tmp_path)
    root, barrier = tmp_path / "control", Barrier(2)

    def publish():
        barrier.wait(timeout=5)
        try:
            DelayBindingStore(root).save(item)
            return "saved"
        except LabControlError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(publish) for _ in range(2)]
        results = [future.result(timeout=5) for future in futures]
    assert sorted(results) == ["delay_binding_exists", "saved"]
    assert location(root, item).read_bytes() == canonical(item)
    assert {path.name for path in location(root, item).parent.iterdir()} == {"delay-binding-v1.json"}


def test_save_revalidates_model_copy_before_creating_private_files(tmp_path):
    item = binding(tmp_path).model_copy(update={"directory_inode": True})
    root = tmp_path / "not-created"
    rejected("delay_binding_invalid", DelayBindingStore(root).save, item)
    assert not root.exists()


def test_missing_binding_is_not_implicitly_created(tmp_path):
    root = tmp_path / "not-created"
    rejected("delay_binding_missing", DelayBindingStore(root).load, uuid4().hex)
    assert not root.exists()


def test_instance_path_cannot_escape_control_root(tmp_path):
    root = tmp_path / "not-created"
    rejected("control_path_invalid", DelayBindingStore(root).load, "../outside")
    assert not root.exists()


@pytest.mark.parametrize("kind", ["broken", "duplicate", "noncanonical", "oversize"])
def test_loaded_bytes_must_be_valid_strict_and_exactly_canonical(tmp_path, kind):
    item = binding(tmp_path)
    root = tmp_path / "control"
    target = location(root, item)
    target.parent.mkdir(parents=True)
    raw = canonical(item)
    bodies = {
        "broken": b"{",
        "duplicate": raw.rstrip()[:-1] + b',"read_only":true}\n',
        "noncanonical": b" " + raw,
        "oversize": b"x" * 16385,
    }
    target.write_bytes(bodies[kind])
    rejected("delay_binding_invalid", DelayBindingStore(root).load, item.instance_id)
    assert target.read_bytes() == bodies[kind]


def test_saved_binding_must_belong_to_the_requested_instance(tmp_path):
    item = binding(tmp_path)
    requested = uuid4().hex
    root = tmp_path / "control"
    target = root / requested / "delay-binding-v1.json"
    target.parent.mkdir(parents=True)
    target.write_bytes(canonical(item))
    rejected("delay_binding_mismatch", DelayBindingStore(root).load, requested)


@pytest.mark.parametrize("kind", ["runtime", "control_root", "binding_file"])
def test_links_cannot_redirect_directory_checks_or_binding_storage(tmp_path, kind):
    item = binding(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "preserve.json"
    sentinel.write_bytes(canonical(item))
    before = sentinel.read_bytes(), sentinel.stat().st_mtime_ns
    if kind == "runtime":
        linked = tmp_path / "linked-runtime"
        symlink_or_skip(linked, outside, directory=True)
        rejected("delay_binding_mismatch", directory_identity, linked)
    elif kind == "control_root":
        linked = tmp_path / "linked-control"
        symlink_or_skip(linked, outside, directory=True)
        rejected("control_path_invalid", DelayBindingStore(linked).save, item)
        assert {path.name for path in outside.iterdir()} == {"preserve.json"}
    else:
        root = tmp_path / "control"
        target = location(root, item)
        target.parent.mkdir(parents=True)
        symlink_or_skip(target, sentinel)
        rejected("control_path_invalid", DelayBindingStore(root).load, item.instance_id)
    assert (sentinel.read_bytes(), sentinel.stat().st_mtime_ns) == before


def test_multiple_hard_links_cannot_alias_private_binding(tmp_path):
    item = binding(tmp_path)
    store = DelayBindingStore(tmp_path / "control")
    target = store.save(item)
    assert target.is_file()
    outside = tmp_path / "outside-binding.json"
    try:
        os.link(target, outside)
    except OSError as error:
        if error.errno in {1, 13, 38, 95}:
            pytest.skip("Hard links unavailable on this filesystem")
        raise
    before = outside.read_bytes()
    rejected("control_path_invalid", store.load, item.instance_id)
    assert outside.read_bytes() == before and target.read_bytes() == before


def test_directory_instead_of_binding_is_rejected_and_preserved(tmp_path):
    item = binding(tmp_path)
    root = tmp_path / "control"
    target = location(root, item)
    target.mkdir(parents=True)
    sentinel = target / "preserve.txt"
    sentinel.write_text(PRIVATE)
    rejected("control_path_invalid", DelayBindingStore(root).load, item.instance_id)
    assert sentinel.read_text() == PRIVATE


def test_initial_fsync_failure_publishes_nothing_and_cleans_owned_temp(tmp_path, monkeypatch):
    item = binding(tmp_path)
    root = tmp_path / "control"

    def fail_sync(descriptor):
        raise OSError(PRIVATE)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail_sync)
        rejected("control_storage_error", DelayBindingStore(root).save, item)
    assert not root.exists() or not [path for path in root.rglob("*") if path.is_file()]


@pytest.mark.parametrize("close_failure", [False, True])
def test_stream_open_failure_attempts_descriptor_and_temp_cleanup(tmp_path, monkeypatch, close_failure):
    item = binding(tmp_path)
    root = tmp_path / "control"
    real_close, closed = os.close, []

    def fail_open(*arguments, **keywords):
        raise OSError(PRIVATE)

    def close(descriptor):
        real_close(descriptor)
        closed.append(descriptor)
        if close_failure:
            raise OSError(PRIVATE)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fdopen", fail_open)
        patch.setattr(os, "close", close)
        rejected("control_storage_error", DelayBindingStore(root).save, item)
    assert len(closed) == 1
    assert not root.exists() or not [path for path in root.rglob("*") if path.is_file()]
