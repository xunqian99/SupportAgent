"""Explicit schema and read-only principal bootstrap for the isolated lab."""

import json

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url

from .supportlab_config import SupportLabBootstrapSettings, SupportLabSettings
from .supportlab_storage import bootstrap_lab_database


def prepare_role(connection, password):
    password = SupportLabBootstrapSettings(_env_file=None, probe_database_password=password).probe_database_password.get_secret_value()
    if connection.execute("SELECT current_database()").fetchone() != ("supportlab",):
        raise ValueError("角色bootstrap只允许独立supportlab数据库")
    role = connection.execute(
        "SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls FROM pg_roles WHERE rolname='supportlab_probe'"
    ).fetchone()
    if role is not None:
        membership = connection.execute(
            "SELECT EXISTS(SELECT 1 FROM pg_auth_members WHERE member=(SELECT oid FROM pg_roles WHERE rolname='supportlab_probe'))"
        ).fetchone()
        ownership = connection.execute(
            "SELECT EXISTS(SELECT 1 FROM pg_class WHERE relowner=(SELECT oid FROM pg_roles WHERE rolname='supportlab_probe')) "
            "OR EXISTS(SELECT 1 FROM pg_database WHERE datdba=(SELECT oid FROM pg_roles WHERE rolname='supportlab_probe')) "
            "OR EXISTS(SELECT 1 FROM pg_namespace WHERE nspowner=(SELECT oid FROM pg_roles WHERE rolname='supportlab_probe'))"
        ).fetchone()
        if len(role) != 5 or any(role) or membership != (False,) or ownership != (False,):
            raise ValueError("既有探针角色含未授权权限，拒绝自动修改")
    else:
        connection.execute("CREATE ROLE supportlab_probe WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT")
    connection.execute(sql.SQL(
        "ALTER ROLE supportlab_probe WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT PASSWORD {}"
    ).format(sql.Literal(password)))
    for statement in (
        "ALTER ROLE supportlab_probe SET default_transaction_read_only=on",
        "REVOKE ALL PRIVILEGES ON DATABASE supportlab FROM supportlab_probe",
        "REVOKE TEMPORARY ON DATABASE supportlab FROM PUBLIC",
        "GRANT CONNECT ON DATABASE supportlab TO supportlab_probe",
        "REVOKE ALL PRIVILEGES ON SCHEMA public FROM supportlab_probe",
        "REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM supportlab_probe",
        "REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM supportlab_probe",
    ):
        connection.execute(statement)


def bootstrap_supportlab(config=None, *, probe_password=None):
    if probe_password is None:
        probe_password = SupportLabBootstrapSettings().probe_database_password
    validated = SupportLabBootstrapSettings(_env_file=None, probe_database_password=probe_password)
    config = config or SupportLabSettings()
    password = validated.probe_database_password
    bootstrap_lab_database(config)
    dsn = make_url(config.database_url).set(drivername="postgresql").render_as_string(hide_password=False)
    try:
        with psycopg.connect(dsn, connect_timeout=config.db_connect_timeout_seconds,
                             options="-c statement_timeout=5000 -c lock_timeout=2000") as connection:
            prepare_role(connection, password)
    except Exception:
        raise ValueError("Lab只读角色bootstrap失败，请核对独立数据库及角色权限") from None


def main():
    try:
        bootstrap_supportlab()
    except Exception:
        print(json.dumps({"status": "failed", "error_code": "lab_bootstrap_failed"}))
        return 2
    print(json.dumps({"status": "ready", "probe_role": "supportlab_probe"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
