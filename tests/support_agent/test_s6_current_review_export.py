"""L4e current review exports keep unsigned evidence and publish manifest last."""

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from threading import Barrier

import pytest

from techresearch.support import current_review

from .test_s6_current_review import build, sealed
from .test_s6_current_review import current_corpus as current_corpus

COVERAGE_NOTE = "覆盖备注：监听与路由的适用范围尚未人工核对。"


@pytest.fixture
def current_packet(current_corpus):
    cases = deepcopy(current_corpus["cases"])
    cases[0]["coverage_notes"] = [COVERAGE_NOTE]
    return build(current_corpus, cases=cases)


def test_current_export_retains_all_packet_fields_and_hashes_both_data_files(current_packet, tmp_path):
    before = deepcopy(current_packet)
    output = current_review.write_current_review_packet(current_packet, tmp_path / "current-review")
    assert output == tmp_path / "current-review"
    assert {path.name for path in output.iterdir()} == {"packet.json", "review.md", "manifest.json"}
    assert json.loads((output / "packet.json").read_text(encoding="utf-8")) == before
    assert current_packet == before
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == "support-current-review-manifest-v1"
    assert manifest["status"] == "unreviewed" and manifest["human_reviewed"] is False
    assert manifest["packet_fingerprint"] == current_packet["fingerprint"]
    assert manifest["snapshot_fingerprint"] == current_packet["snapshot"]["fingerprint"]
    assert manifest["index_snapshot_fingerprint"] == current_packet["index_snapshot"]["fingerprint"]
    assert manifest["import_fingerprints"] == [row["fingerprint"] for row in current_packet["import_records"]]
    assert manifest["alias_map_fingerprint"] == current_packet["alias_map"]["fingerprint"]
    assert set(manifest["files"]) == {"packet.json", "review.md"}
    for name, identity in manifest["files"].items():
        raw = (output / name).read_bytes()
        assert identity == {"sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw)}


def test_current_review_text_keeps_unsigned_gold_and_historical_job_limits(current_packet, tmp_path):
    output = current_review.write_current_review_packet(current_packet, tmp_path / "readable")
    text = (output / "review.md").read_text(encoding="utf-8")
    assert "未审核" in text and "gold" in text.lower()
    assert COVERAGE_NOTE in text
    assert "source_coverage_unreviewed" in text
    assert "not_verified_in_current_database" in text
    assert "diagnosis" in text  # The deliberately excluded case stays visible.
    for case in current_packet["cases"]:
        assert case["gold_bindings"] == case["expected_chunk_ids"] == []
        for group in case["source_bindings"]:
            for target in group["targets"]:
                assert target["historical_job_id"] in text
    saved = json.loads((output / "packet.json").read_text(encoding="utf-8"))
    assert saved["cases"][0]["coverage_notes"] == [COVERAGE_NOTE]


@pytest.mark.parametrize("kind", ["directory", "file"])
def test_existing_destination_is_preserved(current_packet, tmp_path, kind):
    output = tmp_path / "existing"
    if kind == "directory":
        output.mkdir()
        preserved = output / "operator-owned.txt"
    else:
        preserved = output
    preserved.write_bytes(b"original operator content")
    before = preserved.stat().st_mtime_ns
    with pytest.raises(FileExistsError):
        current_review.write_current_review_packet(current_packet, output)
    assert preserved.read_bytes() == b"original operator content"
    assert preserved.stat().st_mtime_ns == before
    if kind == "directory":
        assert list(output.iterdir()) == [preserved]


def test_destination_symlink_never_redirects_a_packet_export(current_packet, tmp_path):
    target = tmp_path / "operator-directory"
    target.mkdir()
    original = target / "operator-owned.txt"
    original.write_bytes(b"keep this")
    output = tmp_path / "linked-output"
    try:
        output.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Creating a symbolic link requires the local Windows privilege")
        raise
    with pytest.raises(FileExistsError):
        current_review.write_current_review_packet(current_packet, output)
    assert output.is_symlink()
    assert original.read_bytes() == b"keep this" and list(target.iterdir()) == [original]


def test_concurrent_exporters_publish_one_complete_packet_without_replacement(current_packet, tmp_path):
    output = tmp_path / "concurrent"
    start = Barrier(2)

    def publish():
        start.wait(timeout=5)
        try:
            return current_review.write_current_review_packet(current_packet, output)
        except FileExistsError:
            return "already-exists"

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda _: publish(), range(2)))
    assert results.count(output) == results.count("already-exists") == 1
    assert {path.name for path in output.iterdir()} == {"packet.json", "review.md", "manifest.json"}
    assert json.loads((output / "packet.json").read_text(encoding="utf-8")) == current_packet
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    for name, identity in manifest["files"].items():
        assert hashlib.sha256((output / name).read_bytes()).hexdigest() == identity["sha256"]


@pytest.mark.parametrize(
    "change",
    ["missing-imports", "missing-index", "missing-map", "selection", "targets", "diagnosis", "gold"],
)
def test_recomputed_outer_fingerprint_cannot_export_inconsistent_packet(current_packet, tmp_path, monkeypatch, change):
    packet = deepcopy(current_packet)
    if change == "missing-imports":
        packet.pop("import_records")
    elif change == "missing-index":
        packet.pop("index_snapshot")
    elif change == "missing-map":
        packet.pop("alias_map")
    elif change == "selection":
        packet["selection"]["selected_case_ids"] = ["boundary"]
    elif change == "targets":
        packet["cases"][0]["source_bindings"][0]["targets"] = []
    elif change == "diagnosis":
        packet["cases"][0]["category"] = "diagnosis"
    else:
        packet["cases"][0]["gold_bindings"] = [{"chunk_id": "preselected-gold"}]
    packet = sealed(packet)

    def unexpected_write(*args, **kwargs):
        pytest.fail("Packet validation must finish before any data file is written")

    monkeypatch.setattr(current_review, "_write_exclusive", unexpected_write, raising=False)
    output = tmp_path / "invalid"
    with pytest.raises(ValueError):
        current_review.write_current_review_packet(packet, output)
    assert not output.exists()


def test_manifest_is_visible_only_after_complete_packet_and_review(current_packet, tmp_path, monkeypatch):
    output = tmp_path / "manifest-last"
    monkeypatch.setattr(current_review, "os", os, raising=False)
    original_replace = os.replace
    committed = []

    def observe_replace(source, destination):
        destination = Path(destination)
        if destination.parent == output:
            if destination.name == "manifest.json":
                assert (output / "packet.json").is_file() and (output / "review.md").is_file()
                assert json.loads((output / "packet.json").read_text(encoding="utf-8")) == current_packet
            else:
                assert not (output / "manifest.json").exists()
            committed.append(destination.name)
        return original_replace(source, destination)

    monkeypatch.setattr(current_review.os, "replace", observe_replace)
    current_review.write_current_review_packet(current_packet, output)
    assert set(committed) == {"packet.json", "review.md", "manifest.json"}
    assert committed[-1] == "manifest.json"


def test_failed_staging_write_has_no_manifest_and_keeps_unowned_content(current_packet, tmp_path, monkeypatch):
    output = tmp_path / "failed-export"

    def reference_write(path, data):
        with Path(path).open("xb") as stream:
            stream.write(data)

    write_original = getattr(current_review, "_write_exclusive", reference_write)
    unknown_files = []

    def fail_second_data_file(path, data):
        if Path(path).name == "review.md":
            unknown = Path(path).parent / "operator-owned.txt"
            unknown.write_bytes(b"keep unknown content")
            unknown_files.append(unknown)
            raise OSError("explicit test-only disk failure")
        return write_original(path, data)

    monkeypatch.setattr(current_review, "_write_exclusive", fail_second_data_file, raising=False)
    with pytest.raises(OSError):
        current_review.write_current_review_packet(current_packet, output)
    assert not (output / "manifest.json").exists()
    assert unknown_files and all(path.read_bytes() == b"keep unknown content" for path in unknown_files)
    assert not any(path.name == "manifest.json" for path in tmp_path.rglob("manifest.json"))


def reseal_snapshot_chain(packet):
    """Reach structural validation after all dependent integrity hashes agree."""
    packet["snapshot"] = sealed(packet["snapshot"])
    packet["index_snapshot"]["corpus_snapshot_fingerprint"] = packet["snapshot"]["fingerprint"]
    packet["index_snapshot"] = sealed(packet["index_snapshot"])
    return sealed(packet)


@pytest.mark.parametrize(
    "change", ["source_id", "raw_hash", "artifacts", "missing_body", "body_hash", "chunk_location"],
)
def test_resealed_snapshot_chain_cannot_hide_missing_identity_or_bad_original_locations(current_packet, change):
    packet = deepcopy(current_packet)
    selected_version = packet["cases"][0]["source_bindings"][0]["targets"][0]["source_version_id"]
    version = next(row for row in packet["snapshot"]["versions"] if row["source_version_id"] == selected_version)
    if change in {"source_id", "raw_hash", "artifacts"}:
        version.pop(change)
    elif change == "missing_body":
        version.pop("body")
    elif change == "body_hash":
        version["body"] += "\nThe saved body no longer matches its declared content hash."
    else:
        # Keep ordinal/count/IDs intact; an outer hash cannot authorize a wrong
        # Unicode interval for an otherwise valid looking chunk.
        version["chunks"][0]["start"] = version["chunks"][0]["end"] + 1
    packet = reseal_snapshot_chain(packet)
    with pytest.raises(ValueError):
        current_review.validate_current_review_packet(packet)


def test_current_export_keeps_complete_index_witness_and_manifest_identity(current_packet, tmp_path):
    witness = current_packet.get("index_witness")
    assert type(witness) is dict, "The export input must contain its index witness"
    before = deepcopy(current_packet)
    output = current_review.write_current_review_packet(current_packet, tmp_path / "with-index-witness")
    saved = json.loads((output / "packet.json").read_text(encoding="utf-8"))
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert saved == before
    assert saved["index_witness"] == witness
    assert manifest.get("index_witness_fingerprint") == witness["fingerprint"]
    assert current_packet == before


@pytest.mark.parametrize("change", ["unique_chunk_id", "embedding_prefix"])
def test_resealed_source_chunk_cannot_diverge_from_current_index_inputs(current_packet, change):
    packet = deepcopy(current_packet)
    chunk = packet["snapshot"]["versions"][0]["chunks"][0]
    if change == "unique_chunk_id":
        chunk["id"] = "test-only-replaced-unique-chunk-id"
    else:
        chunk["embedding_text"] = "Test-only modified embedding prefix\n" + chunk["embedding_text"]
        assert chunk["embedding_text"].endswith(chunk["text"])
    packet = reseal_snapshot_chain(packet)
    with pytest.raises(ValueError):
        current_review.validate_current_review_packet(packet)


def test_resealed_packet_without_index_witness_is_rejected(current_packet):
    packet = deepcopy(current_packet)
    packet.pop("index_witness", None)
    packet = sealed(packet)
    with pytest.raises(ValueError):
        current_review.validate_current_review_packet(packet)


@pytest.mark.parametrize(
    "change", ["missing_chunk", "duplicate_chunk", "wrong_version", "vector_hash", "embedding_hash", "terms"],
)
def test_resealed_index_witness_must_match_complete_source_and_original_index_digest(current_packet, change):
    packet = deepcopy(current_packet)
    witness = packet.get("index_witness")
    assert type(witness) is dict, "Witness mutation requires an actual same-view witness"
    version = witness["versions"][0]
    chunk = version["chunks"][0]
    if change == "missing_chunk":
        version["chunks"].pop(0)
    elif change == "duplicate_chunk":
        version["chunks"].append(deepcopy(chunk))
    elif change == "wrong_version":
        version["version_id"] = "test-only-wrong-version-id"
    elif change in {"vector_hash", "embedding_hash"}:
        field = "vector_sha256" if change == "vector_hash" else "embedding_text_sha256"
        chunk[field] = "0" * 64 if chunk[field] != "0" * 64 else "1" * 64
    else:
        chunk["terms"] += " 'test-only-extra-term':999"
    packet["index_witness"] = sealed(witness)
    packet = reseal_snapshot_chain(packet)
    with pytest.raises(ValueError):
        current_review.validate_current_review_packet(packet)
