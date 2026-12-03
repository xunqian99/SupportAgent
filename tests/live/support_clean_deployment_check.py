"""Opt-in clean source copy, new Compose project, empty volumes and real answer.

Never reads deployment .env into the copy or touches the existing Compose
project. Secrets reach child processes only through their environment. Cleanup
requires the fresh project's owner labels on every resource it will remove.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
LABEL = "techresearch.acceptance_owner"


def copy_source(destination):
    destination.mkdir(exist_ok=False)
    files = ["Dockerfile", ".dockerignore", "pyproject.toml", "uv.lock", "alembic.ini", ".env.example"]
    folders = ["src", "migrations", "docs", "data/support-agent/sample-pack", "web"]
    for name in files:
        shutil.copyfile(ROOT / name, destination / name)
    for name in folders:
        start = ROOT / name
        for directory, children, names in os.walk(start, followlinks=False):
            children[:] = [d for d in children if d not in {"node_modules", "dist", "__pycache__", ".git"}]
            current = Path(directory)
            if current.is_symlink() or not current.resolve().is_relative_to(ROOT):
                raise ValueError("clean_source_link")
            for filename in names:
                source = current / filename
                if source.is_symlink() or not source.resolve().is_relative_to(ROOT):
                    raise ValueError("clean_source_link")
                if source.suffix == ".pyc" or filename == "tsconfig.tsbuildinfo":
                    continue
                target = destination / source.relative_to(ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
    shutil.copyfile(ROOT / ".env.example", destination / ".env")
    if (destination / "data/support-agent/models").exists() or (destination / "web/node_modules").exists():
        raise ValueError("clean_copy_inherited_runtime_cache")


def execute(requested, *, prepare_on_host=False):
    import httpx
    import yaml

    from techresearch.config import settings

    current = settings()
    if not current.dashscope_api_key:
        print(json.dumps({"status": "blocked_configuration", "model_calls": False}))
        return 2
    output = Path(requested).resolve()
    allowed = ROOT / "artifacts/support-agent/S6"
    if output.parent != allowed.resolve() or output.exists():
        raise ValueError("fresh_direct_s6_output_required")
    output.mkdir(exist_ok=False)
    owner, project = uuid4().hex, "support-clean-" + uuid4().hex[:12]
    source = output / "source"
    copy_source(source)
    data = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    data["name"] = project
    for name, service in data["services"].items():
        service["labels"] = {LABEL: owner}
        if name in {"migrate", "api", "worker", "beat", "recovery"}:
            service["image"] = project + "-backend:local"
            service["environment"] = dict(service["environment"])
            service["environment"].update({
                "DASHSCOPE_API_KEY": "${DASHSCOPE_API_KEY}", "MODEL_BASE_URL": current.model_base_url,
                "CHAT_MODEL": current.chat_model, "EMBEDDING_MODEL": current.embedding_model,
                "EMBEDDING_DIMENSIONS": str(current.embedding_dimensions), "RERANK_MODEL": current.rerank_model,
                "RERANK_URL": current.rerank_url, "SUPPORT_ENVIRONMENTS": "[]", "SUPPORT_MCP_CONNECTIONS": "[]",
            })
        if name == "web":
            service["image"] = project + "-web:local"
        if "ports" in service:
            port = {"postgres": 5432, "redis": 6379, "api": 8000, "web": 80}[name]
            service["ports"] = [{"host_ip": "127.0.0.1", "published": "0", "target": port}]
    data["volumes"] = {name: {"labels": {LABEL: owner}} for name in data["volumes"]}
    data["networks"] = {"default": {"labels": {LABEL: owner}}}
    compose_file = source / "compose.yaml"
    compose_file.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    child_env = {**os.environ, "DASHSCOPE_API_KEY": current.dashscope_api_key}
    receipt = {"schema_version": "support-clean-deployment-live-v1", "project": project, "owner": owner,
               "status": "running", "stages": [], "formal_quality_evaluation": False,
               "human_review_performed": False, "empty_volumes": True, "copied_user_env": False,
               "tokenizer_downloaded_in_new_container": False, "existing_project_modified": False}
    secret_values = [current.dashscope_api_key]

    def safe_write(path, text):
        for value in secret_values:
            text = text.replace(value, "<redacted>") if value else text
        with path.open("x", encoding="utf-8") as stream:
            stream.write(text)

    def command(args, *, timeout=300, log=None, check=True):
        result = subprocess.run(args, cwd=source, env=child_env, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
        if log:
            safe_write(output / log, result.stdout + "\n" + result.stderr)
        if check and result.returncode:
            raise RuntimeError("clean_command_failed_" + str(result.returncode))
        return result

    prefix = ["docker", "compose", "-p", project, "-f", str(compose_file)]

    def stage(name):
        receipt["stages"].append(name)
        print(json.dumps({"stage": name}), flush=True)

    def wait_http(client, path, *, timeout=180):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                response = client.get(path)
                if response.status_code == 200:
                    return response
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        raise RuntimeError("clean_http_readiness_timeout")

    def require(response, statuses=(200,)):
        if response.status_code not in statuses:
            receipt.setdefault("http_failures", []).append({"path": response.request.url.path,
                "status": response.status_code, "body_sha256": hashlib.sha256(response.content).hexdigest()})
            raise RuntimeError("clean_http_unexpected_" + str(response.status_code))
        return response.json()

    failure = None
    try:
        stage("build_from_clean_source_and_lockfiles")
        command([*prefix, "config", "--quiet"])
        command([*prefix, "build"], timeout=1800, log="build.txt")
        stage("empty_postgres_and_redis")
        command([*prefix, "up", "-d", "postgres", "redis"], log="dependencies.txt")
        support_data = source / "data/support-agent"
        if prepare_on_host:
            stage("fresh_host_resource_download_for_container_mount")
            from techresearch.support.tokenization import prepare_tokenizer

            destination = support_data / "models/qwen3-sizing"
            if destination.exists():
                raise ValueError("clean_resource_destination_not_empty")
            metadata = prepare_tokenizer(destination)
            receipt["tokenizer_preparation"] = {"location": "fresh_host_download_then_bind_mount",
                                               "sha256": metadata["sha256"], "revision": metadata["revision"]}
        else:
            stage("prepare_verified_tokenizer_in_fresh_container")
            command([*prefix, "run", "--rm", "--no-deps", "-v", str(support_data) + ":/app/data/support-agent",
                     "migrate", "python", "-m", "techresearch.cli", "support-prepare-resources", "--kind", "tokenizer"],
                    timeout=300, log="resource-preparation.txt")
            receipt["tokenizer_downloaded_in_new_container"] = True
        stage("migrate_and_start_all_product_services")
        command([*prefix, "up", "-d"], timeout=300, log="startup.txt")
        port = command([*prefix, "port", "web", "80"]).stdout.strip()
        if not port.startswith("127.0.0.1:"):
            raise ValueError("clean_web_not_loopback")
        receipt["web_url"] = "http://" + port
        with httpx.Client(base_url=receipt["web_url"], timeout=15, trust_env=False) as client:
            wait_http(client, "/")
            wait_http(client, "/api/v1/health")
            stage("register_and_import_four_sample_sources_via_product_api")
            username, password = "clean-" + uuid4().hex, uuid4().hex + "-test-only"
            secret_values.append(password)
            token = require(client.post("/api/v1/auth/register", json={"username": username, "password": password}), (200, 201))["token"]
            secret_values.append(token)
            client.headers["Authorization"] = "Bearer " + token
            imported = require(client.post("/api/v2/sample-pack/import"), (202,))
            receipt["imported"] = imported
            jobs = imported["jobs"]
            deadline = time.monotonic() + 300
            while True:
                states = [require(client.get("/api/v2/ingestions/" + j["job_id"])) for j in jobs]
                if all(s["status"] == "ready" for s in states):
                    break
                if any(s["status"] in {"failed", "cancelled"} for s in states) or time.monotonic() >= deadline:
                    receipt["ingestion_states"] = states
                    raise RuntimeError("clean_import_did_not_reach_ready")
                time.sleep(0.5)
            receipt["ingestion_states"] = states
            stage("explicit_vector_indexing_of_all_four_imported_sources")
            receipt["indexing"] = [require(client.post("/api/v2/sources/" + j["source_id"] + "/index", timeout=180))
                                    for j in jobs]
            stage("real_model_answer_dispatched_through_new_broker_and_worker")
            conversation = require(client.post("/api/v2/conversations", json={"title": "干净部署真实问答"}), (200, 201))
            accepted = require(client.post("/api/v2/conversations/" + conversation["id"] + "/messages", json={
                "content": "请检索本知识库的演示手册，解释Celery worker消费队列如何与生产者路由对应，给出引用并说明证据边界。只回答文档问题。",
                "client_message_id": str(uuid4()),
            }), (202,))
            deadline = time.monotonic() + 320
            while True:
                snapshot = require(client.get("/api/v2/conversations/" + conversation["id"] + "/snapshot"))
                run = next(r for r in snapshot["runs"] if r["id"] == accepted["run_id"])
                if run["status"] not in {"queued", "running"}:
                    break
                if time.monotonic() > deadline:
                    raise RuntimeError("clean_run_timeout")
                time.sleep(0.5)
            receipt["snapshot"] = snapshot
            safe_write(output / "snapshot.json", json.dumps(snapshot, ensure_ascii=False, indent=2))
            if run["status"] != "completed":
                raise RuntimeError("clean_real_answer_not_completed")
            answers = [m for m in snapshot["messages"] if m["role"] == "assistant"]
            if not answers or not answers[-1].get("citations"):
                raise RuntimeError("clean_answer_missing_citations")
            report = require(client.post("/api/v2/runs/" + run["id"] + "/reports", json={"operation_key": "clean-deployment-report"}), (200, 201))
            for fmt in ("md", "html"):
                response = client.get(f"/api/v2/runs/{run['id']}/reports/{report['version']}/download?format={fmt}")
                if response.status_code != 200:
                    raise RuntimeError("clean_report_download_failed")
                safe_write(output / ("report." + fmt), response.text)
            receipt.update(actual_model_answer=True, actual_broker_dispatch=True, report_exported=True)
        stage("capture_owned_resource_identities")
    except BaseException as exc:
        failure = {"type": type(exc).__name__, "stage": receipt["stages"][-1] if receipt["stages"] else "prepare"}
        if type(exc) in {RuntimeError, ValueError} and str(exc).startswith("clean_"):
            failure["code"] = str(exc)
    finally:
        # Inspect only this unique project's containers, volumes and network.
        resources = []
        ownership_ok = True
        for kind in ("container", "volume", "network"):
            flag = "-aq" if kind == "container" else "-q"
            listed = command(["docker", kind, "ls", flag, "--filter", "label=com.docker.compose.project=" + project], check=False)
            if listed.returncode:
                ownership_ok = False
            for identity in listed.stdout.split():
                result = command(["docker", kind, "inspect", identity], check=False)
                if result.returncode:
                    ownership_ok = False
                    continue
                value = json.loads(result.stdout)[0]
                labels = value.get("Config", {}).get("Labels", {}) if kind == "container" else value.get("Labels", {})
                if labels.get(LABEL) != owner:
                    ownership_ok = False
                    failure = failure or {"type": "ResourceOwnershipMismatch", "stage": "cleanup"}
                    continue
                resources.append({"kind": kind, "id": identity, "owner": labels[LABEL]})
        receipt["resources"] = resources
        if ownership_ok:
            command([*prefix, "logs", "--no-color", "--tail", "100", "api", "worker", "recovery"],
                    log="service-diagnostics.txt", check=False)
            result = command([*prefix, "down", "--volumes"], timeout=180, log="cleanup.txt", check=False)
            receipt["cleanup_exit_code"] = result.returncode
            receipt["owned_resources_absent"] = all(command(["docker", r["kind"], "inspect", r["id"]], check=False).returncode != 0 for r in resources)
            if result.returncode or not receipt["owned_resources_absent"]:
                failure = failure or {"type": "CleanupFailed", "stage": "cleanup"}
        else:
            failure = failure or {"type": "CleanupOwnershipUnknown", "stage": "cleanup"}
        receipt["status"] = "passed_clean_deployment_and_real_answer" if failure is None else "failed_clean_deployment"
        receipt["failure"] = failure
        safe_write(output / "acceptance.json", json.dumps(receipt, ensure_ascii=False, indent=2))
        safe_write(output / "checksums.json", json.dumps({p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in output.iterdir() if p.is_file()}, indent=2))
    print(json.dumps({"status": receipt["status"], "failure": failure}), flush=True)
    return int(failure is not None)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--prepare-on-host", action="store_true",
                        help="Fresh fixed-version download on host before mounting it; does not reuse model cache")
    args = parser.parse_args(argv)
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_resources_created", "actual_model_calls": False}))
        return 0
    if args.output is None:
        parser.error("--execute requires fresh --output")
    return execute(args.output, prepare_on_host=args.prepare_on_host)


if __name__ == "__main__":
    raise SystemExit(main())
