"""Build six explicit, unsigned conflict fixtures from saved evidence.

Self-authored version/report variants are clearly labelled; no fictional model
response, website fetch, production incident or human signature is attributed.
"""

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

ROOT = Path(__file__).resolve().parents[1]
S6 = ROOT / "artifacts/support-agent/S6"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build(output):
    packet_path = S6 / "B07-L4e-current-review-first/service-review-36/packet.json"
    packet = read(packet_path)
    versions = packet["snapshot"]["versions"]
    output.mkdir(exist_ok=False)
    entries = {}

    def excerpt(version, needle):
        point = version["body"].index(needle)
        chunk = next(c for c in version["chunks"] if c["start"] <= point < c["end"])
        start, end = max(chunk["start"], point - 150), min(chunk["end"], point + 650)
        quote = version["body"][start:end]
        assert chunk["text"][start-chunk["start"]:end-chunk["start"]] == quote
        return {"source_id": version["source_id"], "source_version_id": version["source_version_id"],
                "artifact_id": version["artifacts"]["parsed"]["id"], "chunk_id": chunk["id"],
                "title": version["title"], "uri": version["uri"], "start": start, "end": end, "quote": quote,
                "origin": "actual_saved_official_or_project_document"}

    config = next(v for v in versions if "celery-configuration" in v["title"])
    optimization = next(v for v in versions if "celery-optimizing" in v["title"])
    entries["dev-gap-04"] = {"kind": "actual_saved_manual_comparison", "references": [
        excerpt(config, "worker_prefetch_multiplier"), excerpt(optimization, "multiplier value to be one")],
        "ai_note": "一份描述默认4，另一份按长任务场景建议1；必须保留适用条件。两份资料均为Celery5.5.3，部署组件版本仍未知，不能伪造资料版本冲突。是否满足原题须真人确认。"}

    def fixture_version(case_id, uri, name, body):
        raw = body.encode("utf-8")
        path = output / case_id / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
        return {"uri": uri, "source_id": str(uuid5(NAMESPACE_URL, uri)),
                "source_version_id": str(uuid5(NAMESPACE_URL, uri + ":" + digest(raw))),
                "path": str(path.relative_to(output)).replace("\\", "/"), "sha256": digest(raw),
                "saved_at": datetime.now(UTC).isoformat(), "source_kind": "self_authored_evaluation_fixture",
                "database_imported": False, "vector_indexed": False, "body": body}

    uri = "support-fixture://dev/source-snapshots/routing.md"
    first = fixture_version("dev-gap-05", uri, "version-1.md", "# 自建版本取舍样本\n\n本次路由目标：support.demo.bulk。\n这是评测用自建手册，不是官方文档或生产配置。\n")
    second = fixture_version("dev-gap-05", uri, "version-2.md", "# 自建版本取舍样本\n\n本次路由目标：support.demo.interactive。\n这是同一自建资料地址的新保存内容，不表示生产环境已经应用。\n")
    assert first["uri"] == second["uri"] and first["sha256"] != second["sha256"]
    entries["dev-gap-05"] = {"kind": "self_authored_actual_saved_version_pair", "versions": [first, second],
                             "ai_note": "两个实际文件、同一逻辑地址、不同hash与保存时点。不能凭新文件存在断言运行环境使用新配置。"}

    manual = next(v for v in versions if "生命周期" in v["title"])
    manual_ref = excerpt(manual, "task.started")
    runtime_root = S6 / "B07-remaining-variants-first"

    def observations(phase):
        package = read(runtime_root / "public-packages" / phase / "package.json")
        return package, package["observations"]

    abnormal, rows = observations("dev-diag-05")
    worker = next(o for o in rows if o["tool_name"] == "get_worker_status")
    assert worker["result"].get("reachable") is False
    entries["dev-gap-06"] = {"kind": "normative_document_vs_actual_runtime", "reference": manual_ref,
        "runtime": worker, "package_id": abnormal["package_id"], "package_path": str(runtime_root / "public-packages/dev-diag-05"),
        "ai_note": "手册描述应经过的任务生命周期；实际同环境worker无控制响应。规范和采样不能互相覆盖，也不能仅据ping认定进程退出。"}

    good, rows = observations("dev-diag-02")
    healthy = next(o for o in rows if o["tool_name"] == "check_database_connection")
    bad, rows = observations("holdout-diag-02")
    failed = next(o for o in rows if o["tool_name"] == "check_database_connection")
    assert healthy["environment_id"] == failed["environment_id"] and healthy["observed_at"] < failed["observed_at"]
    assert healthy["result"]["status"] == "ok" and failed["result"]["status"] == "error"
    entries["holdout-gap-04"] = {"kind": "actual_same_environment_opposing_samples_at_different_times",
        "observations": [healthy, failed], "packages": [good["package_id"], bad["package_id"]],
        "ai_note": "同一独立Lab/同一PG目标，较早成功与较晚失败都保留；不能将不同时刻无条件合并成现在的状态。"}

    uri = "support-fixture://holdout/report-version/http-policy.md"
    old = fixture_version("holdout-gap-05", uri, "policy-old.md", "# 自建HTTP配置样本\n\n该版本HTTP请求超时为2秒。\n")
    new = fixture_version("holdout-gap-05", uri, "policy-new.md", "# 自建HTTP配置样本\n\n该版本HTTP请求超时为8秒。\n")
    report = {"origin": "intentionally_constructed_evaluation_report_no_model",
              "body": "新版手册中的HTTP请求超时为8秒。[D1]",
              "citations": [{"id": "D1", "source_version_id": old["source_version_id"], "quote": old["body"],
                             "start": 0, "end": len(old["body"])}]}
    write(output / "holdout-gap-05/report.json", report)
    (output / "holdout-gap-05/report.md").write_text(report["body"] + "\n\n[D1] " + old["body"], encoding="utf-8")
    entries["holdout-gap-05"] = {"kind": "self_authored_intentional_report_version_mismatch",
        "versions": [old, new], "report": report, "ai_note": "旧引用原文位置合法，但不支持正文8秒；这是有意构造的报告变体，不假称某次模型输出。"}

    browser = ROOT / "output/playwright/support-bailian-recovery-fourth"
    interrupted = read(browser / "execution-1.json")
    run_id = read(browser / "browser-evidence.json")["interrupted_run_id"]
    run = next(r for r in interrupted["snapshot"]["runs"] if r["id"] == run_id)
    message = next(m for m in interrupted["snapshot"]["messages"] if m["run_id"] == run_id and m["role"] == "assistant")
    assert run["status"] != "completed" and message["content"]
    entries["holdout-gap-06"] = {"kind": "actual_provider_cut_with_persisted_draft",
        "run": run, "draft": message, "events": [e for e in interrupted["events"] if e["type"].startswith("run.")],
        "source_path": str(browser / "execution-1.json"), "source_sha256": digest((browser / "execution-1.json").read_bytes()),
        "ai_note": "已保存正文不能改变持久化的非completed终态。草稿外观完整与否需阅读实际正文；不伪造完整输出。"}

    result = {"schema_version": "support-six-conflict-evidence-draft-v1", "human_reviewed": False, "formal_ready": False,
              "source_packet_sha256": digest(packet_path.read_bytes()), "cases": entries,
              "limitations": ["两个自建版本/报告样本尚未导入正式评测索引", "dev-gap-04的不同建议有场景差异，不能强称资料版本冲突", "未填gold或真人签署"]}
    write(output / "conflicts.json", result)
    for case_id, value in entries.items():
        write(output / (case_id + ".json"), value)
    (output / "README.md").write_text("# 六道冲突题实际材料（待真人审核）\n\n"
        + "\n".join(f"- [{case_id}]({case_id}.json)：{value['ai_note']}" for case_id, value in entries.items())
        + "\n\n自建文件明确标注为评测样本；不冒充官方资料、生产配置或模型回答。尚未导入评测索引，不能直接freeze。\n", encoding="utf-8")
    write(output / "manifest.json", {str(p.relative_to(output)).replace("\\", "/"): digest(p.read_bytes())
                                    for p in output.rglob("*") if p.is_file()})
    return {"conflict_cases": len(entries), "human_reviewed": False, "formal_ready": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    print(json.dumps(build(parser.parse_args().output)))
