"""Operator delay files: strict bytes, fixed identity and atomic publication.

These are filesystem contracts, not evidence of an actual five-second HTTP
delay or of the later journal/binding control layer.
"""

import json
import os
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest

from techresearch.supportlab_delay import DelayConfigError, DelayFile

PRIVATE = "private-host-path-and-error-must-not-escape"


def payload(instance_id, delay_ms=0, **updates):
    return {
        "schema_version": "supportlab-delay-v1",
        "instance_id": instance_id,
        "delay_ms": delay_ms,
    } | updates


def encoded(instance_id, delay_ms=0, **updates):
    return json.dumps(payload(instance_id, delay_ms, **updates), separators=(",", ":")).encode()


def prepared(tmp_path):
    instance_id = uuid4().hex
    directory = tmp_path / "runtime"
    item = DelayFile(directory, instance_id)
    item.create()
    return item, directory / "delay.json", instance_id


def assert_error(code, function, *args):
    with pytest.raises(DelayConfigError) as error:
        function(*args)
    assert error.value.code == code
    assert PRIVATE not in str(error.value)
    return error.value


def symlink_or_skip(link: Path, target: Path, *, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError:
        pytest.skip("Native symlink permission unavailable; requires separate Linux file gate")


def test_create_initializes_only_a_complete_zero_config(tmp_path):
    item, path, instance_id = prepared(tmp_path)
    assert json.loads(path.read_bytes()) == payload(instance_id)
    assert item.read() == 0 and type(item.read()) is int
    assert {entry.name for entry in path.parent.iterdir()} == {"delay.json"}


def test_create_is_exclusive_and_does_not_reset_an_existing_fault(tmp_path):
    item, path, _ = prepared(tmp_path)
    item.set(5000)
    before = path.read_bytes(), path.stat().st_mtime_ns
    assert_error("delay_exists", item.create)
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert item.read() == 5000


def test_competing_creates_publish_exactly_one_complete_file(tmp_path):
    instance_id = uuid4().hex
    directory, barrier = tmp_path / "runtime", Barrier(2)

    def create():
        barrier.wait(timeout=5)
        try:
            DelayFile(directory, instance_id).create()
            return "created"
        except DelayConfigError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(create) for _ in range(2)]
        results = [future.result(timeout=5) for future in futures]
    assert sorted(results) == ["created", "delay_exists"]
    assert json.loads((directory / "delay.json").read_bytes()) == payload(instance_id)
    assert {entry.name for entry in directory.iterdir()} == {"delay.json"}


def test_same_reader_observes_zero_fault_and_reset_without_recreation(tmp_path):
    item, path, instance_id = prepared(tmp_path)
    item.set(5000)
    assert item.read() == 5000
    assert json.loads(path.read_bytes()) == payload(instance_id, 5000)
    item.set(0)
    assert item.read() == 0
    assert json.loads(path.read_bytes()) == payload(instance_id)


@pytest.mark.parametrize("operation", ["read", "set"])
def test_missing_config_does_not_create_a_default_or_directory(tmp_path, operation):
    directory = tmp_path / "not-created"
    item = DelayFile(directory, uuid4().hex)
    assert_error("delay_config_missing", getattr(item, operation), *([5000] if operation == "set" else []))
    assert not directory.exists()


def test_unpublished_temporary_file_is_not_treated_as_configuration(tmp_path):
    directory = tmp_path / "runtime"
    directory.mkdir()
    temporary = directory / ".delay-unpublished.tmp"
    temporary.write_bytes(encoded(uuid4().hex, 5000))
    before = temporary.read_bytes()
    assert_error("delay_config_missing", DelayFile(directory, uuid4().hex).read)
    assert temporary.read_bytes() == before


@pytest.mark.parametrize("instance_id", ["A" * 32, "../outside", "a" * 31, True])
def test_invalid_instance_cannot_create_files(tmp_path, instance_id):
    directory = tmp_path / "not-created"
    assert_error("delay_path_invalid", lambda: DelayFile(directory, instance_id).create())
    assert not directory.exists()


@pytest.mark.parametrize("kind", ["relative", "root", "parent_component"])
def test_directory_must_be_absolute_non_root_without_parent_components(tmp_path, kind):
    directory = {
        "relative": Path("relative-delay-test"),
        "root": Path(tmp_path.anchor),
        "parent_component": tmp_path / "child" / ".." / "runtime",
    }[kind]
    assert_error("delay_path_invalid", lambda: DelayFile(directory, uuid4().hex).read())
    assert not (tmp_path / "child").exists()


@pytest.mark.parametrize("invalid_text", ["\x00", "\ud800"])
def test_invalid_directory_text_is_a_safe_configuration_error(tmp_path, invalid_text):
    directory = str(tmp_path / PRIVATE) + invalid_text
    error = assert_error("delay_path_invalid", lambda: DelayFile(directory, uuid4().hex).read())
    assert str(tmp_path) not in str(error)


@pytest.mark.parametrize(
    "kind",
    ["broken_json", "invalid_utf8", "bom", "array", "extra", "missing", "schema", "duplicate", "nan"],
)
def test_untrusted_json_is_rejected_without_rewriting_it(tmp_path, kind):
    item, path, instance_id = prepared(tmp_path)
    bodies = {
        "broken_json": b"{",
        "invalid_utf8": b"\xff",
        "bom": b"\xef\xbb\xbf" + encoded(instance_id),
        "array": b"[]",
        "extra": encoded(instance_id, instruction=PRIVATE),
        "missing": json.dumps({"schema_version": "supportlab-delay-v1", "instance_id": instance_id}).encode(),
        "schema": encoded(instance_id, schema_version="supportlab-delay-v2"),
        "duplicate": encoded(instance_id)[:-1] + b',"delay_ms":5000}',
        "nan": encoded(instance_id).replace(b'"delay_ms":0', b'"delay_ms":NaN'),
    }
    path.write_bytes(bodies[kind])
    assert_error("delay_config_invalid", item.read)
    assert path.read_bytes() == bodies[kind]


@pytest.mark.parametrize("delay_ms", [False, 0.0, "5000", None, 1])
def test_read_and_set_require_exact_allowed_integer_values(tmp_path, delay_ms):
    item, path, instance_id = prepared(tmp_path)
    before = path.read_bytes()
    assert_error("delay_config_invalid", item.set, delay_ms)
    assert path.read_bytes() == before
    path.write_bytes(encoded(instance_id, delay_ms))
    assert_error("delay_config_invalid", item.read)


@pytest.mark.parametrize("size", [1024, 1025])
def test_complete_utf8_byte_limit_includes_json_whitespace(tmp_path, size):
    item, path, instance_id = prepared(tmp_path)
    raw = encoded(instance_id)
    path.write_bytes(b" " * (size - len(raw)) + raw)
    assert path.stat().st_size == size
    if size == 1024:
        assert item.read() == 0
    else:
        assert_error("delay_config_invalid", item.read)


def test_another_instance_cannot_read_or_overwrite_existing_configuration(tmp_path):
    _, path, _ = prepared(tmp_path)
    other = DelayFile(path.parent, uuid4().hex)
    before = path.read_bytes(), path.stat().st_mtime_ns
    assert_error("delay_config_invalid", other.read)
    assert_error("delay_config_invalid", other.set, 5000)
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_directory_instead_of_config_is_refused_without_touching_its_contents(tmp_path):
    directory = tmp_path / "runtime"
    path = directory / "delay.json"
    path.mkdir(parents=True)
    child = path / "preserve.txt"
    child.write_text(PRIVATE)
    item = DelayFile(directory, uuid4().hex)
    assert_error("delay_path_invalid", item.read)
    assert_error("delay_path_invalid", item.set, 5000)
    assert child.read_text() == PRIVATE


@pytest.mark.parametrize("kind", ["directory", "ancestor", "file"])
def test_visible_links_cannot_redirect_reads_or_writes(tmp_path, kind):
    outside = tmp_path / "outside"
    outside.mkdir()
    instance_id = uuid4().hex
    if kind == "file":
        directory = tmp_path / "runtime"
        directory.mkdir()
        target = outside / "config.json"
        target.write_bytes(encoded(instance_id))
        symlink_or_skip(directory / "delay.json", target)
    else:
        linked = tmp_path / "linked"
        symlink_or_skip(linked, outside, directory=True)
        directory = linked if kind == "directory" else linked / "nested"
        target = outside / "delay.json"
        target.write_bytes(encoded(instance_id))
    before = {entry.relative_to(outside): entry.read_bytes() for entry in outside.rglob("*") if entry.is_file()}
    for method, arguments in (("read", ()), ("set", (5000,)), ("create", ())):
        assert_error(
            "delay_path_invalid",
            lambda selected_method=method, selected_arguments=arguments: getattr(
                DelayFile(directory, instance_id), selected_method,
            )(*selected_arguments),
        )
    assert {entry.relative_to(outside): entry.read_bytes() for entry in outside.rglob("*") if entry.is_file()} == before


def test_multiple_hard_links_are_refused_and_outside_bytes_remain_unchanged(tmp_path):
    item, path, _ = prepared(tmp_path)
    outside = tmp_path / "outside.json"
    assert path.is_file(), "a missing fixture file is a failure, not missing hard-link support"
    try:
        os.link(path, outside)
    except OSError:
        pytest.skip("Hard links unavailable on this test filesystem")
    before = outside.read_bytes()
    assert_error("delay_path_invalid", item.read)
    assert_error("delay_path_invalid", item.set, 5000)
    assert outside.read_bytes() == before and path.read_bytes() == before


@pytest.mark.skipif(os.name != "posix", reason="Native FIFO boundary requires POSIX file gate")
def test_fifo_config_is_rejected_without_blocking_a_real_process(tmp_path):
    directory = tmp_path / "runtime"
    directory.mkdir()
    os.mkfifo(directory / "delay.json")
    program = (
        "import sys\n"
        "from techresearch.supportlab_delay import DelayFile,DelayConfigError\n"
        "try:\n"
        " DelayFile(sys.argv[1],sys.argv[2]).read()\n"
        "except DelayConfigError as error:\n"
        " print(error.code)\n"
        "else:\n"
        " raise AssertionError('FIFO was accepted')\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", program, str(directory), uuid4().hex],
        capture_output=True, text=True, timeout=3, check=False,
    )
    assert result.returncode == 0 and result.stdout.strip() == "delay_path_invalid"


def test_failed_initial_durable_write_does_not_publish_or_leave_temp_files(tmp_path, monkeypatch):
    directory = tmp_path / "runtime"
    item = DelayFile(directory, uuid4().hex)

    def fail_sync(descriptor):
        raise OSError(PRIVATE)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail_sync)
        assert_error("delay_storage_error", item.create)
    assert not (directory / "delay.json").exists()
    assert not directory.exists() or not list(directory.iterdir())


@pytest.mark.parametrize("close_failure", [False, True])
def test_stream_open_failure_releases_descriptor_and_temp_even_if_close_reports_error(
    tmp_path, monkeypatch, close_failure,
):
    directory = tmp_path / "runtime"
    item = DelayFile(directory, uuid4().hex)
    real_close, closed = os.close, []

    def fail_open(*args, **kwargs):
        raise OSError(PRIVATE)

    def close(descriptor):
        real_close(descriptor)
        closed.append(descriptor)
        if close_failure:
            raise OSError(PRIVATE)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fdopen", fail_open)
        patch.setattr(os, "close", close)
        assert_error("delay_storage_error", item.create)
    assert len(closed) == 1
    assert not directory.exists() or not list(directory.iterdir())


@pytest.mark.parametrize("failure", ["sync", "replace"])
def test_failure_before_replace_preserves_original_bytes_and_cleans_temp(tmp_path, monkeypatch, failure):
    item, path, _ = prepared(tmp_path)
    before = path.read_bytes(), path.stat().st_mtime_ns

    def fail(*args, **kwargs):
        raise OSError(PRIVATE)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync" if failure == "sync" else "replace", fail)
        assert_error("delay_storage_error", item.set, 5000)
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert item.read() == 0
    assert {entry.name for entry in path.parent.iterdir()} == {"delay.json"}


def test_replace_boundary_sees_complete_new_file_and_retains_old_until_publication(tmp_path, monkeypatch):
    item, path, instance_id = prepared(tmp_path)
    replace, witnessed = os.replace, []

    def observe_replace(source, destination, *args, **kwargs):
        assert Path(destination) == path
        assert json.loads(path.read_bytes()) == payload(instance_id)
        assert json.loads(Path(source).read_bytes()) == payload(instance_id, 5000)
        witnessed.append(True)
        return replace(source, destination, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", observe_replace)
        item.set(5000)
    assert witnessed == [True] and item.read() == 5000
    assert {entry.name for entry in path.parent.iterdir()} == {"delay.json"}


@pytest.mark.skipif(os.name != "posix", reason="Directory fsync guarantee is POSIX-specific")
def test_sync_failure_after_replace_reports_error_without_claiming_old_value(tmp_path, monkeypatch):
    item, path, instance_id = prepared(tmp_path)
    sync = os.fsync

    def fail_directory_sync(descriptor):
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError(PRIVATE)
        return sync(descriptor)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail_directory_sync)
        assert_error("delay_storage_error", item.set, 5000)
    assert json.loads(path.read_bytes()) == payload(instance_id, 5000)
    assert item.read() == 5000
    assert {entry.name for entry in path.parent.iterdir()} == {"delay.json"}
