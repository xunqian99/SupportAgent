"""Bootstrap must not widen the fixed probe principal or use the Agent DB."""

from types import SimpleNamespace

import pytest

from techresearch import supportlab_bootstrap as module


class Connection:
    def __init__(self, *, database="supportlab", flags=None, membership=False, owns=False):
        self.database, self.flags, self.membership, self.owns = database, flags, membership, owns
        self.statements = []

    def execute(self, query, args=()):
        text = query if isinstance(query, str) else query.as_string()
        self.statements.append(text)
        if "current_database()" in text:
            row = (self.database,)
        elif "pg_auth_members" in text:
            row = (self.membership,)
        elif "pg_class" in text:
            row = (self.owns,)
        elif "FROM pg_roles" in text:
            row = self.flags
        else:
            row = None
        return SimpleNamespace(fetchone=lambda: row)


def test_new_probe_role_has_fixed_minimal_privileges_and_password_is_sql_literal():
    connection = Connection()
    module.prepare_role(connection, "long'quoted-password-123456789")
    text = "\n".join(connection.statements)
    assert "CREATE ROLE supportlab_probe" in text
    assert all(word in text for word in ("NOSUPERUSER", "NOCREATEDB", "NOCREATEROLE", "NOREPLICATION", "NOBYPASSRLS", "NOINHERIT"))
    assert "long''quoted-password-123456789" in text
    assert "REVOKE TEMPORARY ON DATABASE supportlab FROM PUBLIC" in text
    assert "GRANT CONNECT ON DATABASE supportlab TO supportlab_probe" in text
    assert "default_transaction_read_only" in text
    assert "REVOKE ALL PRIVILEGES ON ALL TABLES" in text and "REVOKE ALL PRIVILEGES ON ALL SEQUENCES" in text
    assert "GRANT SELECT" not in text and "GRANT ALL" not in text


@pytest.mark.parametrize("changes", [{"flags": (True, False, False, False, False)},
                                     {"flags": (False, True, False, False, False)}, {"membership": True, "flags": (False,) * 5},
                                     {"owns": True, "flags": (False,) * 5}, {"database": "research"}])
def test_unsafe_existing_role_or_wrong_database_is_rejected_before_mutation(changes):
    connection = Connection(**changes)
    with pytest.raises(ValueError):
        module.prepare_role(connection, "fixed-probe-password-123456789")
    assert not any(line.startswith(("CREATE", "ALTER", "REVOKE", "GRANT")) for line in connection.statements)


def test_existing_safe_role_is_reconfigured_without_create():
    connection = Connection(flags=(False,) * 5)
    module.prepare_role(connection, "fixed-probe-password-123456789")
    assert not any(line.startswith("CREATE ROLE") for line in connection.statements)
    assert any(line.startswith("ALTER ROLE supportlab_probe") for line in connection.statements)


def test_missing_probe_password_stops_before_schema_or_connection(monkeypatch):
    calls = []
    monkeypatch.setattr(module, "bootstrap_lab_database", lambda config: calls.append("ddl"))
    monkeypatch.setattr(module.psycopg, "connect", lambda *a, **k: calls.append("connect"))
    with pytest.raises(ValueError):
        module.bootstrap_supportlab(SimpleNamespace(), probe_password="")
    assert calls == []
