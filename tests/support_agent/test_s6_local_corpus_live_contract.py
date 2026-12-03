"""Acceptance preflight accepts source URIs but rejects actual drive paths."""

import importlib
import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import pytest


@pytest.fixture
def live_inputs(monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "tests/live"))
    driver = importlib.import_module("support_local_corpus_check_v3")
    manifest = json.loads((root / driver.LOCAL_MANIFEST).read_text(encoding="utf-8"))
    manuals = {
        row["path"]: (root / "data/support-agent/manuals" / row["path"]).read_bytes()
        for row in manifest["sources"]
    }
    codes = {
        reference["path"]: (root / reference["path"]).read_bytes()
        for row in manifest["sources"] for reference in row["code_references"]
    }
    return driver, manifest, manuals, codes


def test_actual_manual_preflight_accepts_declared_support_uris(live_inputs):
    driver, manifest, manuals, codes = live_inputs
    driver.assert_manual_inputs_and_source_references(manifest, manuals, codes)


@pytest.mark.parametrize("path", ["C:/private/control", "Z:\\private\\control"])
def test_manual_preflight_still_rejects_drive_paths(live_inputs, path):
    driver, manifest, manuals, codes = live_inputs
    requested, originals = deepcopy(manifest), dict(manuals)
    row = requested["sources"][0]
    raw = originals[row["path"]] + ("\n" + path + "\n").encode("utf-8")
    originals[row["path"]] = raw
    row.update(byte_size=len(raw), raw_sha256=sha256(raw).hexdigest())
    with pytest.raises(AssertionError):
        driver.assert_manual_inputs_and_source_references(requested, originals, codes)


def test_readonly_probe_passes_libpq_options_as_keyword_arguments(live_inputs, monkeypatch, tmp_path):
    from sqlalchemy.engine import make_url

    driver, _, _, _ = live_inputs
    acceptance = driver.LocalCorpusAcceptance(
        make_url("postgresql+psycopg://placeholder@127.0.0.1:15434/research_test"), tmp_path,
    )
    observed = {}

    class ConnectionObserved(Exception):
        pass

    def connect(url, **kwargs):
        observed.update(url=url, kwargs=kwargs)
        raise ConnectionObserved

    monkeypatch.setattr(driver.psycopg, "connect", connect)
    with pytest.raises(ConnectionObserved):
        acceptance.old_a4_and_public()
    assert "options" not in make_url(observed["url"]).query
    assert observed["kwargs"]["options"] == "-cdefault_transaction_read_only=on -cstatement_timeout=10000"
    assert observed["kwargs"]["autocommit"] is True
    assert observed["kwargs"]["connect_timeout"] == 5
