"""Observe public coverage declarations from the actual registered MCP probes.

This new helper leaves the old frozen L1/L2 drivers and assertions unchanged.
Importing it creates no resources and calls no probe, model or database.
"""

import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

from techresearch.support.context import RegisteredEnvironment
from techresearch.support.diagnostic_metadata import CoverageMetadata
from techresearch.supportlab_probes import SupportLabProbes

ROOT = Path(__file__).resolve().parents[2]
MODULE_PATHS = {
    "techresearch.support.diagnostic_metadata": "/app/src/techresearch/support/diagnostic_metadata.py",
    "techresearch.support.context": "/app/src/techresearch/support/context.py",
    "techresearch.support.diagnostic_contracts": "/app/src/techresearch/support/diagnostic_contracts.py",
    "techresearch.support.diagnostic_mcp": "/app/src/techresearch/support/diagnostic_mcp.py",
    "techresearch.supportlab_probes": "/app/src/techresearch/supportlab_probes.py",
    "techresearch.supportlab_config": "/app/src/techresearch/supportlab_config.py",
}
RUNTIME_PROGRAM = r'''
import hashlib, importlib, json, sys
from pathlib import Path
from techresearch.supportlab_config import SupportLabProbeSettings
from techresearch.supportlab_probes import SupportLabProbes
modules = {name: importlib.import_module(name) for name in json.loads(sys.argv[1])}
config = SupportLabProbeSettings(_env_file=None)
probes = SupportLabProbes(config)
registered = probes.registry().environments[config.environment_id]
targets = {key: sorted(registered[key]) for key in ("services", "queues", "logs", "dependencies")}
targets.update(worker=registered.get("worker") is not None, database=registered.get("database") is not None)
metadata = probes.coverage_metadata()
canonical = json.dumps(metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
print(json.dumps({
    "schema_version": "supportlab-coverage-runtime-v1", "environment_id": config.environment_id,
    "owner_id": config.owner_id, "coverage_metadata": metadata,
    "metadata_sha256": hashlib.sha256(canonical.encode()).hexdigest(), "registered_targets": targets,
    "module_paths": {name: module.__file__ for name, module in modules.items()},
    "module_hashes": {name: hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest() for name, module in modules.items()},
}, ensure_ascii=False))
'''


def _require(condition):
    if not condition:
        raise ValueError("coverage_runtime_binding_invalid")


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def expected_module_hashes():
    return {name: hashlib.sha256((ROOT / path.removeprefix("/app/")).read_bytes()).hexdigest()
            for name, path in MODULE_PATHS.items()}


def validate_runtime_metadata(lab, packet, *, module_hashes):
    """Validate an actual container observation; never supply one in its place."""
    _require(type(packet) is dict and set(packet) == {
        "schema_version", "environment_id", "owner_id", "coverage_metadata", "metadata_sha256",
        "registered_targets", "module_paths", "module_hashes",
    })
    _require(packet["schema_version"] == "supportlab-coverage-runtime-v1"
             and packet["environment_id"] == lab.environment_id and packet["owner_id"] == lab.agent_owner_id)
    _require(packet["module_paths"] == MODULE_PATHS and packet["module_hashes"] == module_hashes
             and set(module_hashes) == set(MODULE_PATHS))
    metadata = CoverageMetadata.model_validate(packet["coverage_metadata"]).model_dump(mode="json")
    # The producer is actual imported probe code whose bytes are separately
    # checked above, with the real queue identity bound to this owned Lab.
    expected = SupportLabProbes(SimpleNamespace(queue=lab.queue)).coverage_metadata()
    _require(_canonical(metadata) == _canonical(expected))
    _require(packet["metadata_sha256"] == hashlib.sha256(_canonical(metadata).encode()).hexdigest())
    registered = packet["registered_targets"]
    _require(type(registered) is dict and set(registered) == {"services", "queues", "logs", "dependencies", "worker", "database"})
    _require(registered == {"services": ["api", "redis", "worker"], "queues": [lab.queue],
                            "logs": ["api", "downstream", "worker"], "dependencies": ["downstream"],
                            "worker": True, "database": True})
    _require(type(registered["worker"]) is bool and type(registered["database"]) is bool)
    return metadata


def observe_coverage_metadata(lab, *, label="initial"):
    """Operator-only observation, called explicitly after Lab preparation."""
    _require(type(label) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", label) is not None)
    hashes = expected_module_hashes()
    result = lab.docker("container", "exec", lab.resources["mcp"], "python", "-c",
                        RUNTIME_PROGRAM, json.dumps(sorted(MODULE_PATHS)))
    packet = json.loads(result.stdout)
    validate_runtime_metadata(lab, packet, module_hashes=hashes)
    destination = lab.output / "source/coverage" / label
    destination.mkdir(parents=True, exist_ok=False)
    for name, path in MODULE_PATHS.items():
        source = ROOT / path.removeprefix("/app/")
        target = destination / (name.replace(".", "/") + ".py")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(source.read_bytes())
    lab.save("runtime/coverage-" + label + ".json", packet)
    return packet


def coverage_registration(lab, packet, *, title="任务只读诊断演示环境"):
    """Carry only independently checked public metadata into Agent settings."""
    metadata = validate_runtime_metadata(lab, packet, module_hashes=expected_module_hashes())
    services = sorted(set(packet["registered_targets"]["services"]) | set(packet["registered_targets"]["logs"]))
    registration = RegisteredEnvironment.model_validate({
        "id": lab.environment_id, "title": title, "owner_ids": [lab.agent_owner_id],
        "service_ids": services, "coverage_metadata": metadata,
    })
    value = registration.model_dump(mode="json")
    value["owner_ids"] = sorted(registration.owner_ids)
    value["service_ids"] = sorted(registration.service_ids)
    return value
