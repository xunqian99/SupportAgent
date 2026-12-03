"""Static deployment contract checks used before a clean demo rehearsal."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

AGENT_SERVICES = ["postgres", "redis", "migrate", "api", "worker", "beat", "recovery", "web"]
SUPPORTLAB_SERVICES = [
    "supportlab-bootstrap",
    "supportlab-api",
    "supportlab-mcp",
    "supportlab-worker",
    "supportlab-redis",
    "supportlab-postgres",
    "supportlab-downstream",
]
REQUIRED_FILES = [
    Path("compose.yaml"),
    Path("Dockerfile"),
    Path(".env.example"),
    Path("docs/DEPLOYMENT.md"),
    Path("lab/compose.yaml"),
    Path("data/support-agent/sample-pack/manifest.json"),
]


def _require_files(root: Path) -> None:
    for relative in REQUIRED_FILES:
        if not (root / relative).is_file():
            raise ValueError(f"缺少部署文件: {relative.as_posix()}")


def _assert_no_parent_data_mounts(root: Path) -> None:
    for relative in (Path("compose.yaml"), Path("lab/compose.yaml")):
        for line in (root / relative).read_text(encoding="utf-8").splitlines():
            if "volumes:" in line and "../" in line:
                raise ValueError(f"部署文件引用上级目录卷: {relative.as_posix()}")


def _require_services(text: str, services: list[str], label: str) -> None:
    # A dependency reference must not satisfy a missing service definition.
    lines = text.splitlines()
    missing = [service for service in services if not any(
        line.startswith(f"  {service}:") for line in lines
    )]
    if missing:
        raise ValueError(f"{label}缺少服务: {', '.join(missing)}")


def _shared_support_data_mounts(text: str) -> list[str]:
    """Return backend services that share the project-local SupportAgent root."""
    mount = "./data/support-agent:/app/data/support-agent"
    current: str | None = None
    found: list[str] = []
    for line in text.splitlines():
        if line.startswith("  ") and not line.startswith("    ") and line.rstrip().endswith(":"):
            current = line.strip()[:-1]
        elif current in {"api", "worker"} and mount in line and current not in found:
            found.append(current)
    return [service for service in ("api", "worker") if service in found]


def _sample_pack(root: Path) -> dict[str, Any]:
    manifest_path = root / "data/support-agent/sample-pack/manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError("示例资料 manifest 不是合法 JSON") from exc
    if manifest.get("not_enterprise_data") is not True:
        raise ValueError("示例资料必须明确标记为非企业数据")
    items = manifest.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("示例资料包为空")
    sample_root = manifest_path.parent.resolve()
    for item in items:
        relative = item.get("path") if isinstance(item, dict) else None
        if not isinstance(relative, str) or not relative.strip():
            raise ValueError("示例资料缺少相对路径")
        target = (sample_root / relative).resolve()
        if sample_root not in target.parents or not target.is_file():
            raise ValueError("示例资料路径越界或文件不存在")
    return manifest


def _delay_mount_contract(agent_text: str, lab_text: str) -> list[str]:
    """Validate the prepared directory mount, without expanding secrets or paths."""
    target = "/app/supportlab-delay"
    try:
        agent, lab = yaml.safe_load(agent_text), yaml.safe_load(lab_text)
        owners = []
        for is_lab, document in ((False, agent), (True, lab)):
            for name, service in document["services"].items():
                selected = []
                for mount in service.get("volumes", []):
                    if isinstance(mount, dict):
                        source, destination = mount.get("source", ""), mount.get("target", "")
                    elif isinstance(mount, str):
                        parts = mount.split(":")
                        source = parts[0]
                        destination = parts[-2] if parts[-1] in {"ro", "rw"} else parts[-1]
                    else:
                        raise ValueError
                    if not isinstance(source, str) or not isinstance(destination, str):
                        raise ValueError
                    if "SUPPORTLAB_DELAY_DIRECTORY" in source or destination == target or destination.startswith(target + "/"):
                        if not is_lab or name != "supportlab-downstream" or not isinstance(mount, dict):
                            raise ValueError
                        if (mount.get("type") != "bind" or destination != target
                                or mount.get("read_only") is not True
                                or mount.get("bind", {}).get("create_host_path") is not False
                                or not source.startswith("${SUPPORTLAB_DELAY_DIRECTORY:?") or not source.endswith("}")):
                            raise ValueError
                        selected.append(mount)
                    elif is_lab and name == "supportlab-downstream" and destination and target.startswith(destination.rstrip("/") + "/"):
                        raise ValueError
                environment = service.get("environment", {})
                if is_lab and name == "supportlab-downstream":
                    if (len(selected) != 1 or not isinstance(environment, dict)
                            or environment.get("SUPPORTLAB_DELAY_DIR") != target
                            or not isinstance(environment.get("SUPPORTLAB_INSTANCE_ID"), str)
                            or not environment["SUPPORTLAB_INSTANCE_ID"].startswith("${SUPPORTLAB_INSTANCE_ID:?")):
                        raise ValueError
                    owners.append(name)
                elif isinstance(environment, dict) and "SUPPORTLAB_DELAY_DIR" in environment:
                    raise ValueError
        if owners != ["supportlab-downstream"]:
            raise ValueError
        return owners
    except (yaml.YAMLError, KeyError, AttributeError, TypeError, ValueError):
        raise ValueError("延迟目录必须预先准备且只以固定只读bind挂给下游，不能共享或自动创建") from None


def validate_clean_deployment(root: str | Path) -> dict[str, Any]:
    """Validate that a clean checkout contains only project-local demo inputs."""

    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"项目目录不存在: {root}")
    _require_files(root)
    _assert_no_parent_data_mounts(root)

    compose = (root / "compose.yaml").read_text(encoding="utf-8")
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    supportlab = (root / "lab/compose.yaml").read_text(encoding="utf-8")
    _require_services(compose, AGENT_SERVICES, "Agent Compose")
    _require_services(supportlab, SUPPORTLAB_SERVICES, "supportlab Compose")
    shared_mounts = _shared_support_data_mounts(compose)
    if shared_mounts != ["api", "worker"]:
        raise ValueError("API 与 worker 必须共同挂载 data/support-agent")
    if "supportlab-isolated" not in supportlab:
        raise ValueError("supportlab 未使用独立网络")
    delay_mounts = _delay_mount_contract(compose, supportlab)
    sample_copy = "COPY data/support-agent/sample-pack ./data/support-agent/sample-pack"
    if sample_copy not in dockerfile:
        raise ValueError("Dockerfile 未把示例资料包复制到后端镜像")

    manifest = _sample_pack(root)
    return {
        "status": "ready",
        "root": str(root),
        "agent_services": AGENT_SERVICES,
        "supportlab_services": SUPPORTLAB_SERVICES,
        "supportlab_network": "supportlab-isolated",
        "sample_pack_is_demo_data": manifest["not_enterprise_data"],
        "sample_pack_items": len(manifest["items"]),
        "backend_image_contains_sample_pack": True,
        "shared_support_data_mounts": shared_mounts,
        "supportlab_delay_directory_mount": True,
        "supportlab_delay_mount_services": delay_mounts,
    }
