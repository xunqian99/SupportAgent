import hashlib
import json
from types import SimpleNamespace

import pytest


def test_pinned_bytes_reject_tampered_json(tmp_path):
    from scripts.replay_parent_drafts import checked

    path = tmp_path / "freeze.json"
    path.write_bytes(b"{}")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert checked(path, digest) == {}
    path.write_bytes(b"{ }")
    with pytest.raises(ValueError, match="freeze.json"):
        checked(path, digest)


def test_replay_keeps_points_distinct_from_planner_and_review_status():
    from scripts.replay_parent_drafts import POINTS, point_rows

    mapping = json.loads(POINTS.read_bytes())["draft_lines"]
    assert len(mapping) == 40 and all(len(v) == 2 for v in mapping.values())
    rows = point_rows(["first fact", "second fact"], [[2, 3], [1]], [1, 0],
                      {1: {"line": 1}, 2: {"line": 2}, 3: {"line": 3}})
    assert [s["line"] for s in rows[0]["claims"]] == [2, 3]
    assert rows[1]["historical_pass"] is False
    assert rows[1]["new_pass"] is None
    with pytest.raises(ValueError):
        point_rows(["first"], [[4]], [1], {1: {"line": 1}})


def test_point_regressions_are_not_counted_as_recovered():
    from scripts.replay_parent_drafts import compare

    old = [{"claim_id": "C2", "text": "old", "evidence": ["D1.1"]}]
    more = {"claim_id": "C1", "text": "new", "evidence": ["D1.2"]}
    assert compare(old, [more, *old]) == ["C1"]
    for changed in [[], [dict(old[0], evidence=["D2.1"])], [dict(old[0], text="replaced")]]:
        with pytest.raises(ValueError):
            compare(old, changed)


def test_archived_transfer_distinguishes_candidates_from_approval():
    from scripts.replay_parent_drafts import ROOT, replay_transfer

    path = ROOT / "artifacts/support-agent/S6/parent-transfer-1217"
    if not (path / "audit/result.json").exists():
        pytest.skip("Requires the archived V/VM inputs")
    audit = replay_transfer(path)
    assert len(audit["cases"]) == 110 and audit["model_requests"] == 0
    assert audit["eligible"] == audit["lost_points"] == 15 and not audit["answers_scored"]
    rows = audit["cases"]
    assert {k for k, v in rows.items() if v.get("notice")} == {f"VM{i:02}" for i in range(1, 11)}
    assert "C1" in rows["VM07"]["added"] and rows["V003"]["claims"][0]["text"].startswith("原文写道")
    assert len([r for r in rows.values() if r.get("clarification")]) == 20


async def test_archived_publication_with_explicit_fixture_verdicts():
    """Five fixture decisions exercise the real assembler. No new semantic scores."""
    from scripts.replay_full_review import stream
    from scripts.replay_parent_drafts import ROOT, cases, renderer_for, replay
    from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

    from .test_s4_full_review import check, coverage

    base = ROOT / "artifacts/support-agent/S6"
    if not (base / "adaptive-parent-check-1217/freeze.json").exists():
        pytest.skip("Requires the archived P/T inputs")
    audit = replay(base)
    counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
    assert (audit["drafts"], audit["points"], audit["candidates"]) == (40, 80, 109)
    assert not audit["answers_scored"] and audit["model_requests"] == 0
    for case, row, versions in cases(base):
        renderer = renderer_for(row, versions)
        key = case["case_id"]

        async def generate(system, prompt, schema, key=key, row=row):
            if key == "P17B":
                return schema(checks=[check(n) for n in [1, 2, 4, 5]],
                              coverage=[coverage(i, n) for i, n in enumerate([1, 2, 4, 5], 1)])
            if key == "T12B":
                return schema(checks=[check(1), check(2), check(3, "irrelevant", "drop")],
                              coverage=[coverage(1, 1), coverage(2, 2)])
            if key in {"P15B", "P20B", "T19B"}:
                return schema(checks=[check(1), check(2)], coverage=[coverage(1, 1), coverage(2, 2)])
            assert json.loads(prompt) == row["review_inputs"][0]
            return schema.model_validate(row["reviews"][0])

        async def dispatch(category, name, request, work):
            return await work()

        async def revalidate(renderer=renderer):
            return list(renderer.binder.entries.values())

        renderer.revalidate = revalidate
        agent = SimpleNamespace(counter=counter,
                                provider=SimpleNamespace(generate=generate), dispatcher=None, call_profile=lambda: {})
        output = "".join([chunk async for chunk in renderer.reviewed_stream(
            stream(row["drafts"][0]), agent, dict(steps=1, max_steps=12), dispatch, None, lambda: False)])
        assert renderer.summary["status"] == "reviewed" and renderer.witnesses
        if case["added"]:
            assert not renderer.gaps
            assert all(claim["line"] in renderer.summary["accepted"]
                       for point in case["points"] for claim in point["claims"])
        else:
            assert output == row["answer"]
        for label, spans in renderer.quotes_for(output).items():
            citation = renderer.binder.entries[label]["citation"]
            body = versions[citation["source_version_id"]]["body"]
            assert all(body[s["start"]:s["end"]] == s["quote"] for s in spans)
