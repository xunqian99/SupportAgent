"""Opt-in real-model three-round diagnosis smoke acceptance.

Default dry-run imports only the standard library. Resource construction and
prepared-scope loading remain behind explicit execution and its later tests.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
S6 = ROOT / "artifacts" / "support-agent" / "S6"


class CheckFailed(ValueError):
    """A fixed local failure code, without credentials or upstream bodies."""


def check(condition, code):
    if not condition:
        raise CheckFailed(code)


def initial_receipt():
    """Start with no execution or quality claims; actual evidence adds facts."""
    return {
        "schema_version": "support-bailian-three-round-live-v1",
        "status": "not_run",
        "actual_model_calls": False,
        "resources_created": False,
        "formal_quality_evaluation": False,
        "human_review_performed": False,
        "gold_selected": False,
        "actual_broker_dispatch": False,
    }


def guard_output_directory(requested):
    """Reserve exactly one fresh direct S6 directory without following links."""
    requested = Path(requested)

    def link_like(path):
        return path.is_symlink() or getattr(path, "is_junction", lambda: False)()

    if requested.exists() or link_like(requested):
        raise FileExistsError("fresh_output_required")
    root = S6.resolve(strict=True)
    destination = requested.resolve(strict=False)
    check(destination.parent == root and destination != root, "output_must_be_direct_s6_child")
    for parent in (requested.parent.absolute(), *requested.parent.absolute().parents):
        check(not link_like(parent), "output_ancestor_link")
    destination.mkdir(exist_ok=False)
    return destination


def timestamp():
    return datetime.now(UTC).isoformat()


def failure_at(stage, exc):
    value = {"step": stage, "error_type": type(exc).__name__}
    if isinstance(exc, CheckFailed):
        value["reason"] = str(exc)
    return value


def write_json(path, value, *, secrets=()):
    raw = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    check(not any(secret and secret in raw for secret in secrets), "credential_in_public_evidence")
    with path.open("x", encoding="utf-8") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def write_text(path, value, *, secrets=()):
    check(not any(secret and secret in value for secret in secrets), "credential_in_public_report")
    with path.open("x", encoding="utf-8") as stream:
        stream.write(value)
        stream.flush()
        os.fsync(stream.fileno())


def _prepared_scope(prepared, facts, preparation, check_prepared_scope):
    path = Path(prepared)
    check(path.name == "ownership.json" and not facts.link_like(path), "prepared_ownership_file_invalid")
    for ancestor in (path.parent.absolute(), *path.parent.absolute().parents):
        check(not facts.link_like(ancestor), "prepared_ownership_ancestor_link")
    path = path.resolve(strict=True)
    check(path.parent.parent == S6.resolve(strict=True), "prepared_directory_outside_s6")
    identities = {"prepared_ownership": facts.file_identity(path)}
    owned = facts.read_json(path)
    check_prepared_scope(owned)
    acceptance_path = path.parent / owned["acceptance_file"]
    identities["prepared_acceptance"] = facts.file_identity(acceptance_path)
    acceptance = facts.read_json(acceptance_path)
    preparation.check_prepared(acceptance)
    check(acceptance.get("actual_model_calls") is False
          and acceptance.get("owner_id") == owned["owner_id"]
          and acceptance.get("target_schema") == owned["schema"]
          and acceptance.get("physical_instance_id") == owned["physical_instance_id"]
          and acceptance.get("target", {}).get("schema") == owned["schema"]
          and acceptance.get("target", {}).get("corpus_snapshot_fingerprint") == owned["corpus_snapshot_fingerprint"]
          and acceptance.get("target", {}).get("index_snapshot_fingerprint") == owned["index_snapshot_fingerprint"],
          "prepared_acceptance_scope_mismatch")
    data_root = Path(owned["data_root"])
    check(data_root.is_absolute() and not facts.link_like(data_root), "prepared_corpus_path_invalid")
    for ancestor in data_root.parents:
        check(not facts.link_like(ancestor), "prepared_corpus_ancestor_link")
    data_root = data_root.resolve(strict=True)
    check(data_root == path.parent / "sources" and acceptance.get("target_data_root") == str(data_root),
          "prepared_corpus_scope_mismatch")
    return owned, data_root, path, acceptance_path, identities


def _public_provider_calls(provider):
    fields = {"kind", "model", "usage", "reported_usage", "seconds", "status", "error",
              "input_count", "input_sha256", "dimensions", "response_valid", "finish_reason", "structured_error",
              "enable_thinking", "thinking_budget", "response_root_type", "structured_output_mode", "response_format_sha256"}
    return [{name: deepcopy(value) for name, value in call.items() if name in fields}
            for call in provider.calls]


def _corpus_receipt(bundle):
    """Keep identities for the compared corpus without duplicating its text."""
    return {"corpus_snapshot_fingerprint": bundle["snapshot"]["fingerprint"],
            "index_snapshot": deepcopy(bundle["index_snapshot"])}


def _saved_round(store, sessions, owner_id, accepted, provider, worker_result, round_number):
    from sqlalchemy import select

    from techresearch.storage import SupportCallReservation, SupportRun, SupportRunAttempt

    snapshot = store.snapshot(owner_id, accepted["conversation_id"])
    events = store.events_after(owner_id, accepted["run_id"])
    with sessions() as session:
        run = session.get(SupportRun, accepted["run_id"])
        check(run is not None, "persisted_round_run_missing")
        quota = {name: getattr(run, name) for name in (
            "attempt", "status", "decision_calls", "tool_calls", "active_ms", "max_attempts",
            "max_decisions", "max_tool_calls", "max_active_ms", "max_wall_ms",
        )}
        calls = list(session.scalars(select(SupportCallReservation).where(
            SupportCallReservation.run_id == accepted["run_id"],
        ).order_by(SupportCallReservation.reserved_at, SupportCallReservation.id)))
        ledger = [{name: getattr(call, name) for name in (
            "id", "attempt", "category", "invocation_key", "operation_key", "status", "request_fingerprint",
        )} for call in calls]
        attempts = list(session.scalars(select(SupportRunAttempt).where(
            SupportRunAttempt.run_id == accepted["run_id"],
        ).order_by(SupportRunAttempt.attempt)))
        attempt_rows = [{name: getattr(attempt, name) for name in ("attempt", "status", "active_ms")}
                        for attempt in attempts]
    return {
        "round": round_number, "accepted": deepcopy(accepted), "snapshot": snapshot,
        "events": events, "model_requests": provider.requests,
        "provider_calls": _public_provider_calls(provider), "worker_result": worker_result,
        "quota": quota, "call_ledger": ledger, "attempts": attempt_rows,
    }


def _run_three_rounds(config, sessions, owner_id, lab, output, receipt, secrets):
    from support_bailian_recording import make_recording_bailian
    from support_three_round_assertions import check_three_rounds

    from techresearch import worker
    from techresearch.support.context import EnvironmentCatalog
    from techresearch.support.events import SupportEventStore
    from techresearch.support.reports import SupportReportService

    originals = {name: getattr(worker, name) for name in ("settings", "make_sessions", "Bailian")}
    providers, rounds, accepted = [], [], None
    store = SupportEventStore(sessions, catalog=EnvironmentCatalog(config.support_environments))
    current_provider = None
    prompts = (
        "后台任务提交后一直没有结果，帮我排查一下。",
        (f"环境是 {lab.environment_id}，服务是 worker。请查询当前 worker 和队列 {lab.queue} 的状态，"
         "并参考知识库手册说明应该如何判断，区分文档知识与本次实时观察。"),
        "它现在怎么样？请重新看看当前状态。",
    )
    try:
        worker.settings = lambda: config
        worker.make_sessions = lambda selected: sessions
        worker.Bailian = lambda selected: current_provider
        conversation = store.create_conversation(owner_id, "真实模型三轮诊断验收")
        conversation_id = conversation["id"]
        receipt["conversation_id"] = conversation_id
        for number, question in enumerate(prompts, 1):
            if number == 3:
                task = lab.new_completed_task("three-round-fresh-followup-task")
                receipt["followup_task"] = task
                write_json(output / "fresh-task-before-round-3.json", task, secrets=secrets)
            patch = {}
            if number == 2:
                until = datetime.now(UTC)
                patch = {"environment_id": lab.environment_id, "service_id": "worker",
                         "time_range": {"since": (until - timedelta(minutes=10)).isoformat(),
                                        "until": until.isoformat()}}
            arguments = {"conversation_id": conversation_id}
            if patch:
                previous_revision = rounds[-1]["snapshot"]["conversation"]["context_revision"]
                arguments.update(context_patch=patch, expected_context_revision=previous_revision)
            accepted = store.append_user_message(
                owner_id, "真实模型三轮诊断验收", question, str(uuid4()), **arguments,
            )
            conversation_id = accepted["conversation_id"]
            current_provider = make_recording_bailian(config, run_id=accepted["run_id"], round_number=number)
            providers.append(current_provider)
            worker_result = None
            try:
                worker_result = worker.support_run.run(accepted["run_id"])
            finally:
                # A partial or failed run remains observable even when the
                # actual worker call raises; no fake replacement is appended.
                saved = _saved_round(store, sessions, owner_id, accepted, current_provider,
                                     worker_result, number)
                rounds.append(saved)
                receipt["rounds"] = rounds
                write_json(output / f"round-{number}.json", saved, secrets=secrets)
            expected_status = "awaiting_input" if number == 1 else "completed"
            selected_run = next(row for row in saved["snapshot"]["runs"] if row["id"] == accepted["run_id"])
            check(selected_run["status"] == expected_status, "actual_round_did_not_reach_required_state")
            if number > 1:
                report = SupportReportService(sessions).create(owner_id, accepted["run_id"])
                write_text(output / f"round-{number}-report.md", report["markdown"], secrets=secrets)
                write_text(output / f"round-{number}-report.html", report["html"], secrets=secrets)
            print(json.dumps({"stage": "actual_round_saved", "round": number,
                              "status": selected_run["status"]}), flush=True)
        check_three_rounds(rounds, environment_id=lab.environment_id)
    finally:
        for name, original in originals.items():
            setattr(worker, name, original)
        receipt["worker_dependencies_restored"] = all(getattr(worker, name) is value
                                                       for name, value in originals.items())
        receipt["actual_model_calls"] = any(provider.calls for provider in providers)
        receipt["provider_attempts"] = [{"round": index, "calls": _public_provider_calls(provider)}
                                        for index, provider in enumerate(providers, 1)]


def execute(prepared, image, requested, config_path=None):
    """Run three actual worker rounds against one freshly owned healthy Lab."""
    # Credential absence stops before even creating the output directory or
    # constructing a DB/Docker factory. Never echo a Settings object or key.
    from techresearch.config import settings

    current = settings()
    if not current.dashscope_api_key:
        blocked = initial_receipt()
        blocked.update(status="blocked_configuration", reason="DASHSCOPE_API_KEY_missing")
        print(json.dumps(blocked, ensure_ascii=False))
        return 2
    check(type(image) is str and re.fullmatch(r"sha256:[0-9a-f]{64}", image) is not None,
          "explicit_immutable_image_required")
    output = guard_output_directory(requested)
    receipt = initial_receipt()
    receipt.update(status="running", started_at=timestamp(), rounds=[], resources_creation_attempted=False,
                   worker_entry="direct support_run.run; no broker dispatch")
    facts = lab = bound = None
    original_engine = agent_engine = original_sessions = agent_sessions = None
    original_service = agent_service = None
    owned = retained = expected = None
    data_root = retained_root = None
    original_before = agent_before = files_before = retained_files_before = None
    tracked_before = source_before = None
    tracked = {}
    secrets = [current.dashscope_api_key]
    failure, stage = None, "preflight"
    try:
        import support_bailian_recording as recording
        import support_diagnosis_lab as lab_helper
        import support_diagnosis_lab_check as lab_check
        import support_diagnosis_prepare_check as preparation
        import support_runtime_config_v2_check as facts
        import support_three_round_assertions as assertions
        import supportlab_fault_delay_check as bound
        from sqlalchemy import URL, create_engine, inspect
        from sqlalchemy.orm import sessionmaker

        from techresearch.config import Settings
        from techresearch.support.experiment_config_v2 import validate_bound_runtime_config
        from techresearch.support.index_snapshot import SupportIndexSnapshotService
        from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

        owned, data_root, prepared_path, acceptance_path, prepared_identities = _prepared_scope(
            prepared, facts, preparation, lab_check.check_prepared_scope,
        )
        declared_path = Path(config_path) if config_path is not None else S6 / "B07-L5d5-current-config-second" / "config.json"
        declared = validate_bound_runtime_config(facts.read_json(declared_path))
        expected = declared["base_config"]["corpus"]["index_snapshot"]
        check(expected["owner_id"] == owned["owner_id"]
              and expected["fingerprint"] == owned["index_snapshot_fingerprint"]
              and expected["corpus_snapshot_fingerprint"] == owned["corpus_snapshot_fingerprint"]
              and expected["version_ids"] == owned["version_ids"], "prepared_declared_index_mismatch")
        check(expected["embedding_profile"] == {
            "model": current.embedding_model, "dimensions": current.embedding_dimensions,
            "profile_version": "bailian-v1"}, "current_embedding_profile_mismatch")
        retained = facts.read_json(facts.OWNERSHIP)
        check(retained["database"] == "research_test" and type(retained["port"]) is int
              and retained["port"] == 15434
              and re.fullmatch(r"b07l4d_[0-9a-f]{32}", retained["schema"]) is not None
              and retained["owner_id"] == owned["owner_id"], "retained_source_scope_invalid")
        retained_root = Path(retained["data_root"]).resolve(strict=True)
        check(retained_root.is_relative_to(ROOT.resolve(strict=True)), "retained_source_root_outside_project")
        for path in (Path(retained["data_root"]), *Path(retained["data_root"]).parents):
            check(not facts.link_like(path), "retained_source_root_link")
        tracked = {
            "prepared_ownership": prepared_path, "prepared_acceptance": acceptance_path,
            "retained_ownership": facts.OWNERSHIP, "config": declared_path,
            "candidates": facts.CANDIDATES, "unsigned_packet": facts.UNSIGNED_PACKET,
            "uv_lock": ROOT / "uv.lock", "pyproject": ROOT / "pyproject.toml",
            "driver": Path(__file__).resolve(), "recording_helper": Path(recording.__file__).resolve(),
            "assertion_helper": Path(assertions.__file__).resolve(),
            "lab_helper": Path(lab_helper.__file__).resolve(), "facts_helper": Path(facts.__file__).resolve(),
            "prepare_helper": Path(preparation.__file__).resolve(),
        }
        tracked_before = {name: facts.file_identity(path) for name, path in tracked.items()}
        check(all(tracked_before[name] == value for name, value in prepared_identities.items()),
              "prepared_files_changed_during_preflight")
        source_before = facts.source_hashes()
        files_before = facts.tree_inventory(data_root)
        retained_files_before = facts.tree_inventory(retained_root)
        check(len(files_before) == len(retained_files_before) == 42
              and {name: row["sha256"] for name, row in files_before.items()}
              == {name: row["sha256"] for name, row in retained_files_before.items()},
              "prepared_original_corpus_file_mismatch")
        counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
        receipt["tokenizer"] = {"tokenizer_id": counter.tokenizer_id, "counting_method": counter.counting_method}
        receipt.update(owner_id=owned["owner_id"], prepared_schema=owned["schema"], image_id=image)

        def url(schema, *, readonly):
            return URL.create("postgresql+psycopg", username="research", password="research",
                              host="127.0.0.1", port=15434, database="research_test",
                              query={"options": f"-csearch_path={schema},public -cdefault_transaction_read_only={'on' if readonly else 'off'} -cstatement_timeout=45000",
                                     "connect_timeout": "5"})

        stage = "database_baseline"
        original_engine = create_engine(url(retained["schema"], readonly=True), pool_pre_ping=True)
        original_sessions = sessionmaker(original_engine, expire_on_commit=False)
        original_service = SupportIndexSnapshotService(original_sessions, retained_root,
                                                      profile=expected["embedding_profile"])
        original_before = facts.capture_database(original_sessions, original_service,
                                                 retained["schema"], retained, expected)
        check(len(original_before["table_digests"]) == 26, "retained_original_table_count")
        agent_url = url(owned["schema"], readonly=False)
        agent_engine = create_engine(agent_url, pool_pre_ping=True)
        agent_sessions = sessionmaker(agent_engine, expire_on_commit=False)
        agent_service = SupportIndexSnapshotService(agent_sessions, data_root, profile=expected["embedding_profile"])
        agent_before = agent_service.capture_bundle(owned["owner_id"], owned["version_ids"])
        check(agent_before["index_snapshot"] == expected
              and agent_before["snapshot"]["fingerprint"] == expected["corpus_snapshot_fingerprint"],
              "prepared_actual_index_mismatch")
        check(len(inspect(agent_engine).get_table_names(schema=owned["schema"])) == 30,
              "prepared_checkpoint_table_count")
        stage = "new_lab_construction"
        lab_output = output / "lab"
        lab_output.mkdir(exist_ok=False)
        lab = lab_helper.make_diagnosis_lab(lab_output, image_id=image, agent_owner_id=owned["owner_id"])
        secrets.extend(lab.secret_values)
        receipt.update(instance_id=lab.owner, environment_id=lab.environment_id)
        lab.record.update(stage_scope="B07-L6b_actual_model_three_round_diagnosis",
                          agent_owner_id=owned["owner_id"], physical_instance_id=lab.owner,
                          owner_field_semantics="physical_instance_tag")
        lab.snapshot_sources()
        lab.source_proof("initial")
        stage = "prepare_delay"
        ready = lab.host_cli("prepare-delay", extra=("--delay-directory", str(lab.runtime_directory)))
        check(ready["stdout_json"].get("created") is True and lab.actual_delay_ms() == 0,
              "fresh_zero_delay_configuration_required")
        stage = "new_lab_services"
        receipt["resources_creation_attempted"] = True
        lab.image_lock_proof()
        lab.prepare_services()
        receipt["resources_created"] = True
        lab.register_and_bind()
        check(lab.manifest["owner_id"] == owned["owner_id"] and lab.manifest["instance_id"] == lab.owner,
              "actual_lab_account_binding")
        receipt["actual_task"] = lab.new_completed_task("three-round-preflight-task")
        l2 = bound.faults.l3a.l2
        observed = lab.docker("container", "exec", lab.resources["mcp"], "python", "-c",
                              l2.MCP_RUNTIME_PROGRAM, json.dumps(sorted(l2.L2_MODULE_PATHS)))
        runtime = json.loads(observed.stdout)["config"]
        lab_helper.assert_diagnosis_probe_configuration(lab, runtime)
        resource_ids = dict(lab.resources)
        config = Settings(
            _env_file=None, database_url=agent_url.render_as_string(hide_password=False),
            redis_url="redis://127.0.0.1:1/0", dashscope_api_key=current.dashscope_api_key,
            model_base_url=current.model_base_url, chat_model=current.chat_model,
            support_compose_thinking=current.support_compose_thinking,
            support_decision_json_schema=current.support_decision_json_schema,
            embedding_model=current.embedding_model, embedding_dimensions=current.embedding_dimensions,
            rerank_model=current.rerank_model, rerank_url=current.rerank_url,
            langfuse_public_key="", langfuse_secret_key="", data_dir=str(output / "unused-raw"),
            support_environments=[{"id": lab.environment_id, "title": "本次独立任务演示环境",
                                   "owner_ids": [owned["owner_id"]],
                                   "service_ids": ["worker", "api", "redis", "postgres", "downstream"]}],
            support_mcp_connections=[{"environment_id": lab.environment_id,
                                     "url": "http://127.0.0.1:" + str(lab.ports["mcp"]) + "/mcp",
                                     "token": lab.mcp_token}],
        )
        receipt["model_configuration"] = {name: getattr(config, name) for name in (
            "chat_model", "embedding_model", "embedding_dimensions", "rerank_model", "support_compose_thinking", "support_decision_json_schema",
        )}
        stage = "actual_three_worker_rounds"
        _run_three_rounds(config, agent_sessions, owned["owner_id"], lab, output, receipt, secrets)
        stage = "final_lab_proofs"
        check(resource_ids == lab.resources, "lab_physical_resources_changed")
        lab.mcp_runtime_proof("final")
        lab.source_proof("final")
        check(lab.manifest_path.read_bytes() == lab.manifest_bytes
              and lab.binding_path.read_bytes() == lab.binding_bytes and lab.actual_delay_ms() == 0,
              "lab_control_files_changed")
    except BaseException as exc:
        failure = failure_at(stage, exc)
    finally:
        if lab is not None:
            try:
                lab.collect_diagnostics()
            except BaseException as exc:
                receipt["lab_diagnostic_failure"] = failure_at("lab_diagnostics", exc)
                failure = failure or receipt["lab_diagnostic_failure"]
            try:
                lab.cleanup()
                receipt["cleanup"] = lab.record.get("cleanup")
                if receipt["resources_created"]:
                    bound.assert_delay_resources_and_volume_cleaned(
                        receipt["cleanup"], lab.resources, postgres_volume_id=lab.volumes["postgres"][0],
                    )
                    for role, identity in lab.resources.items():
                        check(lab.absent("network" if role == "network" else "container", identity),
                              "owned_lab_resource_still_present")
                    check(lab.absent("volume", lab.volumes["postgres"][0]), "owned_lab_pg_volume_still_present")
                    receipt["all_seven_resources_and_postgres_volume_absent"] = True
            except BaseException as exc:
                receipt["cleanup_failure"] = failure_at("lab_cleanup", exc)
                failure = failure or receipt["cleanup_failure"]
        preservation, errors = {}, []
        if original_before is not None:
            try:
                after = facts.capture_database(original_sessions, original_service, retained["schema"], retained, expected)
                preservation.update(original_database_before=original_before, original_database_after=after,
                                    original_database_unchanged=original_before == after)
                check(original_before == after, "original_source_database_changed")
            except BaseException as exc:
                errors.append(failure_at("original_database_after", exc))
        if agent_before is not None:
            try:
                after = agent_service.capture_bundle(owned["owner_id"], owned["version_ids"])
                preservation.update(agent_corpus_before=_corpus_receipt(agent_before),
                                    agent_corpus_after=_corpus_receipt(after),
                                    agent_corpus_unchanged=agent_before == after)
                check(agent_before == after, "agent_corpus_or_index_changed")
            except BaseException as exc:
                errors.append(failure_at("agent_corpus_after", exc))
        for label, root, before in (("prepared_corpus", data_root, files_before),
                                    ("retained_corpus", retained_root, retained_files_before)):
            if before is None:
                continue
            try:
                after = facts.tree_inventory(root)
                preservation[label] = {"before": before, "after": after, "unchanged": before == after}
                check(before == after, "corpus_files_changed")
            except BaseException as exc:
                errors.append(failure_at(label + "_after", exc))
        if tracked_before is not None:
            try:
                after = {name: facts.file_identity(path) for name, path in tracked.items()}
                preservation.update(inputs_before=tracked_before, inputs_after=after,
                                    inputs_unchanged=tracked_before == after)
                check(tracked_before == after, "tracked_inputs_changed")
            except BaseException as exc:
                errors.append(failure_at("tracked_inputs_after", exc))
        if source_before is not None:
            try:
                after = facts.source_hashes()
                preservation.update(source_hashes_before=source_before, source_hashes_after=after,
                                    source_files_unchanged=source_before == after)
                check(source_before == after, "implementation_sources_changed")
            except BaseException as exc:
                errors.append(failure_at("source_hashes_after", exc))
        receipt["preservation"] = preservation
        if errors:
            receipt["preservation_errors"] = errors
            failure = failure or errors[0]
        for label, engine in (("agent", agent_engine), ("original", original_engine)):
            if engine is None:
                continue
            try:
                returned = engine.pool.checkedout() == 0
                receipt[label + "_connections_returned"] = returned
                check(returned, "database_connections_not_returned")
            except BaseException as exc:
                failure = failure or failure_at(label + "_connection_cleanup", exc)
            finally:
                try:
                    engine.dispose()
                    receipt[label + "_engine_disposed"] = True
                except BaseException as exc:
                    failure = failure or failure_at(label + "_engine_dispose", exc)
        receipt["finished_at"] = timestamp()
        receipt["status"] = "passed_actual_model_three_round_smoke" if failure is None else "failed_actual_three_round_smoke"
        if failure is not None:
            receipt["failure"] = failure
        write_json(output / "acceptance.json", receipt, secrets=secrets)
        write_json(output / "checksums.json", {
            path.relative_to(output).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(output.rglob("*")) if path.is_file() and path.name != "checksums.json"
        })
    print(json.dumps({"status": receipt["status"], "actual_model_calls": receipt["actual_model_calls"],
                      "rounds": len(receipt["rounds"]), "formal_quality_evaluation": False}), flush=True)
    return 0 if failure is None else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--prepared", type=Path)
    parser.add_argument("--image")
    parser.add_argument("--config", type=Path, help="Fresh complete runtime config; historical files stay unchanged")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if not args.execute:
        receipt = initial_receipt()
        receipt["status"] = "dry_run_no_resources_created"
        print(json.dumps(receipt, ensure_ascii=False))
        return 0
    if args.prepared is None or args.image is None or args.output is None:
        parser.error("--execute requires --prepared, --image and fresh S6 --output")
    if re.fullmatch(r"sha256:[0-9a-f]{64}", args.image) is None:
        parser.error("--image must be an immutable full sha256 image id")
    try:
        if args.config is not None:
            return execute(args.prepared, args.image, args.output, args.config)
        return execute(args.prepared, args.image, args.output)
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

