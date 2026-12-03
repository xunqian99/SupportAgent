"""A committed result bundle survives failures of temporary-file cleanup.

Only post-commit cleanup faults are injected here. Pre-commit fsync/link
failures and no-overwrite behavior are covered by the existing writer tests.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .test_s6_result_manifest import publish, result_value


def _assert_committed(output, expected):
    assert {path.name for path in output.iterdir()} == {"result.json", "manifest.json"}
    raw = (output / "result.json").read_bytes()
    assert json.loads(raw) == expected
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["files"]["result.json"] == {
        "sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw),
    }


def test_committed_bundle_survives_temporary_manifest_unlink_failure(tmp_path, monkeypatch):
    output = tmp_path / "committed-unlink"
    value = result_value()
    real_unlink = Path.unlink
    cleanup_failures = []

    def unlink(path, *args, **kwargs):
        if (path.name == "manifest.json" and path.parent.parent == tmp_path
                and path.parent.name.startswith(f".{output.name}.")):
            if not cleanup_failures:
                _assert_committed(output, value)
            cleanup_failures.append(path)
            raise OSError("controlled post-commit temporary-manifest cleanup failure")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    assert publish(value, output) == output
    assert cleanup_failures, "The fault must happen after the final manifest was published"
    _assert_committed(output, value)


def test_committed_bundle_survives_staging_directory_cleanup_failure(tmp_path, monkeypatch):
    output = tmp_path / "committed-rmdir"
    value = result_value()
    real_rmdir = Path.rmdir
    cleanup_failures = []

    def rmdir(path, *args, **kwargs):
        if path.parent == tmp_path and path.name.startswith(f".{output.name}."):
            if not cleanup_failures:
                _assert_committed(output, value)
            cleanup_failures.append(path)
            raise OSError("controlled post-commit staging-directory cleanup failure")
        return real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "rmdir", rmdir)
    assert publish(value, output) == output
    assert cleanup_failures, "The fault must happen after the final manifest was published"
    _assert_committed(output, value)
