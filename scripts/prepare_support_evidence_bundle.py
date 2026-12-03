"""Assemble 60 unsigned review worksheets from immutable saved evidence.

No database, model, gold selection, human signature or formal metric is used.
Original questions and evidence remain byte-for-byte unchanged.
"""

import argparse
import hashlib
import json
import re
import shutil
import sys
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
S6 = ROOT / "artifacts/support-agent/S6"
NAVIGATION = S6 / "B07-delivery-review-draft-third/navigation.json"
SOURCE_PACKET = S6 / "B07-L4e-current-review-first/service-review-36/packet.json"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def public_provided_evidence(facts):
    """Only native/public measurements, never setup labels or controller state."""
    provided = {}
    public = facts.get("admission", facts.get("response", facts.get("api_read")))
    if public is None and isinstance(facts.get("task"), dict) and "http_body" in facts["task"]:
        public = {"status": facts["task"].get("http_status"), "body": facts["task"]["http_body"]}
    if public is None and "http_body" in facts:
        public = {"status": facts.get("http_status"), "body": facts["http_body"]}
    if isinstance(public, dict) and isinstance(public.get("body"), dict):
        body = public["body"]
        clean = {k: body[k] for k in ("id", "status", "error_code", "publication_state", "accepted_at", "started_at", "finished_at") if k in body}
        if "result" in body and body["result"] is None:
            clean["result"] = None
        if isinstance(body.get("detail"), dict):
            clean["error_code"] = body["detail"].get("error_code")
        provided["recorded_http_response"] = {"http_status": public.get("status"), "body": clean}
    probes = {}
    for name in ("api_pg_probe", "worker_pg_probe", "worker_probe", "api_broker_probe", "worker_broker_probe", "worker_broker_probe_before"):
        if isinstance(facts.get(name), dict):
            probes[name] = {k: facts[name][k] for k in ("connected", "error_type", "elapsed_ms", "target_kind",
                "registered_target", "actual_account", "actual_database", "configuration_origin", "sampled_at",
                "probe_available", "unavailable_reason", "prior_sampled_at", "process_state") if k in facts[name]}
    if probes:
        provided["recorded_service_native_probes"] = probes
    if isinstance(facts.get("worker_native_broker_errors"), list):
        provided["recorded_native_worker_broker_errors"] = {"origin": "actual worker container stderr/stdout after the case start",
                                                          "lines": facts["worker_native_broker_errors"]}
    if isinstance(facts.get("original_api_read"), dict):
        value = facts["original_api_read"]
        provided["recorded_original_http_query"] = public_provided_evidence(
            {"http_status": value["status"], "http_body": value["body"]})
    if isinstance(facts.get("new_task"), dict) and "http_body" in facts["new_task"]:
        value = facts["new_task"]
        provided["recorded_new_task_http_query"] = public_provided_evidence(
            {"http_status": value["http_status"], "http_body": value["http_body"]})
    if type(facts.get("api_ping")) is bool:
        provided["recorded_api_broker_ping"] = {"connected": facts["api_ping"], "origin": "actual API-container endpoint probe"}
    if isinstance(facts.get("query_observer"), dict):
        value = facts["query_observer"]
        provided["recorded_celery_query"] = {k: value[k] for k in ("task_id", "state", "observer_backend_kind", "observer_backend_db") if k in value}
    if isinstance(facts.get("original_celery_result"), dict):
        value = facts["original_celery_result"]
        provided["recorded_original_celery_query"] = {k: value[k] for k in ("task_id", "state", "error_type", "backend_db") if k in value}
    if isinstance(facts.get("native_worker_log"), str):
        task_id = facts.get("business_row", {}).get("id")
        lines = [line for line in facts["native_worker_log"].splitlines()
                 if task_id and task_id in line and ("TimeLimit" in line or "time limit" in line)]
        provided["recorded_native_worker_error_lines"] = lines
    if isinstance(facts.get("worker_computed_progress"), list):
        provided["recorded_worker_progress"] = [{k: value[k] for k in ("task_id", "output", "output_sha256", "computed_at") if k in value}
                                                  for value in facts["worker_computed_progress"]]
        provided["progress_origin"] = facts.get("partial_output_kind")
    if isinstance(facts.get("active_observation"), dict):
        native = facts["active_observation"]
        provided["recorded_worker_active"] = {"sampled_at": native.get("sampled_at"), "active": {
            worker: [{k: task[k] for k in ("id", "name", "hostname", "time_start", "acknowledged", "delivery_info") if k in task}
                     for task in tasks] for worker, tasks in (native.get("active") or {}).items()}}
    return provided


def archive_references(case_id, versions, bindings):
    """Expose saved archive chunks as candidates, never as selected gold."""
    refs = []
    for version_id in bindings.get(case_id, []):
        version = versions[version_id]
        for chunk in version["chunks"]:
            assert version["body"][chunk["start"]:chunk["end"]] == chunk["text"]
            refs.append({"title": version["title"], "source_id": version["source_id"],
                "source_version_id": version_id, "artifact_id": version["artifacts"]["parsed"]["id"],
                "chunk_id": chunk["id"], "start": chunk["start"], "end": chunk["end"], "quote": chunk["text"],
                "origin": "actual_saved_evaluation_archive_candidate_not_gold"})
    return refs


def public_package_history(packages, selected_phase):
    """Only actual samples predating the selected replay package are public."""
    chosen = next(p["package"] for p in packages if p["phase"] == selected_phase)
    start = min(datetime.fromisoformat(o["captured_at"].replace("Z", "+00:00")) for o in chosen["observations"])
    history = []
    for entry in packages:
        package = entry["package"]
        if (entry["phase"] == selected_phase or package["environment_id"] != chosen["environment_id"]
                or datetime.fromisoformat(package["finished_at"].replace("Z", "+00:00")) > start):
            continue
        history.append({**{key: package[key] for key in ("package_id", "fingerprint", "environment_id", "started_at", "finished_at")},
            "origin": "actual_preceding_mcp_package_historical_attachment",
            "observations": [{k: deepcopy(o[k]) for k in ("observation_id", "tool_name", "arguments", "result", "observed_at")}
                             for o in package["observations"]]})
    return sorted(history, key=lambda value: value["started_at"])


def prepare(output, variants, *, source_packet=SOURCE_PACKET, archive_acceptance=None, conflicts=None, document_proposals=None):
    sys.path.insert(0, str(ROOT / "src"))
    from techresearch.support.observation_packages import load_observation_package

    navigation, source = read(NAVIGATION), read(source_packet)
    proposed = {}
    if document_proposals is not None:
        suggestions = read(document_proposals)
        assert suggestions["source_packet_sha256"] == digest(source_packet) and suggestions["human_reviewed"] is False
        proposed = {row["case"]["id"]: row["points"] for row in suggestions["cases"]}
    bindings = {}
    if archive_acceptance is not None:
        archive = read(archive_acceptance)
        assert archive["status"] == "passed_actual_archived_input_index" and archive["human_reviewed"] is False
        bindings = archive["archive_case_bindings"]
    versions = {v["source_version_id"]: v for v in source["snapshot"]["versions"]}
    original = (ROOT / "data/support-agent/evaluation/candidates-v2.jsonl").read_bytes()
    candidates = [json.loads(line) for line in original.decode("utf-8").splitlines() if line.strip()]
    assert len(candidates) == 60 and {c["id"] for c in candidates} == {r["case"]["id"] for r in navigation["cases"]}
    output.mkdir(exist_ok=False)
    (output / "original-candidates.jsonl").write_bytes(original)
    for version_id, version in versions.items():
        write(output / "sources" / (version_id + ".json"), version)
    write(output / "source-packet-reference.json", {"path": str(source_packet), "sha256": digest(source_packet)})
    if archive_acceptance is not None:
        write(output / "archive-index-reference.json", {"path": str(archive_acceptance), "sha256": digest(archive_acceptance)})
    chosen, receipts = {}, []
    for directory in variants:
        receipt = read(directory / "acceptance.json")
        assert receipt["status"].startswith("passed_actual_") and receipt["cleanup"]["all_owned_resources_absent"]
        assert receipt["real_model_calls"] is False and receipt["agent_database_access"] is False
        index = read(directory / "variant-index.json")
        receipts.append({"path": str(directory), "sha256": digest(directory / "acceptance.json"),
                         "status": receipt["status"], "packages": len(index)})
        for entry in index:
            match = re.match(r"^(?:dev|holdout)-diag-\d{2}", entry["case_id"])
            assert match
            case_id = match[0]
            if entry["case_id"] == case_id:
                chosen[case_id] = (directory, index)
    assert len(chosen) == 24, "not_all_24_diagnosis_cases_have_primary_packages"
    primary_tasks = []
    cases, lines = [], ["# 60题完整证据审核工作簿（未签署）", "",
        "原题保留。资料候选、真实MCP观察、原生客户端/任务证据与人工审核栏分开。没有选gold、没有freeze、没有正式质量指标。",
        "", "审核者逐题核对两个必答点；资料范围正确不代表语义支持。填写review.json时保留问题和证据身份，仅填写审核栏。",
        "", "记录实际姓名/标识、带时区时间、每个必答点的依据与缺口；不要仅因脚本通过就批量签署。", "",
        "诊断回放由冻结采样支持，区别于当前真实环境。带private-facts的补充证据仅供审核者核对，不能作为模型的根因提示。", ""]
    for draft in navigation["cases"]:
        case, refs = draft["case"], list(draft["suggested_references"])
        case_id = case["id"]
        refs.extend(archive_references(case_id, versions, bindings))
        for point in proposed.get(case_id, []):
            refs.extend(point["candidate_references"])
        refs = list({(ref["source_version_id"], ref["chunk_id"], ref["start"], ref["end"]): ref for ref in refs}.values())
        if conflicts is not None and case_id == "dev-gap-04":
            refs.extend(read(conflicts / "conflicts.json")["cases"][case_id]["references"])
        for ref in refs:
            version = versions[ref["source_version_id"]]
            assert version["body"][ref["start"]:ref["end"]] == ref["quote"]
            destination = output / "sources" / (ref["source_version_id"] + ".json")
            if not destination.exists():
                write(destination, version)
        runtime, provided, saved_packages = [], {}, []
        if case["category"] == "diagnosis":
            directory, index = chosen[case_id]
            entries = [entry for entry in index if re.match(r"^(?:dev|holdout)-diag-\d{2}", entry["case_id"])[0] == case_id]
            primary = next(e for e in entries if e["case_id"] == case_id)
            primary_tasks.append(primary["task_ids"][-1])
            for entry in entries:
                start = directory / entry["path"]
                package = read(start / "package.json")
                loaded = load_observation_package(start, owner_id=package["owner_id"], environment_id=package["environment_id"])
                assert loaded == package
                saved_packages.append({"phase": entry["case_id"], "package": package})
                target = output / "runtime" / entry["case_id"]
                shutil.copytree(start, target)
                runtime.append({"phase": entry["case_id"], "package_id": package["package_id"],
                    "environment_id": package["environment_id"], "task_ids": entry["task_ids"],
                    "path": str(target.relative_to(output)).replace("\\", "/"),
                    "source_path": str(start), "source_sha256": digest(start / "package.json"),
                    "observation_ids": [o["observation_id"] for o in package["observations"]]})
            for suffix in ("", "-recovery", "-growth"):
                item = directory / "private-facts" / (case_id + suffix + ".json")
                if item.exists():
                    target = output / "reviewer-only" / (case_id + suffix + ".json")
                    target.parent.mkdir(exist_ok=True)
                    shutil.copyfile(item, target)
                    if suffix == "":
                        provided = public_provided_evidence(read(item))
                        write(output / "provided-evidence" / (case_id + ".json"), provided)
        finding = "候选参考尚未逐点确认；禁止把文字命中当成语义支持。"
        if case_id == "dev-diag-01" and not any("recovery" in r["phase"] for r in runtime):
            finding = "当前有任务完成证据，但缺少同任务队列先升后降采样，须补证据。"
        if case_id in {"holdout-diag-07", "holdout-diag-09"}:
            file = output / "reviewer-only" / (case_id + ".json")
            active = read(file).get("active_observation", {}).get("active", {})
            if not any(active.values()):
                finding = "原生active查询返回空；不能将题设active当成已验证，须补更长HTTP窗口。"
        phase = {"dev-diag-01": "dev-diag-01-recovery", "dev-diag-04": "dev-diag-04-fresh",
                 "dev-diag-07": "dev-diag-07-growth",
                 "dev-diag-08": "dev-diag-08-recovery", "dev-diag-11": "dev-diag-11-broker-recovered-worker-still-stopped",
                 "holdout-diag-04": "holdout-diag-04-recovery", "holdout-diag-10": "holdout-diag-10-recovery"}.get(case_id, case_id)
        if runtime:
            if phase not in {r["phase"] for r in runtime}:
                finding = "缺少原题要求的增长/恢复时点采样；当前包仅作候选，不能视为证据齐全。"
                phase = case_id
            history = public_package_history(saved_packages, phase)
            if history:
                provided["historical_mcp_packages"] = history
            recovery = output / "reviewer-only" / (case_id + "-recovery.json")
            if phase.endswith("-recovery") and recovery.exists():
                # These selected phases are collected after their saved HTTP
                # recovery response. Later recovery for a fault phase is private.
                recovered = public_provided_evidence(read(recovery))
                if recovered:
                    provided["recorded_prior_recovery_http"] = recovered
            growth = output / "reviewer-only" / (case_id + "-growth.json")
            if phase.endswith("-growth") and growth.exists():
                provided["recorded_additional_http_submission"] = public_provided_evidence(read(growth))
            write(output / "provided-evidence" / (case_id + ".json"), provided)
        item = {"case": case, "suggested_document_references": refs, "actual_runtime_packages": runtime,
                "evaluation_package_phase": phase if runtime else None,
                "provided_evidence": provided,
                "ai_point_suggestions": proposed.get(case_id, []),
                "ai_findings": finding, "review": {"decision": None, "reviewer": None, "reviewed_at": None,
                    "human_reviewed": False, "notes": "", "points": [{"point": point, "chunk_ids": [],
                    "observation_ids": [], "supplemental_paths": [], "supported": None, "gap": ""} for point in case["required_points"]]}}
        cases.append(item)
        case_lines = [f"# {case_id} · {case['category']} · {case['split']}", "", case["question"], "",
                      "family：" + case["family"], "", "## 必答点", ""]
        case_lines += [f"- [ ] {p} — 依据ID / 不足 / 备注：" for p in case["required_points"]]
        if case_id in proposed:
            case_lines += ["", "## AI逐点解释（不是gold或人审）", ""]
            case_lines += [f"- {point['point']}：{point['ai_explanation']}" for point in proposed[case_id]]
        case_lines += ["", "## 保存文档候选（未选gold）", ""]
        for ref in refs:
            case_lines += [f"### {ref['title']}", "", f"version={ref['source_version_id']}；chunk={ref['chunk_id']}；Unicode {ref['start']}:{ref['end']}",
                           "", "> " + ref["quote"].replace("\n", "\n> "), "",
                           f"[完整保存版本](../sources/{ref['source_version_id']}.json)", ""]
        if runtime:
            case_lines += ["## 用户随附的公开记录", "", f"[公开HTTP/原生探测/错误记录](../provided-evidence/{case_id}.json)", "",
                           "它们与MCP回放分开，两个实验方案获得相同附件。故障控制、私有状态与审核预期不进入模型。", "", "## 实际MCP采样", ""]
            for material in runtime:
                package = read(output / material["path"] / "package.json")
                case_lines += [f"### {material['phase']}", "", f"[原始包](../{material['path']}/package.json) · environment={material['environment_id']} · task={material['task_ids']}", "",
                               "| 工具 | 实际状态 | 原采样时间 | 观察ID |", "|---|---|---|---|"]
                case_lines += [f"| {o['tool_name']} | {o['result']['status']} {o['result'].get('error_code', '')} | {o['observed_at']} | {o['observation_id']} |" for o in package["observations"]]
                case_lines += [""]
            case_lines += [f"[审核者补充事实](../reviewer-only/{case_id}.json)（原生客户端/任务证据，不能伪装为MCP输出或根因提示）", ""]
        case_lines += ["AI核对：" + finding, "", "## 人工审核", "", "审核人：____  带时区时间：____", "",
                       "决定：通过 / 证据不足 / 不可回答 / 冲突需保留", "", "逐点支持与缺口说明：____", ""]
        target = output / "cases" / (case_id + ".md")
        target.parent.mkdir(exist_ok=True)
        target.write_text("\n".join(case_lines), encoding="utf-8")
        lines += [f"- [ ] [{case_id} · {case['category']}](cases/{case_id}.md)：{case['question']}"]
    assert len(primary_tasks) == len(set(primary_tasks)) == 24, "diagnosis_cases_share_primary_task"
    result = {"schema_version": "support-60-evidence-review-workbook-v1", "status": "unreviewed",
              "human_reviewed": False, "formal_ready": False, "created_at": datetime.now(UTC).isoformat(),
              "candidate_sha256": hashlib.sha256(original).hexdigest(), "source_navigation_sha256": digest(NAVIGATION),
              "variant_receipts": receipts, "cases": cases,
              "limitations": ["不是现有support-review-finalize的已审核packet；不能直接改bool进入正式执行",
                              "冲突归档与资料候选均须逐项核对，未选gold；AI参考不能代签真人", "当前没有正式质量指标"]}
    write(output / "review.json", result)
    (output / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    write(output / "manifest.json", {str(p.relative_to(output)).replace("\\", "/"): digest(p)
                                    for p in output.rglob("*") if p.is_file()})
    return {"cases": len(cases), "diagnosis_cases": len(chosen), "unique_primary_tasks": len(set(primary_tasks)),
            "human_reviewed": False, "formal_ready": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--variant", type=Path, action="append", required=True)
    parser.add_argument("--source-packet", type=Path, default=SOURCE_PACKET)
    parser.add_argument("--archive-acceptance", type=Path)
    parser.add_argument("--conflicts", type=Path)
    parser.add_argument("--document-proposals", type=Path)
    arguments = parser.parse_args()
    print(json.dumps(prepare(arguments.output, arguments.variant, source_packet=arguments.source_packet,
                             archive_acceptance=arguments.archive_acceptance, conflicts=arguments.conflicts,
                             document_proposals=arguments.document_proposals)))
