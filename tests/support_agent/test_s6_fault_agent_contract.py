"""Mechanical evidence requirements are distinct from diagnosis semantics."""

import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def driver(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "live"))
    return importlib.import_module("support_bailian_fault_check")


def test_prompt_uses_public_task_identity_and_symptom_without_control_oracle(driver):
    question = driver.public_question({"task_id": "public-task", "http_status": 503,
                                      "setup_receipt": {"scenario": "F02", "docker_id": "PRIVATE"},
                                      "redis_inspection": {"secret": "PRIVATE"}})
    assert "public-task" in question and "503" in question
    assert "F02" not in question and "PRIVATE" not in question and "redis_inspection" not in question


def test_admission_failure_cannot_leak_private_row_identity(driver):
    question = driver.public_question({"task_id": "private-row-task", "http_status": 503,
        "http_body": {"detail": {"error_code": "broker_publish_unknown"}}, "pg_row": {"id": "private-row-task"}})
    assert "private-row-task" not in question and "broker_publish_unknown" in question
    assert "未返回任务编号" in question and "提交" in question


def test_completed_query_is_not_described_as_admission_success(driver):
    question = driver.public_question({"task_id": "actual-task", "http_status": 200,
        "http_body": {"id": "actual-task", "status": "completed", "publication_state": "published"}})
    assert "HTTP查询" in question and '"status": "completed"' in question


@pytest.mark.parametrize("scenario", ["F00", "F01", "F02", "F03", "F04"])
def test_no_observations_cannot_pass_diagnosis_evidence_gate(driver, scenario):
    assert driver.evidence_findings(scenario, {"events": [], "snapshot": {"messages": []}})


def test_worker_and_queue_are_both_required_for_worker_absence_claim(driver):
    events = [{"type": "observation.recorded", "payload": {"kind": "tool", "tool_name": "get_worker_status"}}]
    assert "missing_queue_observation" in driver.evidence_findings("F01", {"events": events})


def test_current_runtime_citations_are_required(driver):
    events = [{"type": "observation.recorded", "payload": {"kind": "tool", "tool_name": name}}
              for name in ("get_queue_status", "get_worker_status")]
    assert "missing_runtime_citation" in driver.evidence_findings("F01", {"events": events})


@pytest.mark.parametrize("partial,failure", [(False, None), (True, None), (False, "provider"),
                                           (False, "scope"), (False, "storage"), (False, "authorization"),
                                           (False, "model_tool"), (False, "integrity")])
def test_five_runs_keep_partial_failure_and_reset_all_faults(driver, monkeypatch, tmp_path, partial, failure):
    import support_bailian_recording as recording
    import support_bailian_three_round_check as base
    import supportlab_fault_delay_check as bound
    from supportlab_fault_observation_packages_check import FaultObservationPackagesCheck as Cases

    from techresearch import worker
    from techresearch.providers import ProviderError
    from techresearch.support import events, reports
    from techresearch.support.agent import ReActError
    from techresearch.support.diagnostic_mcp import DiagnosticError

    actions, accepted_rows = [], []
    lab = SimpleNamespace(output=tmp_path, environment_id="public-env", queue="public-queue",
                          binding_hash="private-binding", manifest={}, secret_values=[], current=None)

    def control(action, **kwargs):
        actions.append((action, kwargs.get("scenario") or lab.current))
        if action == "setup":
            lab.current = kwargs["scenario"]
        return {"action": action}

    lab.fault_cli = control
    lab.direct_facts = lambda: {}
    lab.actual_delay_ms = lambda: 5000 if lab.current == "F04" else 0
    lab.new_completed_task = lambda _: {"task_id": "public-completed", "http_status": 200}
    monkeypatch.setattr(Cases, "complete_logs", lambda self: [])
    monkeypatch.setattr(Cases, "create_fault_case", lambda self, scenario, known: {
        "task_id": "public-" + scenario, "http_status": 503,
        "redis_inspection": {"Config": {"Env": ["PRIVATE-PROBE-PASSWORD"]}},
    })
    monkeypatch.setattr(Cases, "create_recovery_case", lambda self, scenario, case, reset: {
        "new_task": {"task_id": "public-recovered-" + scenario},
    })
    monkeypatch.setattr(bound, "assert_bound_fault_result", lambda *args, **kwargs: None)

    class Store:
        def __init__(self, *args, **kwargs):
            pass

        def create_conversation(self, owner, title):
            return {"id": title[-3:]}

        def append_user_message(self, owner, title, question, request, **kwargs):
            row = {"run_id": kwargs["conversation_id"], "question": question}
            accepted_rows.append(row)
            return row

    monkeypatch.setattr(events, "SupportEventStore", Store)
    providers = []

    def make_provider(*args, **kwargs):
        provider = SimpleNamespace(calls=[{"kind": "chat"}])
        providers.append(provider)
        return provider

    monkeypatch.setattr(recording, "make_recording_bailian", make_provider)
    def run(run_id):
        if run_id == "F01" and failure:
            raise {"provider": ProviderError("controlled model failure"),
                   "scope": DiagnosticError("mcp_scope_mismatch", "controlled scope failure"),
                   "storage": RuntimeError("controlled storage failure"),
                   "authorization": DiagnosticError("mcp_auth_failed", "controlled authorization failure"),
                   "model_tool": ReActError("只允许登记的只读工具"),
                   "integrity": ReActError("工具实际尝试计数无效")}[failure]
        return {"status": "completed"}

    monkeypatch.setattr(worker.support_run, "run", run)

    def saved(store, sessions, owner, accepted, provider, result, number):
        status = ("failed" if failure and accepted["run_id"] == "F01" else
                  "partial" if partial and accepted["run_id"] == "F02" else "completed")
        return {"events": [], "snapshot": {"runs": [{"id": accepted["run_id"], "status": status}]}}

    monkeypatch.setattr(base, "_saved_round", saved)
    monkeypatch.setattr(driver, "evidence_findings", lambda scenario, saved: [])

    class Report:
        def __init__(self, sessions):
            pass

        def create(self, owner, run_id):
            return {"markdown": "controlled report " + run_id}

    monkeypatch.setattr(reports, "SupportReportService", Report)
    before = {name: getattr(worker, name) for name in ("settings", "make_sessions", "Bailian")}
    receipt = {"actual_model_calls": False}
    if failure in {"storage", "authorization", "integrity"}:
        with pytest.raises((RuntimeError, DiagnosticError, ReActError)):
            driver.run_cases(SimpleNamespace(support_environments=[]), object(), "owner", lab, tmp_path, receipt, ["PRIVATE-PROBE-PASSWORD"])
        assert len(receipt["fault_cases"]) == 2 and [a for a, _ in actions] == ["setup", "reset"]
        assert all(getattr(worker, name) is value for name, value in before.items())
        return
    if partial or failure:
        with pytest.raises(base.CheckFailed, match="five_scenario_evidence_gate_failed"):
            driver.run_cases(SimpleNamespace(support_environments=[]), object(), "owner", lab, tmp_path, receipt, ["PRIVATE-PROBE-PASSWORD"])
    else:
        driver.run_cases(SimpleNamespace(support_environments=[]), object(), "owner", lab, tmp_path, receipt, ["PRIVATE-PROBE-PASSWORD"])
    assert len(receipt["fault_cases"]) == len(providers) == 5
    assert len(accepted_rows) == 5 and all("private-binding" not in row["question"] for row in accepted_rows)
    assert [a for a, _ in actions] == ["setup", "reset"] * 4
    assert all((tmp_path / f"{s}-agent.json").is_file() for s in driver.SCENARIOS)
    assert receipt["fault_cases"][2]["run_status"] == ("partial" if partial else "completed")
    if failure:
        assert receipt["fault_cases"][1]["status"] == "model_failed"
        assert (tmp_path / "F01-report.md").is_file()
    assert all(getattr(worker, name) is value for name, value in before.items())
    assert all("PRIVATE-PROBE-PASSWORD" not in p.read_text(encoding="utf-8") for p in tmp_path.glob("*.json"))
