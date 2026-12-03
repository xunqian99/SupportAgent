"""Reference spelling never changes the current-turn authority boundary."""

from copy import deepcopy

import pytest

from techresearch.support.answer import SupportEvidenceCatalog
from techresearch.support.context_budget import ContextBuilder

ENTRY = {"id": "O1", "kind": "runtime", "observation_id": "current-observation",
         "environment_id": "demo", "tool_name": "get_worker_status", "observed_at": "2026-11-30T00:00:00Z"}


@pytest.mark.parametrize("reference", ["[O1]", "〈O1〉", "【O1】", "［O1］"])
def test_consistent_brackets_resolve_only_the_supplied_current_observation(reference):
    before = deepcopy(ENTRY)
    citations, gaps = SupportEvidenceCatalog.check_answer("当前采样" + reference, [ENTRY])
    assert gaps == [] and citations[0]["observation_id"] == "current-observation"
    assert ENTRY == before


@pytest.mark.parametrize("reference", ["[D1]", "〈D1〉", "【D1】", "［D1］"])
def test_alternate_unknown_document_label_cannot_borrow_current_runtime_authority(reference):
    citations, gaps = SupportEvidenceCatalog.check_answer("旧资料" + reference + "当前采样[O1]", [ENTRY])
    assert len(citations) == 1 and citations[0]["kind"] == "runtime" and gaps


@pytest.mark.parametrize("text", ["旧文档〈D1〉和旧采样【O1】", "旧文档［D1］和旧采样[O1]"])
def test_history_masks_all_recognized_forms_and_preserves_original_ranges(text):
    entry = {"message_id": "previous", "role": "assistant", "excerpt": text, "start": 100, "end": 100 + len(text)}
    before = deepcopy(entry)
    encoded = ContextBuilder._historical(entry, "excerpt")
    assert encoded["excerpt"] == "旧文档〈历史资料引用〉和旧采样〈历史采样引用〉"
    assert encoded["excerpt_encoding"] == "historical-citations-v5"
    assert (encoded["start"], encoded["end"]) == (entry["start"], entry["end"]) and entry == before


def test_mismatched_brackets_are_not_a_reference():
    assert SupportEvidenceCatalog.check_answer("采样〈O1]", [ENTRY])[1]


@pytest.mark.parametrize("reference", ["[O1,O2]", "〈O1, O2〉", "【O1,O2】", "［O1, O2］"])
def test_grouped_references_check_every_member_against_the_current_catalog(reference):
    second = {**ENTRY, "id": "O2", "observation_id": "second-current"}
    citations, gaps = SupportEvidenceCatalog.check_answer("两次当前采样" + reference, [ENTRY, second])
    assert not gaps and {c["observation_id"] for c in citations} == {"current-observation", "second-current"}


def test_unknown_group_member_cannot_hide_beside_a_valid_single_reference():
    citations, gaps = SupportEvidenceCatalog.check_answer("当前[O1]，其他[O1,D999]", [ENTRY])
    assert len(citations) == 1 and gaps


@pytest.mark.parametrize("text", ["旧资料[D1,D2]", "旧采样【O1, O2】", "混合历史［D1,O1］"])
def test_grouped_history_never_leaks_old_local_labels_or_changes_saved_text(text):
    entry = {"id": "history", "role": "assistant", "content": text}
    before = deepcopy(entry)
    encoded = ContextBuilder._historical(entry, "content")
    assert "D1" not in encoded["content"] and "O1" not in encoded["content"]
    assert entry == before and encoded["citation_scope"] == "historical"
