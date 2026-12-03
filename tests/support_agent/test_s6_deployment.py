import shutil
from pathlib import Path

import pytest

from techresearch.support.deployment import validate_clean_deployment

PROJECT_ROOT = Path(__file__).parents[2]


def test_clean_deployment_contract_is_self_contained():
    result = validate_clean_deployment(PROJECT_ROOT)
    assert result["status"] == "ready"
    assert result["agent_services"] == [
        "postgres",
        "redis",
        "migrate",
        "api",
        "worker",
        "beat",
        "recovery",
        "web",
    ]
    assert result["supportlab_network"] == "supportlab-isolated"
    assert result["sample_pack_is_demo_data"] is True
    assert result["backend_image_contains_sample_pack"] is True
    assert result["shared_support_data_mounts"] == ["api", "worker"]


def test_missing_independent_recovery_is_not_a_ready_deployment(tmp_path):
    import yaml

    for name in (
        "compose.yaml",
        "Dockerfile",
        ".env.example",
        "docs/DEPLOYMENT.md",
        "lab/compose.yaml",
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PROJECT_ROOT / name, target)
    shutil.copytree(
        PROJECT_ROOT / "data/support-agent/sample-pack", tmp_path / "data/support-agent/sample-pack"
    )
    compose = tmp_path / "compose.yaml"
    data = yaml.safe_load(compose.read_text(encoding="utf-8"))
    data["services"].pop("recovery")
    compose.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ValueError, match="recovery"):
        validate_clean_deployment(tmp_path)


def test_missing_supportlab_bootstrap_is_not_a_ready_deployment(tmp_path):
    import yaml

    for name in (
        "compose.yaml", "Dockerfile", ".env.example", "docs/DEPLOYMENT.md", "lab/compose.yaml",
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PROJECT_ROOT / name, target)
    shutil.copytree(
        PROJECT_ROOT / "data/support-agent/sample-pack", tmp_path / "data/support-agent/sample-pack"
    )
    compose = tmp_path / "lab/compose.yaml"
    data = yaml.safe_load(compose.read_text(encoding="utf-8"))
    data["services"].pop("supportlab-bootstrap")
    compose.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ValueError, match="supportlab-bootstrap"):
        validate_clean_deployment(tmp_path)


def test_missing_or_parent_referencing_deployment_files_are_rejected(tmp_path):
    (tmp_path / "compose.yaml").write_text("services: {}", encoding="utf-8")
    with pytest.raises(ValueError, match="缺少"):
        validate_clean_deployment(tmp_path)

    (tmp_path / ".env.example").write_text("DATABASE_URL=x", encoding="utf-8")
    (tmp_path / "Dockerfile").write_text("Dockerfile", encoding="utf-8")
    (tmp_path / "lab").mkdir()
    (tmp_path / "lab" / "compose.yaml").write_text(
        "name: supportlab\nservices: {}\nnetworks:\n  supportlab:\n    name: supportlab-isolated\n",
        encoding="utf-8",
    )
    (tmp_path / "data" / "support-agent" / "sample-pack").mkdir(parents=True)
    (tmp_path / "data" / "support-agent" / "sample-pack" / "manifest.json").write_text(
        '{"not_enterprise_data": true}', encoding="utf-8"
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "DEPLOYMENT.md").write_text("deployment", encoding="utf-8")
    (tmp_path / "compose.yaml").write_text(
        'services:\n  api:\n    volumes: ["../private:/app/data"]\n', encoding="utf-8"
    )
    with pytest.raises(ValueError, match="上级目录"):
        validate_clean_deployment(tmp_path)
