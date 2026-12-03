"""A clean copy must exclude user secrets, models, node_modules and build output."""

import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def driver(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "live"))
    return importlib.import_module("support_clean_deployment_check")


def test_dry_run_creates_nothing_and_never_loads_model_configuration(driver, tmp_path):
    code = """
import builtins, runpy, sys
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name.split('.')[0] in {'techresearch', 'httpx', 'yaml', 'sqlalchemy'}:
        raise AssertionError('execution dependency imported')
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
sys.argv=['clean-check']
runpy.run_path(TARGET,run_name='__main__')
""".replace("TARGET", repr(str(Path(driver.__file__).resolve())))
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True,
                            encoding="utf-8", timeout=15, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["actual_model_calls"] is False and list(tmp_path.iterdir()) == []


def test_source_copy_contains_template_env_and_excludes_ignored_runtime_state(driver, tmp_path):
    target = tmp_path / "source"
    driver.copy_source(target)
    assert (target / ".env").read_bytes() == (driver.ROOT / ".env.example").read_bytes()
    assert not (target / "data/support-agent/models").exists()
    assert not (target / "web/node_modules").exists() and not (target / "web/dist").exists()
    assert not (target / ".venv").exists() and not (target / "artifacts").exists()
    assert (target / "src/techresearch/support/graph.py").read_bytes() == (driver.ROOT / "src/techresearch/support/graph.py").read_bytes()
    with pytest.raises(FileExistsError):
        driver.copy_source(target)


def test_missing_key_stops_before_output_docker_or_source_copy(driver, monkeypatch, tmp_path):
    from techresearch import config

    monkeypatch.setattr(config, "settings", lambda: SimpleNamespace(dashscope_api_key=""))
    monkeypatch.setattr(driver, "copy_source", lambda *_: pytest.fail("copy before credential check"))
    assert driver.execute(tmp_path / "absent") == 2
    assert list(tmp_path.iterdir()) == []
