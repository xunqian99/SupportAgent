"""L4e live-fixture filesystem boundaries; no database or provider is used.

These tests cover the acceptance driver's output and source-tree guards, not
the product review service. Link cases use actual local links when supported.
"""

from __future__ import annotations

import importlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def driver(monkeypatch):
    project = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(project / "tests/live"))
    return importlib.import_module("support_current_review_check")


@pytest.fixture
def directories(driver, tmp_path, monkeypatch):
    allowed = tmp_path / "artifacts" / "support-agent" / "S6"
    origin = allowed / "historical-import"
    indexed = allowed / "historical-index"
    data_root = allowed / "current-source-volume"
    for path in (origin, indexed, data_root):
        path.mkdir(parents=True)
    monkeypatch.setattr(driver, "ORIGIN", origin)
    monkeypatch.setattr(driver, "INDEX_ORIGIN", indexed)
    return allowed, origin, indexed, data_root


def checked_output(driver, directories, requested):
    allowed, origin, indexed, data_root = directories
    return driver.guard_output_directory(
        requested,
        allowed=allowed,
        protected_roots=(origin, indexed, data_root),
    )


def test_fresh_s6_sibling_output_is_accepted_without_creating_it(driver, directories):
    allowed, _, _, _ = directories
    requested = allowed / "current-review-new"
    assert checked_output(driver, directories, requested) == requested.resolve()
    assert not requested.exists()


@pytest.mark.parametrize("protected", ["import", "index", "source-volume"])
def test_fresh_output_below_historical_or_actual_source_root_is_rejected(driver, directories, protected):
    _, origin, indexed, data_root = directories
    root = {"import": origin, "index": indexed, "source-volume": data_root}[protected]
    requested = root / "not-covered-by-old-checksums" / "new-export"
    assert not requested.exists()
    with pytest.raises(ValueError):
        checked_output(driver, directories, requested)
    assert not requested.exists()


@pytest.mark.parametrize("kind", ["s6-root", "outside", "existing-file", "existing-directory"])
def test_invalid_output_scope_or_existing_destination_is_rejected(driver, directories, kind):
    allowed, _, _, _ = directories
    if kind == "s6-root":
        requested = allowed
    elif kind == "outside":
        requested = allowed.parent / "elsewhere" / "new-export"
    elif kind == "existing-file":
        requested = allowed / "occupied.txt"
        requested.write_text("preserve", encoding="utf-8")
    else:
        requested = allowed / "occupied-directory"
        requested.mkdir()
    with pytest.raises(ValueError):
        checked_output(driver, directories, requested)
    if kind == "existing-file":
        assert requested.read_text(encoding="utf-8") == "preserve"


def test_source_tree_inventory_detects_an_unlisted_file_and_its_removal(driver, tmp_path):
    root = tmp_path / "source-data"
    root.mkdir()
    (root / "saved.bin").write_bytes(b"existing saved source")
    before = driver.data_tree_inventory(root)
    added = root / "not-in-artifact-or-checksum-record.bin"
    added.write_bytes(b"new unregistered source data")
    after_add = driver.data_tree_inventory(root)
    assert after_add != before
    assert driver.data_tree_inventory(root) == after_add
    added.unlink()
    assert driver.data_tree_inventory(root) != after_add


def test_source_tree_inventory_detects_new_empty_directories(driver, tmp_path):
    root = tmp_path / "source-data"
    root.mkdir()
    before = driver.data_tree_inventory(root)
    (root / "empty-parent" / "empty-leaf").mkdir(parents=True)
    after = driver.data_tree_inventory(root)
    assert after != before
    assert driver.data_tree_inventory(root) == after


def test_source_tree_inventory_hashes_bytes_even_if_size_and_mtime_are_restored(driver, tmp_path):
    root = tmp_path / "source-data"
    root.mkdir()
    source = root / "same-size.bin"
    source.write_bytes(b"first")
    original_stat = source.stat()
    before = driver.data_tree_inventory(root)
    source.write_bytes(b"other")
    os.utime(source, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    assert source.stat().st_size == original_stat.st_size
    assert source.stat().st_mtime_ns == original_stat.st_mtime_ns
    assert driver.data_tree_inventory(root) != before


def local_link(path, target, *, directory=False):
    try:
        path.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        pytest.skip(f"Actual local symlink creation unavailable: {type(exc).__name__}")


@pytest.mark.parametrize("directory", [False, True])
def test_source_tree_inventory_records_links_without_following_external_targets(driver, tmp_path, directory):
    root = tmp_path / "source-data"
    root.mkdir()
    external = tmp_path / "external"
    if directory:
        external.mkdir()
        content = external / "outside-source.bin"
    else:
        content = external
    content.write_bytes(b"outside-original")
    before = driver.data_tree_inventory(root)
    link = root / "external-link"
    local_link(link, external, directory=directory)
    with_link = driver.data_tree_inventory(root)
    assert with_link != before
    content.write_bytes(b"outside-modified-and-longer")
    assert driver.data_tree_inventory(root) == with_link
    link.unlink()
    assert driver.data_tree_inventory(root) != with_link


def test_source_tree_inventory_records_a_dangling_link(driver, tmp_path):
    root = tmp_path / "source-data"
    root.mkdir()
    before = driver.data_tree_inventory(root)
    local_link(root / "dangling", tmp_path / "target-does-not-exist")
    after = driver.data_tree_inventory(root)
    assert after != before
    assert driver.data_tree_inventory(root) == after


def test_failure_cleanup_still_attempts_disposal_when_pool_reports_a_leak(driver, tmp_path, monkeypatch):
    observed = []
    engine = SimpleNamespace(pool=SimpleNamespace(checkedout=lambda: 1),
                             dispose=lambda: observed.append("dispose"))
    acceptance = driver.CurrentReviewAcceptance(None, tmp_path)
    acceptance.engine = engine

    def fail_before_database():
        raise ValueError("isolated fixture failure")

    monkeypatch.setattr(acceptance, "exercise", fail_before_database)
    assert acceptance.run() == 1
    assert observed == ["dispose"]
    assert acceptance.result["status"] == "failed"
    assert acceptance.result["connections_disposed"] is False
