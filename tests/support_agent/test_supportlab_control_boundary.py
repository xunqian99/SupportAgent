"""The removed HTTP control surface cannot remain a public fault command."""

import sys

import pytest

from techresearch import cli


def test_old_http_control_command_is_removed_until_owned_host_control_exists(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["support-agent", "support-lab", "--help"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert not hasattr(cli, "support_lab_control")
