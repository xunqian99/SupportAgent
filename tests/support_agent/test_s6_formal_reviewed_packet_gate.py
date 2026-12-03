"""Formal evaluation must consume an independently bound reviewed packet."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

import pytest

from techresearch.support.evaluation import load_support_reviewed_packet

from .test_s6_review_finalize import reviewed_packet
from .test_s6_review_finalize import unsigned_packet as unsigned_packet
from .test_s6_runtime_binding import assemble, bound_parts


def write_pair(tmp_path, packet, source):
    packet_path = tmp_path / "reviewed.json"
    source_path = tmp_path / "source.json"
    packet_path.write_text(json.dumps(packet, ensure_ascii=False), encoding="utf-8")
    source_path.write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")
    return packet_path, source_path


def test_formal_gate_loads_only_a_reviewed_packet_bound_to_its_source(tmp_path, unsigned_packet):
    packet = reviewed_packet(unsigned_packet)
    packet_path, source_path = write_pair(tmp_path, packet, unsigned_packet)
    cases = load_support_reviewed_packet(packet_path, source_path)
    assert len(cases) == len(packet["cases"])
    assert all(case["human_reviewed"] is True for case in cases)


@pytest.mark.parametrize("mutation", ["source", "unreviewed", "plain-jsonl"])
def test_formal_gate_rejects_unbound_or_unreviewed_input(tmp_path, unsigned_packet, mutation):
    packet = reviewed_packet(unsigned_packet)
    if mutation == "source":
        source = deepcopy(unsigned_packet)
        source["owner_id"] = "different-owner"
    elif mutation == "unreviewed":
        source = unsigned_packet
        packet["status"] = "unreviewed"
        packet["human_reviewed"] = False
    else:
        source = unsigned_packet
        packet = {"id": "plain", "question": "candidate"}
    packet_path, source_path = write_pair(tmp_path, packet, source)
    with pytest.raises(ValueError):
        load_support_reviewed_packet(packet_path, source_path)


def test_formal_gate_does_not_accept_the_unsigned_current_review_packet_as_reviewed(
    tmp_path, unsigned_packet,
):
    packet_path, source_path = write_pair(tmp_path, unsigned_packet, unsigned_packet)
    with pytest.raises(ValueError):
        load_support_reviewed_packet(packet_path, source_path)


@pytest.mark.parametrize("mutation", [None, "owner", "corpus", "index"])
def test_formal_packet_binds_to_the_actual_experiment_corpus_before_execution(
    tmp_path, unsigned_packet, mutation,
):
    packet = reviewed_packet(unsigned_packet)
    packet_path, source_path = write_pair(tmp_path, packet, unsigned_packet)
    base, runtime = bound_parts()
    base["owner_id"] = runtime["owner_id"] = unsigned_packet["owner_id"]
    base["corpus"] = {"snapshot_fingerprint": unsigned_packet["snapshot"]["fingerprint"],
                      "index_snapshot": deepcopy(unsigned_packet["index_snapshot"])}
    profile = deepcopy(unsigned_packet["index_snapshot"]["embedding_profile"])
    base["models"]["embedding"]["profile"] = profile
    runtime["models"]["embedding_model"] = profile["model"]
    base["retrieval"]["lexical_profile"] = deepcopy(unsigned_packet["index_snapshot"]["lexical_profile"])
    indexed = base["corpus"]["index_snapshot"]
    if mutation == "owner":
        # Make the complete declaration valid for a different owner so the
        # source binding must reject it; do not rely on an invalid envelope.
        base["owner_id"] = runtime["owner_id"] = indexed["owner_id"] = "different-valid-owner"
    elif mutation == "corpus":
        base["corpus"]["snapshot_fingerprint"] = indexed["corpus_snapshot_fingerprint"] = "8" * 64
    elif mutation == "index":
        indexed["versions"][0]["vector_digest"] = "9" * 64
    if mutation:
        indexed["fingerprint"] = hashlib.sha256(json.dumps(
            {key: value for key, value in indexed.items() if key != "fingerprint"},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode()).hexdigest()
    actual = assemble(base, runtime)
    if mutation:
        with pytest.raises(ValueError):
            load_support_reviewed_packet(packet_path, source_path, expected_config=actual)
    else:
        assert load_support_reviewed_packet(
            packet_path, source_path, expected_config=actual,
        ) == packet["cases"]
