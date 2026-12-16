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


@pytest.mark.parametrize(
    "issue", ["ok", "model", "usage", "status", "kind", "cap", "discount", "no_stop", "offset"]
)
def test_single_interrupted_charge_requires_all_of_the_frozen_events(issue):
    call = dict(
        model="qwen4-max",
        usage=None,
        kind="chat_stream",
        status="failed",
        error="OpenAIConnectionError",
    )
    shared = dict(n=77, case="H07")
    pair = dict(**shared, model=call["model"], reserved=825380)
    events = [
        dict(**pair, event="reserve", spent=2223904),
        dict(**pair, event="settle", spent=3049284, charge=None),
        dict(**shared, event="stop", spent=3049284, reason="unknown_usage"),
    ]
    cap = 9800000
    spent = 2223904
    if issue == "ok":
        assert audit.interrupted_charge(events, call, spent, cap) == 3049284
        with pytest.raises(ValueError):
            audit.verify_charge(events[:2], call, "H07", 77, spent, cap)
        return
    if issue in call:
        call[issue] = "changed"
    if issue == "cap":
        cap = 3049283
    if issue == "discount":
        events[1].update(charge=0, spent=spent)
    if issue == "no_stop":
        events.pop()
    if issue == "offset":
        spent -= 1
    with pytest.raises(ValueError):
        audit.interrupted_charge(events, call, spent, cap)


@pytest.mark.parametrize(
    "case,n,before,fee", [("H15", 131, 3883372, 361500), ("H31", 267, 7577554, 360840)]
)
def test_planning_timeouts_preserve_reservation_and_identity(case, n, before, fee):
    call = dict(
        model="qwen4-max", usage=None, kind="chat", status="failed", error="OpenAITimeoutError"
    )
    shared = dict(case=case, n=n)
    pair = dict(**shared, model=call["model"], reserved=fee)
    events = [
        dict(**pair, event="reserve", spent=before),
        dict(**pair, event="settle", spent=before + fee, charge=None),
        dict(**shared, event="stop", spent=before + fee, reason="unknown_usage"),
    ]
    assert audit.interrupted_charge(events, call, before, 20000000, batch="step30") == before + fee
    events[-1]["n"] += 1
    with pytest.raises(ValueError):
        audit.interrupted_charge(events, call, before, 20000000, batch="step30")
