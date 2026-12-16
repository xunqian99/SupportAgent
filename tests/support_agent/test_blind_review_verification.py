"""Report checks do not require local transcripts or an external service."""

import pytest

from scripts import verify_support_holdout as audit
from scripts.support_usage_budget import EMBED, MODELS


@pytest.mark.parametrize("cited,found,expected", [("1", True, 1), ("0", True, 0), ("", False, 1)])
def test_score_is_computed_from_elementary_judgments(cited, found, expected):
    row = dict(cited=cited, point1="1", point2="1", conclusion="1", unsupported="0")
    assert audit.strict_score(row, document=found, answer="partial draft") == expected
    assert not audit.strict_score(row, document=found, answer="  ")
    for key, zero in [("point1", "0"), ("point2", "0"), ("conclusion", "0"), ("unsupported", "1")]:
        assert not audit.strict_score({**row, key: zero}, document=found, answer="draft")


@pytest.mark.parametrize(
    "column,value", [("cited", ""), ("unsupported", ""), ("point2", "2"), ("point1", "yes")]
)
def test_invalid_grading_cell_cannot_be_treated_as_success(column, value):
    row = dict(cited="1", point1="1", point2="1", conclusion="1", unsupported="0")
    with pytest.raises(ValueError):
        audit.strict_score({**row, column: value}, document=True, answer="text")


@pytest.mark.parametrize(
    "issue", ["ok", "missing", "owner", "overspend", "wrong_fee", "wrong_model", "lost_usage"]
)
def test_cost_check_matches_event_pair_to_case_and_usage(issue):
    model = MODELS[EMBED]
    call = dict(model=model, usage=dict(total_tokens=128))
    reserve = dict(case="q", event="reserve", model=model, reserved=400, spent=10, n=2)
    settle = dict(case="q", event="settle", model=model, reserved=400, charge=128, spent=138, n=2)
    pair = [reserve, settle]
    if issue == "ok":
        assert audit.verify_charge(pair, call, "q", 2, 10, 410) == 138
        return
    if issue == "missing":
        pair.pop()
    if issue == "owner":
        settle["case"] = "another"
    if issue == "overspend":
        settle["reserved"] = reserve["reserved"] = 401
    if issue == "wrong_fee":
        settle.update(charge=0, spent=10)
    if issue == "wrong_model":
        reserve["model"] = "another"
    if issue == "lost_usage":
        call["usage"] = None
    with pytest.raises(ValueError):
        audit.verify_charge(pair, call, "q", 2, 10, 410)
