"""Immutable host registration and read-only ownership checks for supportlab.

An inspect response is an observation, not an authority to adopt a different
resource. All six containers and the network must keep the identities saved by
the operator; only the documented facts are returned to callers.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from .supportlab_control_files import ManifestStore as ManifestStore

ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")
OWNER_LABEL = "techresearch.acceptance_owner"
ROLE_LABEL = "techresearch.acceptance_role"
PROJECT_LABEL = "com.docker.compose.project"
MAX_MANIFEST_BYTES = 64 * 1024

_MESSAGES = {
    "manifest_invalid": "实验资源清单格式无效，请重新核对登记文件",
    "identity_mismatch": "实验资源身份或网络不匹配，已停止主机操作",
    "manifest_exists": "该实验实例已登记，不允许覆盖原清单",
    "manifest_missing": "未找到该实验实例的登记清单",
    "control_path_invalid": "主机控制路径无效或包含不允许的链接",
    "control_storage_error": "主机控制记录无法安全保存或读取",
    "docker_unavailable": "当前无法读取登记的Docker资源",
    "docker_timeout": "读取Docker资源超时，请重新检查实际状态",
    "docker_response_invalid": "Docker观察结果不符合主机检查契约",
    "journal_invalid": "故障操作记录损坏或不符合顺序，已停止操作",
    "control_busy": "该实验实例已有主机操作，请稍后重新检查",
    "control_lock_required": "故障记录必须在有效实例锁内访问",
    "control_request_conflict": "该请求标识已绑定另一项故障操作",
    "control_scenario_conflict": "已有故障尚未复位，请先复位原场景",
    "control_unknown": "操作结果不确定，请检查实际状态并用新请求标识复位",
    "control_state_drift": "实际状态与已记录目标不一致，请核对后复位",
    "fault_not_observed": "实际容器状态尚未满足本次操作目标",
    "control_cancelled": "主机操作已取消，已发命令结果仍需检查",
    "control_interrupted": "前次操作未完成，保留记录并重新检查",
    "control_failed": "实验主机资源检查失败",
    "delay_binding_invalid": "延迟目录绑定记录格式无效",
    "delay_binding_missing": "未找到该实例的延迟目录绑定",
    "delay_binding_exists": "该实例已有延迟目录绑定，不允许覆盖",
    "delay_binding_mismatch": "延迟目录或挂载与登记绑定不一致，已停止操作",
    "delay_configuration_unavailable": "延迟配置当前不可用，请核对后重试",
}

FullID = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
ImageID = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]


class LabControlError(ValueError):
    def __init__(self, code):
        self.code = code if type(code) is str and code in _MESSAGES else "control_failed"
        super().__init__(_MESSAGES[self.code])


class LabResource(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, hide_input_in_errors=True,
        revalidate_instances="always",
    )
    container_id: FullID
    image_id: ImageID


class LabManifest(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, hide_input_in_errors=True,
        revalidate_instances="always",
    )
    schema_version: Literal["supportlab-control-manifest-v1"]
    instance_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    project: Annotated[str, Field(pattern=r"^supportlab(?:-[a-z0-9][a-z0-9_-]*)?$", max_length=80)]
    environment_id: Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")]
    owner_id: str
    queue: Annotated[str, Field(pattern=r"^supportlab\.[a-zA-Z0-9_.-]{1,80}$")]
    worker_name: Annotated[str, Field(pattern=r"^supportlab@[a-zA-Z0-9_.-]{1,100}$")]
    daemon_id: Annotated[str, Field(min_length=1, max_length=128)]
    network_id: FullID
    created_at: AwareDatetime
    resources: dict[str, LabResource]

    @field_validator("owner_id")
    @classmethod
    def canonical_owner(cls, value):
        if str(UUID(value)) != value:
            raise ValueError("账户标识必须为规范UUID")
        return value

    @field_validator("daemon_id")
    @classmethod
    def opaque_daemon(cls, value):
        if any(not 33 <= ord(char) <= 126 for char in value):
            raise ValueError("Docker标识必须是有界单行ASCII标识")
        return value

    @field_validator("created_at")
    @classmethod
    def utc_timestamp(cls, value):
        if value.utcoffset() != timedelta(0):
            raise ValueError("登记时间必须使用UTC")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def complete_unique_resources(self):
        if set(self.resources) != set(ROLES):
            raise ValueError("清单必须包含六个固定业务角色")
        identities = [self.network_id, *(item.container_id for item in self.resources.values())]
        if len(set(identities)) != 7:
            raise ValueError("网络和六容器必须拥有独立的完整ID")
        return self


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("重复JSON键")
        value[key] = item
    return value


def _nonfinite(_value):
    raise ValueError("JSON数值无效")


def parse_manifest(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_MANIFEST_BYTES:
        raise LabControlError("manifest_invalid")
    try:
        # json.loads catches duplicate keys before Pydantic's JSON parser can
        # collapse them. Keep JSON-mode validation so ISO datetimes are allowed
        # while numeric and boolean values cannot be coerced into strings.
        json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_nonfinite)
        return LabManifest.model_validate_json(raw)
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise LabControlError("manifest_invalid") from None


def _require(condition):
    if not condition:
        raise LabControlError("identity_mismatch")


def _object(value):
    _require(type(value) is dict)
    return value


def _labels_match(value, manifest, role):
    value = _object(value)
    expected = {OWNER_LABEL: manifest.instance_id, PROJECT_LABEL: manifest.project, ROLE_LABEL: role}
    _require(all(type(value.get(key)) is str and value[key] == item for key, item in expected.items()))


def _network_fact(manifest, network):
    network = _object(network)
    _require(type(network.get("Id")) is str and network["Id"] == manifest.network_id)
    name = network.get("Name")
    _require(type(name) is str and 0 < len(name) <= 255 and all(ord(char) >= 33 for char in name))
    _labels_match(network.get("Labels"), manifest, "network")
    members = _object(network.get("Containers"))
    known = {item.container_id for item in manifest.resources.values()}
    _require(set(members) <= known and all(type(item) is dict for item in members.values()))
    return {"network_id": manifest.network_id, "name": name, "member_ids": sorted(members)}


def _container_fact(manifest, role, container, network_name):
    container = _object(container)
    identity = manifest.resources[role]
    _require(type(container.get("Id")) is str and container["Id"] == identity.container_id)
    _require(type(container.get("Image")) is str and container["Image"] == identity.image_id)
    _labels_match(_object(container.get("Config")).get("Labels"), manifest, role)

    state = _object(container.get("State"))
    _require(all(type(state.get(flag)) is bool for flag in ("Running", "Paused", "Restarting", "Dead")))
    _require(not any(state[flag] for flag in ("Paused", "Restarting", "Dead")))
    running, status = state["Running"], state.get("Status")
    _require(type(status) is str and status == ("running" if running else "exited"))

    host = _object(container.get("HostConfig"))
    restart = _object(host.get("RestartPolicy")).get("Name")
    _require(type(restart) is str and restart in {"", "no"})
    mode = host.get("NetworkMode")
    _require(type(mode) is str and mode in {manifest.network_id, network_name})
    networks = _object(_object(container.get("NetworkSettings")).get("Networks"))
    _require(len(networks) == 1)
    attached = _object(next(iter(networks.values())))
    _require(type(attached.get("NetworkID")) is str and attached["NetworkID"] == manifest.network_id)
    return {
        "container_id": identity.container_id, "image_id": identity.image_id,
        "running": running, "status": status,
    }


def capture_manifest(*, instance_id, project, environment_id, owner_id, queue, worker_name,
                     daemon_id, network, containers):
    try:
        containers = _object(containers)
        _require(set(containers) == set(ROLES))
        network = _object(network)
        resources = {
            role: {"container_id": _object(containers[role])["Id"], "image_id": containers[role]["Image"]}
            for role in ROLES
        }
        manifest = LabManifest(
            schema_version="supportlab-control-manifest-v1", instance_id=instance_id,
            project=project, environment_id=environment_id, owner_id=owner_id,
            queue=queue, worker_name=worker_name, daemon_id=daemon_id,
            network_id=network["Id"], created_at=datetime.now(UTC), resources=resources,
        )
    except LabControlError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError):
        raise LabControlError("manifest_invalid") from None
    observed = verify_manifest(manifest, daemon_id=daemon_id, network=network, containers=containers)
    _require(all(item["running"] for item in observed["resources"].values()))
    return manifest


def verify_manifest(manifest, *, daemon_id, network, containers):
    try:
        _require(isinstance(manifest, LabManifest))
        manifest = LabManifest.model_validate(manifest)
        _require(type(daemon_id) is str and daemon_id == manifest.daemon_id)
        containers = _object(containers)
        _require(set(containers) == set(ROLES))
        network_fact = _network_fact(manifest, network)
        facts = {role: _container_fact(manifest, role, containers[role], network_fact["name"]) for role in ROLES}
        running = {item["container_id"] for item in facts.values() if item["running"]}
        _require(running <= set(network_fact["member_ids"]))
    except LabControlError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        raise LabControlError("identity_mismatch") from None
    return {
        "schema_version": "supportlab-control-inspection-v1", "observed_at": datetime.now(UTC).isoformat(),
        "instance_id": manifest.instance_id, "daemon_id": manifest.daemon_id,
        "network": network_fact, "resources": facts,
    }


