"""TC-S6-01: publish reviewed declarations without destroying operator files.

All reviewed metadata comes from an explicitly labelled, in-memory test fixture.
The saved unsigned review packet is only read and is never signed or rewritten.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from techresearch.support import review_finalize

from .test_s6_review_finalize import SOURCE_PACKET, reviewed_packet


@pytest.fixture
def publication(tmp_path):
    original = SOURCE_PACKET.read_bytes()
    source_packet = json.loads(original)
    return SimpleNamespace(
        packet=reviewed_packet(source_packet),
        source_packet=source_packet,
        original=original,
        output=tmp_path / "reviewed",
        parent=tmp_path,
    )


def publish(publication):
    return review_finalize.write_reviewed_packet(
        publication.packet,
        publication.output,
        source_packet=publication.source_packet,
    )


def test_existing_output_wins_before_review_validation_or_source_access(tmp_path, monkeypatch):
    output = tmp_path / "operator-output"
    output.mkdir()
    marker = output / "operator-owned.txt"
    marker.write_bytes(b"keep operator evidence")

    def forbidden(*args, **kwargs):
        pytest.fail("existing output must be rejected before review validation")

    monkeypatch.setattr(review_finalize, "validate_reviewed_packet", forbidden)
    with pytest.raises(FileExistsError):
        review_finalize.write_reviewed_packet(None, output, source_packet=None)
    assert marker.read_bytes() == b"keep operator evidence"
    assert set(output.iterdir()) == {marker}


def test_staging_write_failure_does_not_create_output_or_leave_owned_staging(
    publication, monkeypatch,
):
    open_path = Path.open
    original_error = OSError("fixture staging write failure")

    def fail_review_markdown(path, *args, **kwargs):
        if path.name == "review.md" and path.parent != publication.output:
            raise original_error
        return open_path(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_review_markdown)
    with pytest.raises(OSError) as raised:
        publish(publication)
    assert raised.value is original_error
    assert not publication.output.exists()
    assert list(publication.parent.iterdir()) == []
    assert SOURCE_PACKET.read_bytes() == publication.original


def test_publish_failure_removes_only_owned_files_and_preserves_operator_additions(
    publication, monkeypatch,
):
    replace = review_finalize.os.link
    marker = publication.output / "operator-owned.txt"
    original_error = OSError("fixture publish failure")

    def fail_after_first_publication(source, destination):
        if Path(destination) == publication.output / "review.md":
            marker.write_bytes(b"concurrent operator evidence")
            raise original_error
        return replace(source, destination)

    monkeypatch.setattr(review_finalize.os, "link", fail_after_first_publication)
    with pytest.raises(OSError) as raised:
        publish(publication)
    assert raised.value is original_error
    assert marker.read_bytes() == b"concurrent operator evidence"
    assert {path.name for path in publication.output.iterdir()} == {marker.name}
    assert set(publication.parent.iterdir()) == {publication.output}
    assert SOURCE_PACKET.read_bytes() == publication.original


def test_output_creation_race_does_not_delete_the_winning_publishers_files(
    publication, monkeypatch,
):
    mkdir = Path.mkdir
    marker = publication.output / "other-publisher.txt"

    def competing_mkdir(path, *args, **kwargs):
        if path == publication.output and not kwargs.get("exist_ok", False):
            mkdir(path)
            marker.write_bytes(b"another publisher owns this directory")
            raise FileExistsError("fixture competing publisher won")
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", competing_mkdir)
    with pytest.raises(FileExistsError):
        publish(publication)
    assert marker.read_bytes() == b"another publisher owns this directory"
    assert {path.name for path in publication.output.iterdir()} == {marker.name}
    assert set(publication.parent.iterdir()) == {publication.output}


def test_failed_publication_preserves_an_operator_replacement_of_a_published_file(
    publication, monkeypatch,
):
    replace = review_finalize.os.link
    replacement = publication.output / "packet.json"
    original_error = OSError("fixture failure after operator replaced published packet")

    def replace_packet_before_failure(source, destination):
        if Path(destination) == publication.output / "review.md":
            replacement.write_bytes(b"operator replacement: no longer owned by this writer")
            raise original_error
        return replace(source, destination)

    monkeypatch.setattr(review_finalize.os, "link", replace_packet_before_failure)
    with pytest.raises(OSError) as raised:
        publish(publication)
    assert raised.value is original_error
    assert replacement.read_bytes() == b"operator replacement: no longer owned by this writer"
    assert {path.name for path in publication.output.iterdir()} == {replacement.name}
    assert set(publication.parent.iterdir()) == {publication.output}


def test_cleanup_failure_cannot_replace_the_original_publication_error(
    publication, monkeypatch,
):
    replace = review_finalize.os.link
    unlink = Path.unlink
    original_error = OSError("fixture original publication error")

    def fail_publication(source, destination):
        if Path(destination) == publication.output / "review.md":
            raise original_error
        return replace(source, destination)

    def fail_staging_cleanup(path, *args, **kwargs):
        if path.name == "review.md" and path.parent != publication.output:
            raise PermissionError("fixture secondary cleanup error")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_finalize.os, "link", fail_publication)
    monkeypatch.setattr(Path, "unlink", fail_staging_cleanup)
    with pytest.raises(OSError) as raised:
        publish(publication)
    assert raised.value is original_error
    assert not (publication.output / "manifest.json").exists()
    assert not (publication.output / "packet.json").exists()
    assert SOURCE_PACKET.read_bytes() == publication.original


def test_publication_never_overwrites_a_concurrently_added_output_file(publication, monkeypatch):
    replace = review_finalize.os.link
    occupied = publication.output / "review.md"

    def occupy_next_file(source, destination):
        if Path(destination) == publication.output / "packet.json":
            occupied.write_bytes(b"operator created before next publication")
        return replace(source, destination)

    monkeypatch.setattr(review_finalize.os, "link", occupy_next_file)
    with pytest.raises(FileExistsError):
        publish(publication)
    assert occupied.read_bytes() == b"operator created before next publication"
    assert not (publication.output / "manifest.json").exists()


def test_changed_published_content_cannot_receive_a_success_manifest(publication, monkeypatch):
    replace = review_finalize.os.link
    replaced = publication.output / "packet.json"

    def modify_after_publication(source, destination):
        result = replace(source, destination)
        if Path(destination) == publication.output / "review.md":
            replaced.write_bytes(b"operator replacement before manifest commit")
        return result

    monkeypatch.setattr(review_finalize.os, "link", modify_after_publication)
    with pytest.raises((OSError, ValueError)):
        publish(publication)
    assert not (publication.output / "manifest.json").exists()
    assert replaced.read_bytes() == b"operator replacement before manifest commit"


def test_success_publishes_manifest_last_with_real_hashes_and_unchanged_inputs(
    publication, monkeypatch,
):
    replace = review_finalize.os.link
    published = []
    packet_before = deepcopy(publication.packet)
    source_before = deepcopy(publication.source_packet)

    def observe_publication(source, destination):
        destination = Path(destination)
        if destination.parent == publication.output:
            assert not (publication.output / "manifest.json").exists()
            if destination.name == "manifest.json":
                assert (publication.output / "packet.json").is_file()
                assert (publication.output / "review.md").is_file()
            published.append(destination.name)
        return replace(source, destination)

    monkeypatch.setattr(review_finalize.os, "link", observe_publication)
    assert publish(publication) == publication.output
    assert published == ["packet.json", "review.md", "manifest.json"]
    assert {path.name for path in publication.output.iterdir()} == set(published)
    manifest = json.loads((publication.output / "manifest.json").read_bytes())
    assert manifest["status"] == "reviewed"
    assert manifest["human_reviewed"] is True
    assert manifest["packet_fingerprint"] == publication.packet["fingerprint"]
    assert set(manifest["files"]) == {"packet.json", "review.md"}
    for name, identity in manifest["files"].items():
        content = (publication.output / name).read_bytes()
        assert identity == {
            "sha256": hashlib.sha256(content).hexdigest(),
            "byte_size": len(content),
        }
    assert publication.packet == packet_before
    assert publication.source_packet == source_before
    assert SOURCE_PACKET.read_bytes() == publication.original
    assert set(publication.parent.iterdir()) == {publication.output}


def test_review_summary_contains_the_actual_decisions_evidence_and_gaps(publication):
    publish(publication)
    summary = (publication.output / "review.md").read_text(encoding="utf-8")
    for case in publication.packet["cases"]:
        assert case["id"] in summary and case["review_decision"] in summary
        assert case["reviewer"] in summary and case["review_notes"] in summary
        for review in case["point_reviews"]:
            assert review["point"] in summary
            assert all(chunk_id in summary for chunk_id in review["chunk_ids"])
            if review["gap"]:
                assert review["gap"] in summary
