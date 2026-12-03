"""Opt-in real-model comparison over frozen, human-reviewed Lab recordings.

Default dry-run imports no deployment settings and creates nothing. Formal
quality remains unset until the generated answers receive a separate review.
No Lab control or live MCP connection is available to this experiment.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import inspect
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from support_diagnosis_replay import (
    canonical,
    compose_provenance,
    fingerprint,
    run_comparison,
    validate_human_case,
)

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_new(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def complete_result_bundle(path):
    path = Path(path)
    manifest = read(path.parent / "manifest.json")
    if path.name != "result.json" or set(manifest) != {"result.json", "answer-review.json"}:
        raise ValueError("complete_dev_result_bundle_required")
    if any((path.parent / name).is_symlink() or sha(path.parent / name) != value for name, value in manifest.items()):
        raise ValueError("dev_result_bundle_changed")
    return read(path)


def citation_review_slots(row):
    from techresearch.support.citation_format import reference_ids

    citations = {c["id"]: c for c in row.get("citations", [])}
    ids = list(dict.fromkeys([*reference_ids(row.get("answer") or ""), *citations]))
    return [{"id": name, "citation_sha256": fingerprint(citations[name]) if name in citations else None,
             "claims": []} for name in ids]


def load_reviewed(source_directory, reviewed_path, *, split=None, case_ids=None):
    """Validate immutable bundle files and explicit point-by-point declarations."""
    source_directory = Path(source_directory).resolve(strict=True)
    manifest = read(source_directory / "manifest.json")
    if not isinstance(manifest, dict) or not manifest:
        raise ValueError("source_bundle_manifest_required")
    present = {str(p.relative_to(source_directory)).replace("\\", "/") for p in source_directory.rglob("*")
               if p.is_file() and p != source_directory / "manifest.json"}
    if "review.json" not in manifest or set(manifest) != present:
        raise ValueError("source_bundle_manifest_incomplete")
    for relative, expected in manifest.items():
        path = source_directory / relative
        if (Path(relative).is_absolute() or not path.resolve(strict=True).is_relative_to(source_directory)
                or path.is_symlink() or getattr(path, "is_junction", lambda: False)() or sha(path) != expected):
            raise ValueError("source_bundle_modified")
    source, reviewed = read(source_directory / "review.json"), read(reviewed_path)
    if source.get("schema_version") != "support-60-evidence-review-workbook-v1":
        raise ValueError("source_workbook_schema")
    if set(source) != set(reviewed) or any(source[k] != reviewed[k] for k in source if k != "cases"):
        raise ValueError("review_workbook_identity_changed")
    originals = {c["case"]["id"]: c for c in source["cases"]}
    edited = {c["case"]["id"]: c for c in reviewed["cases"]}
    if len(originals) != 60 or len(edited) != len(reviewed["cases"]) or set(originals) != set(edited):
        raise ValueError("review_case_set_changed")
    for case_id, original in originals.items():
        if set(original) != set(edited[case_id]) or any(original[k] != edited[case_id][k] for k in original if k != "review"):
            raise ValueError("review_source_changed")
    selected = [c for c in source["cases"] if c["case"]["category"] == "diagnosis"
                and (split is None or c["case"]["split"] == split)]
    if case_ids:
        if len(case_ids) != len(set(case_ids)) or not set(case_ids) <= {c["case"]["id"] for c in selected}:
            raise ValueError("selected_case_scope")
        selected = [c for c in selected if c["case"]["id"] in case_ids]
    chunks = {c["id"] for path in (source_directory / "sources").glob("*.json") for c in read(path)["chunks"]}
    approved, packages = [], {}
    from techresearch.support.observation_packages import load_observation_package

    for original in selected:
        case_id = original["case"]["id"]
        observations = {v for item in original["actual_runtime_packages"] for v in item["observation_ids"]}
        supplements = {name for name in manifest if name.startswith("reviewer-only/" + case_id) and name.endswith(".json")}
        approved.append(validate_human_case(original, edited[case_id], allowed_chunks=chunks,
                                           allowed_observations=observations, allowed_supplements=supplements))
        phase = original["evaluation_package_phase"]
        chosen = next((p for p in original["actual_runtime_packages"] if p["phase"] == phase), None)
        if chosen is None:
            raise ValueError("evaluation_phase_missing")
        directory = source_directory / chosen["path"]
        raw = read(directory / "package.json")
        package = load_observation_package(directory, owner_id=raw["owner_id"], environment_id=raw["environment_id"])
        if package["package_id"] != chosen["package_id"]:
            raise ValueError("package_identity_changed")
        packages[case_id] = package
    if not approved:
        raise ValueError("no_diagnosis_cases_selected")
    return source, approved, packages


def experiment_identity(source_directory, reviewed_path, actual, cases, packages):
    from techresearch.support.answer import COMPOSE_SYSTEM
    from techresearch.support.graph import SYSTEM

    return {"schema_version": "support-diagnosis-comparison-conditions-v1",
        "mode": "frozen_observation_replay", "source_workbook_sha256": sha(Path(source_directory) / "review.json"),
        "reviewed_workbook_sha256": sha(reviewed_path), "configuration": actual,
        "selected_case_ids": [c["case"]["id"] for c in cases],
        "case_fingerprints": {c["case"]["id"]: fingerprint(c) for c in cases},
        "package_fingerprints": {k: v["fingerprint"] for k, v in packages.items()},
        "schemes": ["fixed_workflow", "react"], "max_decisions": 12, "max_tool_calls": 20, "max_seconds": 300,
        "context_limit": 12000, "observation_limit": 4000, "baseline_retrieval": "hybrid, original question once",
        "baseline_tool_order": "recorded acquisition order, each target once",
        "input_packaging": "separate_provided_evidence_v1",
        "provided_history_token_limit": 4000,
        "arm_order": "alternating by case ordinal", "actual_mcp_transport_calls": 0,
        "agent_system_sha256": hashlib.sha256(SYSTEM.encode()).hexdigest(),
        # Both arms intentionally use the existing general composer. Keep the
        # route explicit so a task-specific renderer changes the freeze
        # identity instead of silently changing the experiment.
        "compose_routes": {arm: compose_provenance() for arm in ("fixed_workflow", "react")},
        "compose_system_sha256": hashlib.sha256(COMPOSE_SYSTEM.encode()).hexdigest(),
        "experiment_files": {p.name: sha(p) for p in (Path(__file__), Path(__file__).with_name("support_diagnosis_replay.py"),
                                                     ROOT / "tests/live/support_bailian_recording.py")}}


def require_freeze(freeze, identity):
    if (freeze.get("schema_version") != "support-diagnosis-freeze-v1" or freeze.get("conditions") != identity
            or freeze.get("fingerprint") != fingerprint(identity)
            or not re.fullmatch(r"[a-f0-9]{64}", freeze.get("dev_result_sha256", ""))):
        raise ValueError("diagnosis_freeze_mismatch")


def validate_dev_result(path, identity, cases):
    """Bind an actual complete dev run before declaring frozen conditions."""
    result = complete_result_bundle(path)
    dev_ids = [c["case"]["id"] for c in cases if c["case"]["split"] == "dev"]
    conditions = dict(identity)
    conditions["selected_case_ids"] = dev_ids
    conditions["case_fingerprints"] = {k: v for k, v in identity["case_fingerprints"].items() if k in dev_ids}
    conditions["package_fingerprints"] = {k: v for k, v in identity["package_fingerprints"].items() if k in dev_ids}
    if (result.get("schema_version") != "support-diagnosis-raw-comparison-v1" or result.get("split") != "dev"
            or result.get("conditions") != conditions or result.get("conditions_fingerprint") != fingerprint(conditions)
            or result.get("actual_model_calls") is not True or result.get("actual_mcp_transport_calls") != 0
            or result.get("formal_quality_evaluation") is not False):
        raise ValueError("matching_actual_dev_result_required")
    expected = {(case_id, arm) for case_id in dev_ids for arm in ("fixed_workflow", "react")}
    rows = result.get("rows", [])
    if len(rows) != len(expected) or {(r.get("case_id"), r.get("arm")) for r in rows} != expected:
        raise ValueError("dev_result_denominator_mismatch")
    return sha(path)


async def execute(args):
    # Human declarations precede Settings, DB, provider construction and output.
    source, cases, packages = load_reviewed(args.source_bundle, args.reviewed, split=args.split, case_ids=args.case_id)
    from techresearch.support.experiment_config_v2 import validate_bound_runtime_config

    actual = validate_bound_runtime_config(read(args.actual))
    if args.freeze_output:
        if args.split is not None or args.case_id:
            raise ValueError("freeze_requires_all_24_diagnosis_cases")
        if len(cases) != 24:
            raise ValueError("freeze_requires_all_24_diagnosis_cases")
        identity = experiment_identity(args.source_bundle, args.reviewed, actual, cases, packages)
        if args.dev_result is None:
            raise ValueError("actual_dev_result_required_before_freeze")
        dev_hash = validate_dev_result(args.dev_result, identity, cases)
        # Freeze is an immutable declaration. Execution re-collects the actual
        # read-only runtime before any billable request.
        write_new(args.freeze_output, {"schema_version": "support-diagnosis-freeze-v1", "conditions": identity,
                                      "fingerprint": fingerprint(identity), "dev_result_sha256": dev_hash,
                                      "human_quality_reviewed": False})
        return {"status": "diagnosis_conditions_frozen", "actual_model_calls": False}
    if args.split is None or args.output is None or args.ownership is None:
        raise ValueError("execute_requires_split_output_ownership")
    # A holdout run validates the full 24-case freeze, then keeps only its split.
    if args.split == "holdout":
        if args.freeze is None:
            raise ValueError("holdout_requires_diagnosis_freeze")
        _, all_cases, all_packages = load_reviewed(args.source_bundle, args.reviewed)
        require_freeze(read(args.freeze), experiment_identity(args.source_bundle, args.reviewed, actual, all_cases, all_packages))
        if args.case_id:
            raise ValueError("holdout_requires_complete_split")
    output = Path(args.output).resolve()
    if output.exists() or output.parent != (ROOT / "artifacts/support-agent/S6").resolve():
        raise ValueError("fresh_direct_s6_output_required")
    ownership = read(args.ownership)
    if (ownership.get("database") != "research_test" or not re.fullmatch(r"b07[a-z0-9_]{8,100}", ownership.get("schema", ""))
            or ownership.get("owner_id") != actual["base_config"]["owner_id"]):
        raise ValueError("readonly_evaluation_scope_invalid")
    from sqlalchemy.engine import URL

    from techresearch import cli
    from techresearch.config import settings
    from techresearch.storage import make_sessions
    from techresearch.support import experiment_answer, tokenization
    from techresearch.support.answer import SupportEvidenceCatalog
    from techresearch.support.experiment_retrieval import SupportVerifiedRetrievalService
    from techresearch.support.index_snapshot import SupportIndexSnapshotService

    current = settings()
    if not current.dashscope_api_key:
        raise ValueError("model_configuration_required")
    schema, data_root = ownership["schema"], Path(ownership["data_root"]).resolve(strict=True)
    if not data_root.is_relative_to(ROOT) or data_root.is_symlink() or getattr(data_root, "is_junction", lambda: False)():
        raise ValueError("readonly_artifact_root_invalid")
    url = URL.create("postgresql+psycopg", username="research", password="research", host="127.0.0.1", port=15434,
                     database="research_test", query={"options": f"-csearch_path={schema},public -cdefault_transaction_read_only=on -cstatement_timeout=45000"})
    config = current.model_copy(update={"database_url": url.render_as_string(hide_password=False)})
    sessions = make_sessions(config)
    engine = sessions.kw["bind"]
    try:
        base, index = actual["base_config"], actual["base_config"]["corpus"]["index_snapshot"]
        bundle = SupportIndexSnapshotService(sessions, data_root, profile=index["embedding_profile"]).capture_bundle(base["owner_id"], index["version_ids"])
        counter = tokenization.QwenSizingCounter.from_directory(tokenization.DEFAULT_RESOURCE_DIR)
        citation_code = inspect.getsource(experiment_answer)
        current_base = cli.collect_retrieval_experiment_config(config, bundle, ROOT,
            compose_system=cli.COMPOSE_SYSTEM, citation_validation=citation_code)
        current_runtime = cli.collect_runtime_experiment_config(config, source_root=ROOT, citation_validation=citation_code,
            tokenizer_metadata={"tokenizer_id": counter.tokenizer_id, "counting_method": counter.counting_method}, owner_id=base["owner_id"])
        if canonical(cli.assemble_runtime_experiment_config(current_base, current_runtime)) != canonical(actual):
            raise ValueError("actual_configuration_is_stale")
        sys.path.insert(0, str(ROOT / "tests/live"))
        from support_bailian_recording import make_recording_bailian

        class Retrieval:
            service = SupportVerifiedRetrievalService(sessions, data_root, expected_index=index)

            async def search(self, owner_id, query, provider, *, scheme):
                result = await self.service.search_verified(owner_id, query, provider, scheme=scheme,
                                                           version_ids=index["version_ids"], limit=10)
                return result["hits"]

        providers = []

        def provider_factory(case_id, arm):
            provider = make_recording_bailian(config, run_id="diagnosis-comparison:" + case_id + ":" + arm, round_number=1)
            providers.append((case_id, arm, provider))
            return provider

        started = datetime.now(UTC).isoformat()
        rows = await run_comparison(cases, packages, provider_factory=provider_factory, retrieval=Retrieval(),
            owner_id=base["owner_id"], counter=counter, catalog=SupportEvidenceCatalog(sessions, base["owner_id"]))
        after = SupportIndexSnapshotService(sessions, data_root, profile=index["embedding_profile"]).capture_bundle(base["owner_id"], index["version_ids"])
        if canonical(bundle) != canonical(after):
            raise ValueError("readonly_corpus_changed_during_comparison")
        identity = experiment_identity(args.source_bundle, args.reviewed, actual, cases, packages)
        result = {"schema_version": "support-diagnosis-raw-comparison-v1", "split": args.split,
                  "conditions": identity, "conditions_fingerprint": fingerprint(identity), "started_at": started,
                  "freeze_sha256": sha(args.freeze) if args.split == "holdout" else None,
                  "finished_at": datetime.now(UTC).isoformat(), "human_reviewed_input_count": len(cases),
                  "actual_model_calls": any(provider.calls for _, _, provider in providers),
                  "actual_mcp_transport_calls": 0, "actual_broker_dispatch": False,
                  "formal_quality_evaluation": False, "human_quality": None,
                  "rows": rows, "model_requests": [{"case_id": c, "arm": arm, "requests": p.requests} for c, arm, p in providers]}
        output.mkdir(exist_ok=False)
        write_new(output / "result.json", result)
        write_new(output / "answer-review.json", {"schema_version": "support-diagnosis-answer-review-draft-v1",
            "result_sha256": sha(output / "result.json"), "human_reviewed": False,
            "rows": [{"case_id": row["case_id"], "arm": row["arm"], "answer_sha256": fingerprint(row.get("answer")),
                      "citation_reviews": citation_review_slots(row),
                      "reviewer": None, "reviewed_at": None, "required_points": [
                          {"point": point, "covered": None, "notes": ""}
                          for case in cases if case["case"]["id"] == row["case_id"] for point in case["case"]["required_points"]],
                      "citation_support": None, "scope_respected": None, "unsupported_claims": None,
                      "conclusion_appropriate": None, "notes": ""} for row in rows]})
        write_new(output / "manifest.json", {p.name: sha(p) for p in output.iterdir() if p.is_file()})
        return {"status": "raw_comparison_saved_requires_answer_review", "rows": len(rows), "formal_quality_evaluation": False}
    finally:
        engine.dispose()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--source-bundle", type=Path)
    parser.add_argument("--reviewed", type=Path)
    parser.add_argument("--actual", type=Path)
    parser.add_argument("--ownership", type=Path)
    parser.add_argument("--split", choices=["dev", "holdout"])
    parser.add_argument("--case-id", action="append")
    parser.add_argument("--freeze", type=Path)
    parser.add_argument("--freeze-output", type=Path)
    parser.add_argument("--dev-result", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if not args.execute:
        print(json.dumps({"status": "dry_run", "actual_model_calls": False, "formal_quality_evaluation": False}))
        return 0
    if any(value is None for value in (args.source_bundle, args.reviewed, args.actual)):
        parser.error("execution requires --source-bundle --reviewed --actual")
    try:
        result = asyncio.run(execute(args))
    except (ValueError, OSError, KeyError) as exc:
        code = str(exc) if isinstance(exc, ValueError) and re.fullmatch(r"[a-z0-9_]+", str(exc)) else type(exc).__name__
        print(json.dumps({"status": "rejected_or_failed", "code": code, "formal_quality_evaluation": False}))
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
