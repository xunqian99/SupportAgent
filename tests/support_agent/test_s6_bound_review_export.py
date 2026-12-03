"""Selected review exports retain and validate their complete selection boundary."""

import json
from copy import deepcopy

import pytest

from techresearch.support.ingestion import IngestionService
from techresearch.support.review import (
    SupportReviewService,
    _fingerprint,
    _unsigned_identity,
    write_review_packet,
)


@pytest.fixture
def bound_packet(session_factory, users, support_sizing_counter, tmp_path):
    service = IngestionService(session_factory, tmp_path / "sources", counter=support_sizing_counter)
    job = service.create_job(users[0], "https://docs.celeryq.dev/en/v5.5.3/userguide/workers.html",
                             "Worker手册", b"# Queue\n\nListen to a registered queue.\n", "text/markdown", idempotency_key="export-bound")
    service.run(job.id)
    review = SupportReviewService(session_factory, service.data_root)
    snapshot = review.capture_snapshot(users[0], [job.version_id])
    case = {"id": "q1", "family": "worker-queue", "split": "dev", "category": "doc_qa",
            "question": "如何确认队列？", "required_points": ["核对队列配置"], "reference_sources": [job.source_id],
            "expected_chunk_ids": [], "human_reviewed": False, "reviewer": None, "reviewed_at": None,
            "reference_aliases": ["celery-workers"], "source_bindings": [{"alias": "celery-workers",
                "source_id": job.source_id, "source_version_id": job.version_id,
                "parsed_artifact_id": snapshot["versions"][0]["artifacts"]["parsed"]["id"]}]}
    packet = review.build_review_packet(users[0], snapshot, [case], {})
    packet.update(import_fingerprint="a" * 64, selection={"category": "doc_qa", "input_case_ids": ["q1", "q2"],
                  "selected_case_ids": ["q1"], "excluded_case_ids": ["q2"]})
    packet["fingerprint"] = _fingerprint(_unsigned_identity(packet))
    return packet


def test_export_retains_selection_import_and_explicit_version_aliases(bound_packet, tmp_path):
    out = write_review_packet(bound_packet, tmp_path / "review")
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["selection"] == bound_packet["selection"]
    assert manifest["import_fingerprint"] == bound_packet["import_fingerprint"]
    assert manifest["case_source_bindings"] == {"q1": {key: bound_packet["cases"][0][key]
        for key in ("reference_aliases", "source_bindings")}}
    text = (out / "review.md").read_text(encoding="utf-8")
    for value in ("doc_qa", "q1", "q2", "celery-workers", "a" * 64,
                  bound_packet["cases"][0]["source_bindings"][0]["source_version_id"]):
        assert value in text


@pytest.mark.parametrize("field", ["missing-selection", "invalid-import", "lost-excluded", "overlap",
                                   "selected-mismatch", "binding-version", "binding-alias", "missing-aliases",
                                   "missing-category", "invalid-binding-version-type"])
def test_inconsistent_export_scope_or_aliases_are_rejected_even_with_recomputed_hash(bound_packet, tmp_path, field):
    packet = deepcopy(bound_packet)
    if field == "missing-selection":
        packet.pop("selection")
    elif field == "invalid-import":
        packet["import_fingerprint"] = "bad"
    elif field == "lost-excluded":
        packet["selection"]["excluded_case_ids"] = []
    elif field == "overlap":
        packet["selection"]["excluded_case_ids"] = ["q1", "q2"]
    elif field == "selected-mismatch":
        packet["selection"]["selected_case_ids"] = ["other"]
    elif field == "binding-version":
        packet["cases"][0]["source_bindings"][0]["source_version_id"] = "other"
    elif field == "binding-alias":
        packet["cases"][0]["source_bindings"][0]["alias"] = "other"
    elif field == "missing-aliases":
        packet["cases"][0].pop("reference_aliases")
    elif field == "missing-category":
        packet["selection"].pop("category")
        packet["selection"]["input_case_ids"] = ["q1"]
        packet["selection"]["excluded_case_ids"] = []
    else:
        packet["cases"][0]["source_bindings"][0]["source_version_id"] = []
    packet["fingerprint"] = _fingerprint(_unsigned_identity(packet))
    output = tmp_path / "rejected"
    with pytest.raises(ValueError):
        write_review_packet(packet, output)
    assert not output.exists()
