"""TC-S1-04: explicitly prepare local resources; never hide preparation errors."""

import json

import pytest

from techresearch import cli
from techresearch.support import pdf_resources, tokenization
from techresearch.support.chunking import ChunkingError
from techresearch.support.parsers import ParseError


@pytest.mark.parametrize("custom_path", [False, True])
def test_prepare_resources_cli_uses_default_or_requested_directory(
    tmp_path, monkeypatch, capsys, custom_path
):
    requested = tmp_path / ("custom" if custom_path else "default")
    monkeypatch.setattr(tokenization, "DEFAULT_RESOURCE_DIR", requested)
    calls = []

    def prepare(path):
        calls.append(path)
        return {"model_id": tokenization.MODEL_ID, "revision": tokenization.MODEL_REVISION}

    monkeypatch.setattr(tokenization, "prepare_tokenizer", prepare)
    args = ["techresearch", "support-prepare-resources", "--kind", "tokenizer"]
    if custom_path:
        args += ["--path", str(requested)]
    monkeypatch.setattr("sys.argv", args)
    cli.main()
    assert calls == [requested]
    assert json.loads(capsys.readouterr().out)["revision"] == tokenization.MODEL_REVISION


def test_prepare_resources_cli_fails_with_actionable_error(monkeypatch, capsys):
    def fail(path):
        raise ChunkingError("tokenizer_not_configured", "tokenizer 资源准备失败")

    monkeypatch.setattr(tokenization, "prepare_tokenizer", fail)
    monkeypatch.setattr(
        "sys.argv", ["techresearch", "support-prepare-resources", "--kind", "tokenizer"]
    )
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code != 0
    assert "tokenizer 资源准备失败" in capsys.readouterr().err


def test_pdf_preparation_cli_selects_pdf_resources(tmp_path, monkeypatch, capsys):
    calls = []

    def prepare(path):
        calls.append(path)
        return {"layout_revision": pdf_resources.LAYOUT_REVISION}

    monkeypatch.setattr(pdf_resources, "prepare_pdf_resources", prepare)
    monkeypatch.setattr("sys.argv", [
        "techresearch", "support-prepare-resources", "--kind", "pdf", "--path", str(tmp_path)
    ])
    cli.main()
    assert calls == [tmp_path]
    assert json.loads(capsys.readouterr().out)["layout_revision"] == pdf_resources.LAYOUT_REVISION


def test_pdf_preparation_cli_reports_configuration_failure(monkeypatch, capsys):
    def fail(path):
        raise ParseError("parser_not_configured", "PDF 模型资源准备失败")

    monkeypatch.setattr(pdf_resources, "prepare_pdf_resources", fail)
    monkeypatch.setattr("sys.argv", ["techresearch", "support-prepare-resources", "--kind", "pdf"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code != 0
    assert "PDF 模型资源准备失败" in capsys.readouterr().err
