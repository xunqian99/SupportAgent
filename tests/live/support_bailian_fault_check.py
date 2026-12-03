"""Opt-in real Agent fault acceptance. Control facts never enter model prompts."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MethodType
from uuid import uuid4

SCENARIOS = ("F00", "F01", "F02", "F03", "F04")


def public_question(case):
    selected = case.get("failed_task", case)
    body = selected.get("http_body")
    status = selected.get("http_status")
    operation = "提交" if status == 202 or (isinstance(body, dict) and "detail" in body) else "查询"
    if isinstance(body, dict):
        # An admission failure may have a private DB row ID which the HTTP
        # client never received. Only the public response can supply its ID.
        task = body.get("id")
    elif "get_response" in case:
        task, status, operation = case.get("queried_task_id"), case["get_response"]["status"], "查询"
        body = case["get_response"].get("body")
    else:
        task = selected.get("task_id") or selected.get("queried_task_id")
    symptom = {k: body[k] for k in ("status", "error_code", "publication_state") if isinstance(body, dict) and k in body}
    if isinstance(body, dict) and isinstance(body.get("detail"), dict):
        symptom["error_code"] = body["detail"].get("error_code")
    return ("用户报告后台任务没有得到预期结果。" + (f"任务编号是 {task}。" if task else "本次提交未返回任务编号。")
            + (f"本次HTTP{operation}请求返回状态 {status}。" if type(status) is int else "")
            + ("用户可见响应字段为" + json.dumps(symptom, ensure_ascii=False) + "。" if symptom else "")
            + "请诊断当前任务问题，并查询当前运行证据和知识库手册。区分事实、推测、缺口与建议；不要执行修复。")


def evidence_findings(scenario, saved):
    required = {
        "F00": {"get_worker_status": "worker", "get_recent_logs": "lifecycle"},
        "F01": {"get_worker_status": "worker", "get_queue_status": "queue"},
        "F02": {"get_service_health": "service", "get_queue_status": "queue"},
        "F03": {"get_service_health": "service", "check_database_connection": "database"},
        "F04": {"get_dependency_status": "dependency", "get_recent_logs": "lifecycle"},
    }[scenario]
    observations = [e["payload"] for e in saved["events"] if e["type"] == "observation.recorded"
                    and e.get("payload", {}).get("kind") == "tool"]
    names = {o.get("tool_name") for o in observations}
    gaps = [f"missing_{label}_observation" for name, label in required.items() if name not in names]
    checked = [e["payload"] for e in saved["events"] if e["type"] == "evidence.checked"]
    if not checked or not any(c.get("kind") == "runtime" for c in checked[-1].get("citations", [])):
        gaps.append("missing_runtime_citation")
    return gaps


def run_cases(config, sessions, owner_id, lab, output, receipt, secrets):
    import support_bailian_three_round_check as base
    import supportlab_fault_delay_check as bound
    from support_bailian_recording import make_recording_bailian
    from supportlab_fault_observation_packages_check import FaultObservationPackagesCheck as Cases

    from techresearch import worker
    from techresearch.providers import ProviderError
    from techresearch.support.agent import ReActError
    from techresearch.support.context import EnvironmentCatalog
    from techresearch.support.diagnostic_mcp import DiagnosticError
    from techresearch.support.events import SupportEventStore
    from techresearch.support.reports import SupportReportService

    for name in ("complete_logs", "create_fault_case", "create_recovery_case"):
        setattr(lab, name, MethodType(getattr(Cases, name), lab))
    lab.response_receipt = Cases.response_receipt
    private = lab.output / "private-facts"
    private.mkdir(exist_ok=True)
    store = SupportEventStore(sessions, catalog=EnvironmentCatalog(config.support_environments))
    known = lab.new_completed_task("agent-diagnosis-initial-task")
    records = []
    receipt["fault_cases"] = records
    originals = {name: getattr(worker, name) for name in ("settings", "make_sessions", "Bailian")}
    provider = None
    try:
        worker.settings = lambda: config
        worker.make_sessions = lambda _: sessions
        worker.Bailian = lambda _: provider
        for scenario in SCENARIOS:
            start = datetime.now(UTC)
            control = case = None
            record = {"scenario": scenario, "status": "running", "semantic_quality": "requires_review"}
            records.append(record)
            try:
                if scenario == "F00":
                    case = known
                else:
                    control = lab.fault_cli("setup", scenario=scenario, request_id=str(uuid4()))
                    bound.assert_bound_fault_result(
                        control, lab.direct_facts(), lab.manifest, action="setup", scenario=scenario,
                        phase="faulted", binding_sha256=lab.binding_hash,
                        milliseconds=5000 if scenario == "F04" else 0,
                        actual_delay_ms=lab.actual_delay_ms(), secrets=lab.secret_values,
                    )
                    case = lab.create_fault_case(scenario, known)
                base.write_json(output / f"{scenario}-private-control.json", {
                    "setup": control,
                    "business_case": {key: case[key] for key in ("task_id", "queried_task_id", "request_id", "http_status") if key in case},
                    "private_business_fact_directory": str(private), "sampled_at": base.timestamp(),
                }, secrets=secrets)
                required_tools = {
                    "F00": "请调用 get_worker_status 和 get_recent_logs 各一次（日志使用已确认时间窗），然后结束。",
                    "F01": "请调用 get_worker_status 和 get_queue_status 各一次，然后结束。",
                    "F02": "请调用 get_service_health、get_queue_status、get_worker_status 和 get_recent_logs 各一次（日志使用已确认时间窗），然后结束。",
                    "F03": "请调用 get_service_health 和 check_database_connection 各一次，然后结束。",
                    "F04": "请务必调用 get_dependency_status 和 get_recent_logs 各一次（日志使用已确认时间窗），然后结束。",
                }[scenario]
                question = (f"环境 {lab.environment_id}，组件为 Celery、Redis消息代理、PostgreSQL业务结果库；业务链为 api、worker、downstream，队列 {lab.queue}。"
                            + public_question(case) + (required_tools if receipt.get("guided_tool_request") else "请先检索一次相关手册，再自主选择必要只读工具；取得足够证据后结束。")
                            + "只使用当前确认时间窗；证据不足就说明缺口，不要重复查询。")
                conversation = store.create_conversation(owner_id, "真实Agent场景" + scenario)
                accepted = store.append_user_message(
                    owner_id, "", question, str(uuid4()), conversation_id=conversation["id"],
                    expected_context_revision=0,
                    context_patch={"environment_id": lab.environment_id,
                                   "time_range": {"since": (start - timedelta(seconds=30)).isoformat(),
                                                  "until": datetime.now(UTC).isoformat()}},
                )
                provider = make_recording_bailian(config, run_id=accepted["run_id"], round_number=1)
                result, model_failure = None, None
                try:
                    result = worker.support_run.run(accepted["run_id"])
                except (ProviderError, DiagnosticError, ReActError) as exc:
                    # Only the actual worker invocation is eligible. Snapshot,
                    # report, control identity and recovery failures still abort.
                    if isinstance(exc, DiagnosticError) and exc.code != "mcp_scope_mismatch":
                        raise
                    if isinstance(exc, ReActError) and str(exc) != "只允许登记的只读工具":
                        raise
                    model_failure = base.failure_at("model_execution", exc)
                finally:
                    saved = base._saved_round(store, sessions, owner_id, accepted, provider, result, 1)
                    base.write_json(output / f"{scenario}-agent.json", saved, secrets=secrets)
                    record["provider_calls"] = base._public_provider_calls(provider)
                    receipt["actual_model_calls"] = receipt["actual_model_calls"] or bool(provider.calls)
                selected = next(r for r in saved["snapshot"]["runs"] if r["id"] == accepted["run_id"])
                record.update(run_id=accepted["run_id"], run_status=selected["status"],
                              evidence_gaps=evidence_findings(scenario, saved))
                record["status"] = "mechanical_evidence_passed" if selected["status"] == "completed" and not record["evidence_gaps"] else "failed_evidence_gate"
                if model_failure is not None:
                    record.update(status="model_failed", failure=model_failure)
                if selected["status"] in {"completed", "partial", "failed", "timed_out", "cancelled"}:
                    report = SupportReportService(sessions).create(owner_id, accepted["run_id"])
                    base.write_text(output / f"{scenario}-report.md", report["markdown"], secrets=secrets)
                print(json.dumps({"scenario": scenario, "status": record["status"],
                                  "run_status": selected["status"]}), flush=True)
            except BaseException as exc:
                record.update(status="driver_failed", failure=base.failure_at("scenario_execution", exc))
                raise
            finally:
                if control is not None:
                    reset = lab.fault_cli("reset", request_id=str(uuid4()))
                    bound.assert_bound_fault_result(
                        reset, lab.direct_facts(), lab.manifest, action="reset", scenario=scenario,
                        phase="idle", binding_sha256=lab.binding_hash, milliseconds=0,
                        actual_delay_ms=lab.actual_delay_ms(), secrets=lab.secret_values,
                    )
                    if case is not None:
                        recovered = lab.create_recovery_case(scenario, case, reset)
                        known = recovered["new_task"]
                        base.write_json(output / f"{scenario}-recovery.json", recovered, secrets=secrets)
                    else:
                        lab.refresh_data_clients_and_wait()
                        known = lab.new_completed_task("agent-after-incomplete-fixture-reset")
                    record["new_completed_task_after_reset"] = known["task_id"]
                base.write_json(output / f"{scenario}-check.json", record, secrets=secrets)
    finally:
        for name, original in originals.items():
            setattr(worker, name, original)
    base.check(all(r["status"] == "mechanical_evidence_passed" for r in records) and len(records) == 5,
               "five_scenario_evidence_gate_failed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--prepared", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--image")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--guided-tools", action="store_true", help="Explicit tool requests; recorded separately from autonomous diagnosis")
    args = parser.parse_args(argv)
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_resources_created", "scenarios": SCENARIOS,
                          "actual_model_calls": False, "formal_quality_evaluation": False}))
        return 0
    if any(value is None for value in (args.prepared, args.config, args.image, args.output)):
        parser.error("--execute requires --prepared --config --image --output")
    import support_bailian_three_round_check as base

    original = base._run_three_rounds

    def extended(*inputs):
        receipt = inputs[5]
        receipt["guided_tool_request"] = args.guided_tools
        failed = False
        try:
            original(*inputs)
        except base.CheckFailed as exc:
            receipt["three_round_failure"] = str(exc)
            failed = True
        run_cases(*inputs)
        base.check(not failed, "three_round_gate_failed_before_fault_cases")

    base._run_three_rounds = extended
    try:
        return base.execute(args.prepared, args.image, args.output, args.config)
    finally:
        base._run_three_rounds = original


if __name__ == "__main__":
    raise SystemExit(main())
