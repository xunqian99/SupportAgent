"""A decision must see saved hit text rather than a fragment of serialized IDs."""

import json
from copy import deepcopy
from uuid import uuid4

import pytest

from techresearch.support.context_budget import ContextBuilder, canonical_json
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

from .test_s4_context_budget import CharacterCounter


@pytest.mark.parametrize("actual_tokenizer", [False, True])
def test_large_retrieval_shares_budget_across_traceable_hit_texts(actual_tokenizer):
    counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR) if actual_tokenizer else CharacterCounter()
    hits = [{"chunk_id": str(uuid4()), "source_version_id": str(uuid4()),
             "text": "unrelated preamble\n" * 100 + f"worker queue routing fact {i}: inspect current subscription.\n",
             "citation": {"chunk_id": str(uuid4()), "source_version_id": str(uuid4())}}
            for i in range(8)]
    observation = {"observation_id": "saved-kb", "kind": "retrieval", "query": "worker queue routing", "hits": hits}
    before = deepcopy(observation)
    built = ContextBuilder(counter).build_compose(system="test", question="worker queue routing", messages=[],
        confirmed_context={}, context_revision=0, observations=[observation], allowed_tools=[], step=2, limits={})
    compact = json.loads(built.prompt)["observations"][0]
    excerpts = compact.get("hit_excerpts", [])
    assert len(excerpts) >= 2, "one JSON fragment hid all later saved hits"
    if actual_tokenizer:
        assert len(excerpts) == 8
    for excerpt in excerpts:
        index = int(excerpt["path"].split("/")[2])
        assert excerpt["path"] == f"/hits/{index}/text"
        assert excerpt["excerpt"] == hits[index]["text"][excerpt["start"]:excerpt["end"]]
        assert "worker queue routing" in excerpt["excerpt"]
    assert counter.count(canonical_json(compact)) <= 1000
    assert built.metadata["total_sizing_tokens"] <= 12000 and observation == before


def test_citation_quote_fallback_keeps_its_actual_source_path():
    original = {"observation_id": "quote-kb", "kind": "retrieval", "hits": [
        {"citation": {"quote": "background\n" * 200 + "worker queue fact"}}]}
    counter = CharacterCounter()
    built = ContextBuilder(counter).build_compose(system="test", question="worker queue", messages=[],
        confirmed_context={}, context_revision=0, observations=[original], allowed_tools=[], step=2, limits={})
    compact = json.loads(built.prompt)["observations"][0]
    excerpt = compact.get("hit_excerpts", [])[0] if compact.get("hit_excerpts") else None
    assert excerpt is not None, "quote text was replaced by serialized metadata"
    assert excerpt["path"] == "/hits/0/citation/quote"
    assert excerpt["excerpt"] == original["hits"][0]["citation"]["quote"][excerpt["start"]:excerpt["end"]]
