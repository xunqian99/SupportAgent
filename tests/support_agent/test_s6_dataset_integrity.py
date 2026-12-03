"""B07-A1 mechanical split integrity and honest candidate-set contracts.

These tests do not label semantic equivalence or sign a human review. Diagnostic
families below are explicit candidate metadata, not proof a fault was executed.
"""

import re
import unicodedata
from collections import Counter, defaultdict
from copy import deepcopy

import pytest

from techresearch.support.evaluation import (
    build_support_candidate_cases,
    support_dataset_fingerprint,
    validate_support_cases,
)


def candidate(case_id, question, *, split="dev", family=None, category="doc_qa"):
    return {
        "id": case_id,
        "split": split,
        "family": family or "family-" + case_id,
        "category": category,
        "question": question,
        "required_points": ["只列出材料支持的结论"],
        "reference_sources": ["self-authored-review-fixture"],
        "expected_chunk_ids": [],
        "candidate_generated": True,
        "human_reviewed": False,
        "reviewer": None,
        "reviewed_at": None,
    }


def mechanical_question(value):
    # Public contract: NFKC, Unicode casefold and whitespace collapse only.
    # Punctuation, negation and wording remain significant for human reviewers.
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def test_same_question_cannot_cross_splits_by_changing_id_or_family():
    rows = [
        candidate("one", "worker如何声明监听队列？"),
        candidate("two", "worker如何声明监听队列？", split="holdout"),
    ]
    with pytest.raises(ValueError, match="问题.*重复|重复.*问题|同题"):
        validate_support_cases(rows, require_review=False)


@pytest.mark.parametrize("first, second", [
    ("Ｒｅｄｉｓ Connection 怎样检查？", "redis connection 怎样检查？"),
    ("Redis\tConnection\n怎样检查？", "  REDIS  Connection 怎样检查？  "),
    ("Redis\u00a0Connection 怎样检查？", "redis Connection 怎样检查？"),
    ("Redis\u3000Connection 怎样检查？", "redis connection 怎样检查？"),
    ("Straße worker怎样检查？", "STRASSE worker怎样检查？"),
    ("cafe\u0301 连接怎样检查？", "CAFÉ 连接怎样检查？"),
])
def test_mechanically_identical_question_cannot_bypass_split_gate(first, second):
    rows = [candidate("one", first), candidate("two", second, split="holdout")]
    with pytest.raises(ValueError, match="问题.*重复|重复.*问题|同题"):
        validate_support_cases(rows, require_review=False)


def test_same_split_duplicate_is_rejected_instead_of_double_weighted():
    rows = [candidate("one", "Redis timeout怎样检查？"), candidate("two", "redis  timeout怎样检查？")]
    with pytest.raises(ValueError, match="问题.*重复|重复.*问题|同题"):
        validate_support_cases(rows, require_review=False)


def test_changing_category_does_not_make_the_same_question_independent():
    rows = [candidate("one", "能否确认worker离线？"), candidate("two", "能否确认worker离线？", category="diagnosis")]
    with pytest.raises(ValueError, match="问题.*重复|重复.*问题|同题"):
        validate_support_cases(rows, require_review=False)


@pytest.mark.parametrize("other", [
    "Redis连接没有超时，应该检查什么？",
    "Redis连接超时，应补充哪些证据？",
    "Redis连接超时，应该检查什么！",
])
def test_gate_does_not_guess_semantic_paraphrases_or_remove_punctuation(other):
    rows = [
        candidate("one", "Redis连接超时，应该检查什么？"),
        candidate("two", other, split="holdout"),
    ]
    before = deepcopy(rows)
    assert validate_support_cases(rows, require_review=False) is rows
    assert rows == before


def test_candidate_layout_has_sixty_questions_not_thirty_copied_across_splits():
    rows = build_support_candidate_cases()
    assert len(rows) == 60
    assert len({mechanical_question(row["question"]) for row in rows}) == 60
    assert validate_support_cases(rows, require_review=False) is rows


def test_candidate_wording_is_not_distinguished_only_by_numbers_or_split_prefixes():
    rows = build_support_candidate_cases()
    wording = set()
    for row in rows:
        value = mechanical_question(row["question"])
        value = re.sub(r"\b(?:dev|holdout)\b", "", value)
        value = re.sub(r"候选(?:文档|诊断|边界)题\s*\d+\s*[:：]?", "", value)
        value = re.sub(r"\d+", "", value)
        wording.add(" ".join(value.split()))
    assert len(wording) == 60


def test_candidate_families_are_semantic_labels_without_split_identity():
    rows = build_support_candidate_cases()
    families = defaultdict(set)
    for row in rows:
        assert not re.search(r"(?:^|[-_/])(?:dev|holdout)(?:$|[-_/])", row["family"], re.I)
        families[row["family"]].add(row["split"])
    assert all(len(splits) == 1 for splits in families.values())


def test_diagnostic_cause_families_do_not_cross_splits_or_hide_missing_observation_packages():
    rows = [row for row in build_support_candidate_cases() if row["category"] == "diagnosis"]
    causes = defaultdict(set)
    for row in rows:
        cause = row.get("cause_family")
        assert isinstance(cause, str) and cause.strip(), row["id"]
        assert not re.search(r"(?:^|[-_/])(?:dev|holdout)(?:$|[-_/])", cause, re.I)
        causes[cause].add(row["split"])
        assert row.get("observation_package_status") == "required"
        assert not row.get("observation_package_id")
    assert len(causes) == 5
    assert {row["scenario"] for row in rows} == {"F00", "F01", "F02", "F03", "F04"}
    assert all(len(splits) == 1 for splits in causes.values())


def test_candidate_counts_and_review_status_stay_honest_and_deterministic():
    rows = build_support_candidate_cases()
    assert Counter(row["split"] for row in rows) == {"dev": 30, "holdout": 30}
    for split in ("dev", "holdout"):
        counts = Counter(row["category"] for row in rows if row["split"] == split)
        assert counts["doc_qa"] == 12
        assert counts["diagnosis"] == 12
        assert counts["unanswerable"] + counts["conflict"] == 6
    for row in rows:
        assert row["candidate_generated"] is True
        assert row["human_reviewed"] is False
        assert row["reviewer"] is None and row["reviewed_at"] is None
        assert row["expected_chunk_ids"] == []
    assert support_dataset_fingerprint(rows) == support_dataset_fingerprint(build_support_candidate_cases())


@pytest.mark.parametrize("field", ["required_points", "reference_sources", "expected_chunk_ids"])
@pytest.mark.parametrize("invalid", ["", " \t\u3000", None, 17, True, {"id": "text"}, ["nested"]])
def test_case_lists_reject_nontext_or_blank_elements(field, invalid):
    row = candidate("invalid-item", "如何核对当前任务状态？")
    row[field] = [invalid]
    with pytest.raises(ValueError, match="必答点|参考证据|参考片段|非空|字符串"):
        validate_support_cases([row], require_review=False)


@pytest.mark.parametrize("field", ["required_points", "reference_sources", "expected_chunk_ids"])
def test_case_lists_reject_duplicate_elements_before_they_change_metric_weight(field):
    row = candidate("duplicate-item", "如何检查任务持久化状态？")
    row[field] = ["same-item", "same-item"]
    with pytest.raises(ValueError, match="重复"):
        validate_support_cases([row], require_review=False)


@pytest.mark.parametrize("field", ["required_points", "reference_sources"])
def test_required_evidence_lists_cannot_be_empty(field):
    row = candidate("empty-list", "哪些材料能解释连接超时？")
    row[field] = []
    with pytest.raises(ValueError, match="必答点|参考证据"):
        validate_support_cases([row], require_review=False)


@pytest.mark.parametrize("category", ["doc_qa", "unanswerable", "conflict"])
def test_empty_gold_list_stays_legal_for_unreviewed_candidates(category):
    row = candidate("draft-empty-gold", "材料缺少时应如何保留结论？", category=category)
    assert row["expected_chunk_ids"] == []
    assert validate_support_cases([row], require_review=False) == [row]


def test_valid_distinct_list_elements_are_preserved_without_alias_or_semantic_inference():
    row = candidate("valid-lists", "如何关联资料版本与运行观察？")
    row["required_points"] = ["说明资料版本", "列出运行观察"]
    row["reference_sources"] = ["source-A", "source-a"]
    row["expected_chunk_ids"] = ["chunk-A", "chunk-a"]
    before = deepcopy(row)
    assert validate_support_cases([row], require_review=False) == [before]
    assert row == before
