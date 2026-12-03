"""Opt-in independent Lab smoke with the prepared diagnosis account.

Default dry-run imports only the standard library and creates no resources.
The actual entry point will prepare one new owned Lab, collect selected live
MCP observations and clean only its exact resources. It never calls a model.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[2]
S6 = ROOT / "artifacts/support-agent/S6"
SELECTED_TOOLS = ("get_worker_status", "get_queue_status")
ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")


class CheckFailed(ValueError):
    """A fixed local invariant code, without service or credential contents."""


def check(condition, code):
    if not condition:
        raise CheckFailed(code)


def stamp(value):
    check(type(value) is str, "observation_time_invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise CheckFailed("observation_time_invalid") from None
    check(parsed.tzinfo is not None and parsed.utcoffset() is not None, "observation_time_invalid")
    return parsed


def account(value):
    check(type(value) is str, "prepared_account_invalid")
    try:
        check(str(UUID(value)) == value, "prepared_account_invalid")
    except ValueError:
        raise CheckFailed("prepared_account_invalid") from None
    return value


def timestamp():
    return datetime.now(UTC).isoformat()


def link_like(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def failure_at(stage, exc):
    value = {"step": stage, "error_type": type(exc).__name__}
    if isinstance(exc, CheckFailed):
        value["reason"] = str(exc)
    return value


def write_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def check_prepared_scope(value):
    """Validate a declaration; execution separately checks files and completion."""
    check(type(value) is dict and value.get("schema_version") == "support-diagnosis-scope-ownership-v1",
          "prepared_ownership_schema")
    check(value.get("database") == "research_test" and type(value.get("port")) is int
          and value["port"] == 15434, "prepared_database_scope")
    schema = value.get("schema")
    check(type(schema) is str and re.fullmatch(r"b07l6a_[0-9a-f]{32}", schema) is not None
          and value.get("checkpoint_schema") == schema, "prepared_schema_scope")
    account(value.get("owner_id"))
    check(value.get("scope_kind") == "postgresql_schema" and value.get("lab_instance_id") is None
          and value.get("physical_instance_id") == "pg-instance-" + schema, "prepared_physical_scope")
    check(type(value.get("username")) is str and value["username"].strip() == value["username"]
          and bool(value["username"]), "prepared_username_invalid")
    check(type(value.get("data_root")) is str and bool(value["data_root"].strip()), "prepared_data_root_missing")
    for name in ("corpus_snapshot_fingerprint", "index_snapshot_fingerprint"):
        check(type(value.get(name)) is str and re.fullmatch(r"[0-9a-f]{64}", value[name]) is not None,
              "prepared_fingerprint_invalid")
    versions = value.get("version_ids")
    check(type(versions) is list and len(versions) == 21
          and all(type(item) is str and bool(item.strip()) for item in versions)
          and len(set(versions)) == 21, "prepared_version_scope")
    check(value.get("acceptance_file") == "acceptance.json", "prepared_acceptance_file")
    return None


def check_mcp_scope(packet):
    """Bind real runtime-account evidence to selected dynamic tool observations."""
    check(type(packet) is dict and packet.get("schema_version") == "support-diagnosis-lab-smoke-v1",
          "lab_packet_schema")
    owner_id = account(packet.get("owner_id"))
    check(packet.get("prepared_owner_id") == owner_id, "prepared_account_mismatch")
    instance, environment = packet.get("instance_id"), packet.get("environment_id")
    check(type(instance) is str and re.fullmatch(r"[0-9a-f]{32}", instance) is not None,
          "lab_instance_invalid")
    check(type(environment) is str and environment == "supportlab-l2-" + instance, "lab_environment_invalid")
    check(packet.get("no_models") is True and packet.get("actual_model_calls") is False
          and packet.get("human_review_performed") is False and packet.get("formal_quality_evaluation") is False
          and packet.get("gold_selected") is False, "lab_smoke_scope_claim_invalid")
    runtime, manifest = packet.get("runtime_configuration"), packet.get("manifest")
    check(type(runtime) is dict and type(manifest) is dict, "lab_account_evidence_missing")
    check(runtime.get("owner_id") == manifest.get("owner_id") == owner_id
          and runtime.get("environment_id") == manifest.get("environment_id") == environment
          and manifest.get("instance_id") == instance, "lab_account_or_scope_mismatch")
    queue, worker_name = packet.get("queue"), packet.get("worker_name")
    check(type(queue) is str and re.fullmatch(r"supportlab\.[a-zA-Z0-9_.-]{1,80}", queue) is not None
          and type(worker_name) is str and re.fullmatch(r"supportlab@[a-zA-Z0-9_.-]{1,100}", worker_name) is not None
          and runtime.get("queue") == queue and runtime.get("worker_name") == worker_name,
          "lab_runtime_targets_mismatch")
    before, after = packet.get("resource_ids_before"), packet.get("resource_ids_after")
    check(type(before) is dict and set(before) == {"network", *ROLES}
          and all(type(item) is str and re.fullmatch(r"[0-9a-f]{64}", item) is not None for item in before.values())
          and len(set(before.values())) == 7 and before == after, "lab_physical_resources_changed")
    task = packet.get("actual_task")
    check(type(task) is dict and type(task.get("pg_row")) is dict
          and task["pg_row"].get("status") == "completed"
          and task["pg_row"].get("worker_id") == worker_name
          and task.get("worker_name") == worker_name, "healthy_actual_task_not_completed")
    calls = packet.get("calls")
    check(type(calls) is list and len(calls) == 2 and all(type(call) is dict for call in calls),
          "selected_mcp_calls_missing")
    check(sorted(call.get("tool", "") for call in calls) == sorted(SELECTED_TOOLS), "selected_mcp_calls_missing")
    for call in calls:
        arguments, result = call.get("arguments"), call.get("result")
        check(type(arguments) is dict and arguments.get("environment_id") == environment
              and type(result) is dict and result.get("status") == "ok"
              and result.get("environment_id", environment) == environment,
              "mcp_observation_scope_or_status")
        check(call.get("mcp_container_id") == before["mcp"], "mcp_container_identity_mismatch")
        started, finished, observed = stamp(call.get("started_at")), stamp(call.get("finished_at")), stamp(result.get("observed_at"))
        check(started <= finished and started - timedelta(seconds=2) <= observed <= finished + timedelta(seconds=2),
              "mcp_observation_time_mismatch")
        if call["tool"] == "get_worker_status":
            check(result.get("reachable") is True and result.get("ping_responded") is True
                  and result.get("queues_responded") is True and result.get("queue_subscribed") is True
                  and result.get("response_state") == "responding"
                  and result.get("unregistered_queue_count") == 0, "mcp_worker_not_healthy")
        else:
            check(arguments.get("queue_name") == queue and result.get("queue") == queue
                  and result.get("reachable") is True and type(result.get("depth")) is int
                  and result["depth"] >= 0, "mcp_queue_not_healthy")
    return None


def guard_output_directory(requested):
    """Create exactly one fresh direct child of S6; never use old packages."""
    requested = Path(requested)
    if requested.exists() or link_like(requested):
        raise FileExistsError("fresh_output_required")
    root = S6.resolve(strict=True)
    destination = requested.resolve(strict=False)
    check(destination.parent == root and destination != root, "output_must_be_direct_s6_child")
    for path in (requested.parent.absolute(), *requested.parent.absolute().parents):
        check(not link_like(path), "output_ancestor_link")
    destination.mkdir(exist_ok=False)
    return destination


async def collect_selected_observations(lab, bound, task, runtime_configuration, resource_ids):
    """Open, use and close the SDK stack within the same asyncio task."""
    result, failure, close_failure = None, None, None
    try:
        client = await lab.connect_mcp()
        check(client.session is not None, "mcp_sdk_session_missing")
        listed = await client.session.list_tools()
        catalog = [{"name": tool.name, "inputSchema": tool.inputSchema} for tool in listed.tools]
        bound.faults.l3a.l2.assert_mcp_catalog(catalog)
        lab.save("selected-mcp-catalog.json", catalog)
        plans = [
            ("get_worker_status", {"environment_id": lab.environment_id}),
            ("get_queue_status", {"environment_id": lab.environment_id, "queue_name": lab.queue}),
        ]
        calls = [await lab.observation(client, name, arguments) for name, arguments in plans]
        result = {
            "schema_version": "support-diagnosis-lab-smoke-v1",
            "owner_id": lab.agent_owner_id, "prepared_owner_id": lab.agent_owner_id,
            "instance_id": lab.owner, "environment_id": lab.environment_id,
            "queue": lab.queue, "worker_name": lab.worker_name,
            "no_models": True, "actual_model_calls": False, "human_review_performed": False,
            "formal_quality_evaluation": False, "gold_selected": False,
            "runtime_configuration": runtime_configuration, "manifest": lab.manifest,
            "resource_ids_before": dict(resource_ids), "resource_ids_after": dict(lab.resources),
            "actual_task": {**task, "worker_name": lab.worker_name}, "calls": calls,
        }
        check_mcp_scope(result)
    except BaseException as exc:
        failure = exc
    finally:
        for client, http_client in reversed(lab.retained_clients):
            try:
                await client.aclose()
            except BaseException as exc:
                close_failure = close_failure or exc
                lab.record.setdefault("mcp_close_errors", []).append({"error_type": type(exc).__name__})
            finally:
                try:
                    await http_client.aclose()
                except BaseException as exc:
                    close_failure = close_failure or exc
                    lab.record.setdefault("mcp_close_errors", []).append({"error_type": type(exc).__name__})
        lab.retained_clients.clear()
    if failure is not None:
        raise failure
    if close_failure is not None:
        raise close_failure
    return result


def execute(prepared, image_id, requested):
    """Prepare one new independent Lab and sample only two live MCP tools."""
    output = guard_output_directory(requested)
    receipt = {
        "schema_version": "support-diagnosis-lab-live-acceptance-v1", "status": "running",
        "started_at": timestamp(), "no_models": True, "actual_model_calls": False,
        "human_review_performed": False, "formal_quality_evaluation": False, "gold_selected": False,
        "resources_creation_attempted": False, "resources_created": False,
        "agent_database_access": False, "scope": "Actual independent Lab and selected MCP scope smoke; no Agent diagnosis or quality claim.",
    }
    facts = lab = None
    tracked, files_before, source_before, retained_before = {}, None, None, None
    data_root = retained_root = None
    prepared_before = None
    failure, stage = None, "preflight"
    try:
        import support_diagnosis_lab as lab_helper
        import support_diagnosis_prepare_check as preparation
        import support_runtime_config_v2_check as facts
        import supportlab_fault_delay_check as bound

        check(type(image_id) is str and re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) is not None,
              "explicit_immutable_image_required")
        prepared_path = Path(prepared)
        check(prepared_path.name == "ownership.json" and not link_like(prepared_path), "prepared_ownership_file_invalid")
        prepared_path = prepared_path.resolve(strict=True)
        check(prepared_path.parent.parent == S6.resolve(strict=True), "prepared_directory_outside_s6")
        for path in (prepared_path.parent, *prepared_path.parent.parents):
            check(not link_like(path), "prepared_ancestor_link")
        ownership_identity = facts.file_identity(prepared_path)
        owned = facts.read_json(prepared_path)
        check_prepared_scope(owned)
        acceptance_path = prepared_path.parent / owned["acceptance_file"]
        acceptance_identity = facts.file_identity(acceptance_path)
        acceptance = facts.read_json(acceptance_path)
        preparation.check_prepared(acceptance)
        check(acceptance.get("actual_model_calls") is False
              and acceptance.get("owner_id") == owned["owner_id"]
              and acceptance.get("target_schema") == owned["schema"]
              and acceptance.get("target", {}).get("schema") == owned["schema"]
              and acceptance.get("physical_instance_id") == owned["physical_instance_id"]
              and acceptance.get("target", {}).get("corpus_snapshot_fingerprint") == owned["corpus_snapshot_fingerprint"]
              and acceptance.get("target", {}).get("index_snapshot_fingerprint") == owned["index_snapshot_fingerprint"],
              "prepared_acceptance_scope_mismatch")
        data_root = Path(owned["data_root"])
        check(data_root.is_absolute() and not link_like(data_root), "prepared_corpus_path_invalid")
        data_root = data_root.resolve(strict=True)
        check(data_root == prepared_path.parent / "sources", "prepared_corpus_path_scope")
        check(acceptance.get("target_data_root") == str(data_root), "prepared_corpus_acceptance_mismatch")
        retained = facts.read_json(facts.OWNERSHIP)
        retained_root = Path(retained["data_root"]).resolve(strict=True)
        check(retained_root.is_relative_to(ROOT) and not link_like(Path(retained["data_root"])),
              "retained_corpus_path_invalid")
        tracked = {"prepared_ownership": prepared_path, "prepared_acceptance": acceptance_path,
                   "driver": Path(__file__).resolve(), "lab_helper": Path(lab_helper.__file__).resolve(),
                   "retained_ownership": facts.OWNERSHIP}
        prepared_before = {name: facts.file_identity(path) for name, path in tracked.items()}
        check(prepared_before["prepared_ownership"] == ownership_identity
              and prepared_before["prepared_acceptance"] == acceptance_identity,
              "prepared_files_changed_during_preflight")
        source_before = facts.source_hashes()
        files_before, retained_before = facts.tree_inventory(data_root), facts.tree_inventory(retained_root)
        check(len(files_before) == len(retained_before) == 42, "prepared_corpus_file_count")
        check({name: item["sha256"] for name, item in files_before.items()}
              == {name: item["sha256"] for name, item in retained_before.items()}, "prepared_corpus_file_binding")
        receipt.update(owner_id=owned["owner_id"], prepared_schema=owned["schema"],
                       prepared_file_identity=prepared_before["prepared_ownership"], image_id=image_id)
        stage = "lab_driver_construction"
        lab = lab_helper.make_diagnosis_lab(output, image_id=image_id, agent_owner_id=owned["owner_id"])
        lab.record.update(stage_scope="B07-L6a_independent_account_lab_smoke", agent_owner_id=owned["owner_id"],
                          physical_instance_id=lab.owner, owner_field_semantics="physical_instance_tag",
                          quality_scope="Selected actual MCP scope observations; no model diagnosis or human review")
        receipt["instance_id"] = lab.owner
        lab.snapshot_sources()
        lab.source_proof("initial")
        stage = "prepare_delay"
        ready = lab.host_cli("prepare-delay", extra=("--delay-directory", str(lab.runtime_directory)))
        check(ready["stdout_json"] == {"schema_version": "supportlab-delay-preparation-v1",
                                       "instance_id": lab.owner, "delay_ms": 0, "created": True}
              and lab.actual_delay_ms() == 0 and not lab.resources and not lab.control_root.exists(),
              "delay_preparation_before_resources_failed")
        stage = "image_lock_and_new_lab_resources"
        receipt["resources_creation_attempted"] = True
        lab.image_lock_proof()
        lab.prepare_services()
        receipt["resources_created"] = True
        stage = "register_and_bind_independent_account"
        lab.register_and_bind()
        check(lab.manifest["owner_id"] == owned["owner_id"] and lab.manifest["instance_id"] == lab.owner,
              "actual_manifest_account_mismatch")
        resources_before = dict(lab.resources)
        stage = "healthy_actual_task"
        task = lab.new_completed_task("L6a-independent-account-lab-smoke")
        stage = "actual_runtime_account_configuration"
        l2 = bound.faults.l3a.l2
        runtime_output = lab.docker("container", "exec", lab.resources["mcp"], "python", "-c",
                                   l2.MCP_RUNTIME_PROGRAM, json.dumps(sorted(l2.L2_MODULE_PATHS)))
        runtime_configuration = json.loads(runtime_output.stdout)["config"]
        lab_helper.assert_diagnosis_probe_configuration(lab, runtime_configuration)
        stage = "selected_actual_mcp_sdk_calls"
        packet = asyncio.run(collect_selected_observations(lab, bound, task, runtime_configuration, resources_before))
        write_json(output / "mcp-scope.json", packet)
        receipt["mcp_scope"] = {"file": "mcp-scope.json", "tools": list(SELECTED_TOOLS),
                                "account_binding": "prepared user, actual MCP runtime configuration and host manifest",
                                "same_physical_resources": packet["resource_ids_before"] == packet["resource_ids_after"]}
        stage = "final_runtime_and_source_proofs"
        lab.mcp_runtime_proof("final")
        lab.source_proof("final")
        check(lab.manifest_path.read_bytes() == lab.manifest_bytes
              and lab.binding_path.read_bytes() == lab.binding_bytes and lab.actual_delay_ms() == 0,
              "lab_control_files_modified")
    except BaseException as exc:
        failure = failure_at(stage, exc)
    finally:
        if lab is not None:
            try:
                lab.collect_diagnostics()
            except BaseException as exc:
                receipt["diagnostic_failure"] = failure_at("lab_diagnostics", exc)
                failure = failure or receipt["diagnostic_failure"]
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
                    check(lab.absent("volume", lab.volumes["postgres"][0]), "owned_postgres_volume_still_present")
                    receipt["all_seven_resources_and_postgres_volume_absent"] = True
            except BaseException as exc:
                receipt["cleanup_failure"] = failure_at("lab_cleanup", exc)
                failure = failure or receipt["cleanup_failure"]
        preservation, errors = {}, []
        if prepared_before is not None:
            try:
                after = {name: facts.file_identity(path) for name, path in tracked.items()}
                preservation.update(inputs_before=prepared_before, inputs_after=after, inputs_unchanged=after == prepared_before)
                check(after == prepared_before, "prepared_or_driver_files_changed")
            except Exception as exc:
                errors.append(failure_at("prepared_files_after", exc))
        for label, root, before in (("prepared_corpus", data_root, files_before),
                                    ("retained_corpus", retained_root, retained_before)):
            if before is None:
                continue
            try:
                after = facts.tree_inventory(root)
                preservation[label] = {"before": before, "after": after, "unchanged": before == after}
                check(before == after, "input_corpus_files_changed")
            except Exception as exc:
                errors.append(failure_at(label + "_after", exc))
        if source_before is not None:
            try:
                after = facts.source_hashes()
                preservation.update(source_hashes_before=source_before, source_hashes_after=after,
                                    source_files_unchanged=source_before == after)
                check(source_before == after, "implementation_sources_changed")
            except Exception as exc:
                errors.append(failure_at("source_hashes_after", exc))
        receipt["preservation"] = preservation
        if errors:
            receipt["preservation_errors"] = errors
            failure = failure or errors[0]
        receipt["finished_at"] = timestamp()
        receipt["status"] = "passed_actual_independent_account_lab_mcp_smoke" if failure is None else "failed_actual_lab_mcp_smoke"
        if failure is not None:
            receipt["failure"] = failure
        write_json(output / "acceptance.json", receipt)
        write_json(output / "checksums.json", {
            path.relative_to(output).as_posix(): sha256(path.read_bytes()).hexdigest()
            for path in sorted(output.rglob("*")) if path.is_file() and path.name != "checksums.json"
        })
    print(json.dumps({"status": receipt["status"], "actual_model_calls": False,
                      "cleanup_verified": receipt.get("all_seven_resources_and_postgres_volume_absent", False)}))
    return 0 if failure is None else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--prepared", type=Path)
    parser.add_argument("--image")
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args(argv)
    if arguments.image is not None and re.fullmatch(r"sha256:[0-9a-f]{64}", arguments.image) is None:
        parser.error("--image must be a complete immutable sha256 identity")
    if not arguments.execute:
        print(json.dumps({
            "status": "dry_run_no_resources_created", "resources_created": False,
            "actual_model_calls": False, "no_models": True,
            "human_review_performed": False, "formal_quality_evaluation": False,
            "gold_selected": False, "planned_tools": list(SELECTED_TOOLS),
        }))
        return 0
    if arguments.prepared is None or arguments.image is None or arguments.output is None:
        parser.error("--execute requires --prepared ownership.json, explicit --image and fresh S6 --output")
    return execute(arguments.prepared, arguments.image, arguments.output)


if __name__ == "__main__":
    raise SystemExit(main())
