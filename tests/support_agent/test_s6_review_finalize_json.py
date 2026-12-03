"""Reject Python container coercions at the reviewed JSON trust boundary."""

from __future__ import annotations

from copy import deepcopy

import pytest

from techresearch.support.review_finalize import validate_reviewed_packet

from .test_s6_review_finalize import digest, reviewed_packet
from .test_s6_review_finalize import unsigned_packet as unsigned_packet


@pytest.mark.parametrize("location", ["expected", "point-chunks", "source-versions"])
def test_review_boundary_does_not_normalize_python_tuples_to_json_lists(unsigned_packet, location):
    packet = reviewed_packet(unsigned_packet)
    source = deepcopy(unsigned_packet)
    if location == "expected":
        case = packet["cases"][0]
        case["expected_chunk_ids"] = tuple(case["expected_chunk_ids"])
    elif location == "point-chunks":
        point = packet["cases"][0]["point_reviews"][0]
        point["chunk_ids"] = tuple(point["chunk_ids"])
    else:
        source["snapshot"]["version_ids"] = tuple(source["snapshot"]["version_ids"])
    packet["fingerprint"] = digest({key: value for key, value in packet.items() if key != "fingerprint"})
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=source)


def test_review_rejects_unencodable_unicode_as_safe_validation_error(unsigned_packet):
    packet = reviewed_packet(unsigned_packet)
    packet["cases"][0]["review_notes"] = "\ud800"
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)
