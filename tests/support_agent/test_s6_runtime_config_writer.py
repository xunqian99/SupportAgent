"""Runtime v2 config publication must commit once without overwriting evidence.

All declarations are synthetic fixtures. Only root executes these filesystem
fault tests; they never configure a model, connect a database, or sign cases.
"""

from __future__ import annotations

import json
import os
import tempfile
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

import pytest

from .test_s6_runtime_binding import assemble, bound_parts


def configured():
    return assemble(*bound_parts())


def publish(config, path):
    from techresearch.support.experiment_config_v2 import write_bound_runtime_config

    return write_bound_runtime_config(config, path)


def test_runtime_config_writer_publishes_the_validated_input_and_preserves_the_caller(tmp_path):
    value = configured()
    before = deepcopy(value)
    output = tmp_path / "runtime.json"
    assert publish(value, output) == output
    assert json.loads(output.read_text(encoding="utf-8")) == value == before
    assert {path.name for path in tmp_path.iterdir()} == {output.name}


def test_runtime_config_writer_never_replaces_an_existing_operator_file(tmp_path):
    output = tmp_path / "runtime.json"
    output.write_bytes(b"operator-owned, not even JSON")
    before = output.stat()
    with pytest.raises(FileExistsError):
        publish(configured(), output)
    assert output.read_bytes() == b"operator-owned, not even JSON"
    assert output.stat().st_mtime_ns == before.st_mtime_ns
    assert {path.name for path in tmp_path.iterdir()} == {output.name}


def test_runtime_config_writer_concurrent_destination_winner_keeps_its_bytes(tmp_path, monkeypatch):
    output = tmp_path / "runtime.json"
    link = os.link
    calls = []

    def competing_link(source, destination, *args, **kwargs):
        source, destination = Path(source), Path(destination)
        calls.append((source, destination))
        assert source.parent == output.parent
        assert source.is_file() and not output.exists()
        output.write_bytes(b"another process published first")
        return link(source, destination, *args, **kwargs)

    monkeypatch.setattr(os, "link", competing_link)
    with pytest.raises(FileExistsError):
        publish(configured(), output)
    assert calls and output.read_bytes() == b"another process published first"
    assert {path.name for path in tmp_path.iterdir()} == {output.name}


def test_runtime_config_writer_staging_write_failure_never_publishes_a_partial_file(
    tmp_path, monkeypatch,
):
    output = tmp_path / "runtime.json"
    named_temporary_file = tempfile.NamedTemporaryFile
    primary = OSError("fixture disk write failure")

    @contextmanager
    def failing_temporary_file(*args, **kwargs):
        with named_temporary_file(*args, **kwargs) as stream:
            class FailingWrite:
                def __getattr__(self, name):
                    return getattr(stream, name)

                def write(self, raw):
                    stream.write(raw[:8])
                    raise primary

            yield FailingWrite()

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", failing_temporary_file)
    with pytest.raises(OSError) as caught:
        publish(configured(), output)
    assert caught.value is primary
    assert not output.exists() and list(tmp_path.iterdir()) == []


def test_runtime_config_writer_fsync_failure_cannot_commit_and_cleans_its_temporary_file(
    tmp_path, monkeypatch,
):
    output = tmp_path / "runtime.json"
    primary = OSError("fixture disk flush failure")

    def fail_fsync(descriptor):
        raise primary

    monkeypatch.setattr(os, "fsync", fail_fsync)
    with pytest.raises(OSError) as caught:
        publish(configured(), output)
    assert caught.value is primary
    assert not output.exists() and list(tmp_path.iterdir()) == []


def test_runtime_config_writer_secondary_cleanup_error_preserves_the_primary_error(
    tmp_path, monkeypatch,
):
    output = tmp_path / "runtime.json"
    primary = OSError("fixture primary publication failure")
    unlink = Path.unlink

    def fail_link(source, destination, *args, **kwargs):
        raise primary

    def fail_temporary_cleanup(path, *args, **kwargs):
        if path.parent == output.parent and path.name != output.name:
            raise PermissionError("fixture secondary cleanup failure")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "link", fail_link)
    monkeypatch.setattr(Path, "unlink", fail_temporary_cleanup)
    with pytest.raises(OSError) as caught:
        publish(configured(), output)
    assert caught.value is primary and not output.exists()


def test_runtime_config_writer_cleanup_error_after_commit_does_not_report_failure(
    tmp_path, monkeypatch,
):
    output = tmp_path / "runtime.json"
    unlink = Path.unlink
    value = configured()

    def fail_temporary_cleanup(path, *args, **kwargs):
        if path.parent == output.parent and path.name != output.name:
            raise PermissionError("fixture cleanup failure after successful publication")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_temporary_cleanup)
    assert publish(value, output) == output
    assert json.loads(output.read_text(encoding="utf-8")) == value


def test_runtime_config_writer_fsyncs_same_volume_staging_before_atomic_commit(tmp_path, monkeypatch):
    output = tmp_path / "runtime.json"
    fsync, link = os.fsync, os.link
    events = []

    def observe_fsync(descriptor):
        assert not output.exists()
        events.append("fsync")
        return fsync(descriptor)

    def observe_link(source, destination, *args, **kwargs):
        source, destination = Path(source), Path(destination)
        assert events and events[-1] == "fsync"
        assert source.parent == destination.parent == output.parent
        assert source.stat().st_dev == output.parent.stat().st_dev
        assert json.loads(source.read_text(encoding="utf-8")) == configured()
        assert not output.exists()
        events.append("link")
        return link(source, destination, *args, **kwargs)

    monkeypatch.setattr(os, "fsync", observe_fsync)
    monkeypatch.setattr(os, "link", observe_link)
    assert publish(configured(), output) == output
    assert events == ["fsync", "link"]


@pytest.mark.parametrize("invalid", [None, {}, {"schema_version": "support-retrieval-experiment-config-v1"}])
def test_invalid_runtime_config_never_creates_a_destination_or_staging(tmp_path, invalid):
    output = tmp_path / "runtime.json"
    with pytest.raises(ValueError):
        publish(invalid, output)
    assert not output.exists() and list(tmp_path.iterdir()) == []
