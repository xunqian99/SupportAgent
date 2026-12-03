"""Explicit, isolated corpus copy for opt-in diagnosis acceptance.

The source is verified from a consistent PostgreSQL view. A fresh target keeps
the same saved corpus and vector identities; no parser or model is invoked.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
from copy import deepcopy
from pathlib import Path
from uuid import UUID


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _link(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _no_link_ancestors(path):
    for item in (path, *path.parents):
        _require(not _link(item), "diagnosis_clone_path_link")


def _preflight(engine, source_schema, source_data_root, target_schema,
               target_data_root, owner_id, username, expected_index):
    from techresearch.support.index_snapshot import validate_index_snapshot

    url = engine.url
    _require(url.drivername == "postgresql+psycopg" and url.host == "127.0.0.1"
             and url.port == 15434 and url.database == "research_test",
             "diagnosis_clone_database_scope")
    _require(type(source_schema) is str and re.fullmatch(r"b07l[0-9a-z_]{1,58}", source_schema),
             "diagnosis_clone_source_schema")
    _require(type(target_schema) is str and re.fullmatch(r"b07l6a_[0-9a-f]{32}", target_schema)
             and source_schema != target_schema, "diagnosis_clone_target_schema")
    try:
        _require(type(owner_id) is str and str(UUID(owner_id)) == owner_id,
                 "diagnosis_clone_owner")
    except (ValueError, TypeError, AttributeError):
        raise ValueError("diagnosis_clone_owner") from None
    _require(type(username) is str and 1 <= len(username) <= 120
             and username == username.strip() and all(ord(char) >= 32 for char in username),
             "diagnosis_clone_username")
    source, target = Path(source_data_root).absolute(), Path(target_data_root).absolute()
    _no_link_ancestors(source)
    _no_link_ancestors(target)
    _require(source.is_dir(), "diagnosis_clone_source_root")
    if target.exists():
        raise FileExistsError("diagnosis_clone_target_exists")
    source, target = source.resolve(strict=True), target.resolve(strict=False)
    _require(not target.is_relative_to(source) and not source.is_relative_to(target),
             "diagnosis_clone_root_overlap")
    _require(target.parent.is_dir(), "diagnosis_clone_target_parent")
    _require(type(expected_index) is dict and expected_index.get("owner_id") == owner_id,
             "diagnosis_clone_index_owner")
    index = validate_index_snapshot(expected_index, expected_index)
    return source, target, deepcopy(index)


def _mkdir(path, directories):
    if path.exists():
        _require(path.is_dir() and not _link(path), "diagnosis_clone_target_directory")
        return
    _mkdir(path.parent, directories)
    path.mkdir()
    identity = path.stat()
    directories[path] = (identity.st_dev, identity.st_ino)


def _copy_file(source, destination, expected, files, directories):
    _no_link_ancestors(source)
    before = source.stat()
    raw = source.read_bytes()
    after = source.stat()
    _require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
             == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
             and len(raw) == expected["byte_size"]
             and hashlib.sha256(raw).hexdigest() == expected["sha256"],
             "diagnosis_clone_source_file_changed")
    _mkdir(destination.parent, directories)
    with destination.open("xb") as stream:
        identity = os.fstat(stream.fileno())
        # Own the file before write/flush/fsync: even a partial write is ours.
        files[destination] = (identity.st_dev, identity.st_ino, raw)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    _require(destination.read_bytes() == raw, "diagnosis_clone_target_file_changed")


def _cleanup(files, directories):
    for path, identity in reversed(list(files.items())):
        try:
            actual = path.lstat()
            if (stat.S_ISREG(actual.st_mode)
                    and (actual.st_dev, actual.st_ino) == identity[:2]
                    and identity[2].startswith(path.read_bytes())):
                path.unlink()
        except OSError:
            pass
    # Never walk or remove directories created by someone else.
    for path, identity in reversed(list(directories.items())):
        try:
            actual = path.lstat()
            if stat.S_ISDIR(actual.st_mode) and (actual.st_dev, actual.st_ino) == identity:
                path.rmdir()
        except OSError:
            pass


def clone_diagnosis_corpus(
    engine, *, source_schema, source_data_root, target_schema, target_data_root,
    owner_id, username, expected_index,
) -> dict:
    """Copy selected versions in one RR transaction, retaining uncertain commits."""
    from sqlalchemy import bindparam, text
    from sqlalchemy.orm import Session

    from techresearch.storage import (
        Base,
        SupportArtifact,
        SupportChunk,
        SupportSource,
        SupportSourceVersion,
        User,
    )
    from techresearch.support.index_snapshot import SupportIndexSnapshotService

    source_root, target_root, expected = _preflight(
        engine, source_schema, source_data_root, target_schema, target_data_root,
        owner_id, username, expected_index,
    )
    files, directories = {}, {}
    commit_started = False
    try:
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
            transaction = connection.begin()
            try:
                if connection.scalar(text("SELECT 1 FROM pg_namespace WHERE nspname=:name"),
                                     {"name": target_schema}):
                    raise FileExistsError("diagnosis_clone_target_schema_exists")
                connection.execution_options(schema_translate_map={None: source_schema})
                # Sequential sessions share the physical connection/transaction.
                # Changing a Connection's execution_options mutates it in place.
                with Session(bind=connection, expire_on_commit=False) as source_session:
                    source_service = SupportIndexSnapshotService(
                        None, source_root, profile=expected["embedding_profile"],
                    )
                    source_bundle = source_service.capture_in_session(
                        source_session, owner_id, expected["version_ids"],
                    )
                    _require(source_bundle["index_snapshot"] == expected,
                             "diagnosis_clone_source_index_drift")
                    user = source_session.get(User, owner_id)
                    _require(user is not None and user.username == username,
                             "diagnosis_clone_account_binding")

                quote = connection.dialect.identifier_preparer.quote
                source_prefix, target_prefix = quote(source_schema) + ".", quote(target_schema) + "."
                connection.exec_driver_sql("CREATE SCHEMA " + quote(target_schema) + " AUTHORIZATION CURRENT_USER")
                connection.execution_options(schema_translate_map={None: target_schema})
                Base.metadata.create_all(connection)
                _mkdir(target_root, directories)
                connection.execute(text(
                    "INSERT INTO " + target_prefix + "users (id,username,password_hash) "
                    "VALUES (:id,:username,:password)"
                ), {"id": owner_id, "username": username, "password": "diagnosis-clone-no-login"})

                # Explicit source and target schema/columns; vectors and terms
                # stay in PostgreSQL instead of passing through Python values.
                for model in (SupportSource, SupportSourceVersion, SupportArtifact, SupportChunk):
                    table = model.__table__
                    columns = ", ".join(quote(column.name) for column in table.columns)
                    selected = ", ".join("src." + quote(column.name) for column in table.columns)
                    if model is SupportSource:
                        predicate = (
                            "src.owner_id=:owner AND src.id IN (SELECT source_id FROM "
                            + source_prefix + "support_source_versions WHERE id IN :versions)"
                        )
                    elif model is SupportSourceVersion:
                        predicate = "src.id IN :versions"
                    else:
                        predicate = "src.version_id IN :versions"
                    statement = text(
                        "INSERT INTO " + target_prefix + quote(table.name) + " (" + columns + ") "
                        "SELECT " + selected + " FROM " + source_prefix + quote(table.name)
                        + " AS src WHERE " + predicate
                    ).bindparams(bindparam("versions", expanding=True))
                    parameters = {"versions": expected["version_ids"], "owner": owner_id}
                    connection.execute(statement, parameters)

                for version in source_bundle["snapshot"]["versions"]:
                    for artifact in version["artifacts"].values():
                        relative = Path(artifact["path"])
                        _require(not relative.is_absolute() and ".." not in relative.parts
                                 and relative.parts[:3] == (owner_id, version["source_id"],
                                                            version["source_version_id"]),
                                 "diagnosis_clone_artifact_scope")
                        _copy_file(source_root / relative, target_root / relative,
                                   artifact, files, directories)
                        connection.execute(text(
                            "UPDATE " + target_prefix + "support_artifacts SET path=:path WHERE id=:id"
                        ), {"path": str(target_root / relative), "id": artifact["id"]})
                with Session(bind=connection, expire_on_commit=False) as target_session:
                    target_service = SupportIndexSnapshotService(
                        None, target_root, profile=expected["embedding_profile"],
                    )
                    target_bundle = target_service.capture_in_session(
                        target_session, owner_id, expected["version_ids"],
                    )
                    _require(target_bundle == source_bundle, "diagnosis_clone_snapshot_mismatch")
                    counts = {
                        "versions": len(expected["version_ids"]),
                        "chunks": sum(row["chunk_count"] for row in expected["versions"]),
                        "files": len(files), "tables": len(Base.metadata.tables),
                    }
                result = {
                    "schema": target_schema, "owner_id": owner_id, "username": username,
                    "version_ids": list(expected["version_ids"]),
                    "corpus_snapshot_fingerprint": target_bundle["snapshot"]["fingerprint"],
                    "index_snapshot_fingerprint": target_bundle["index_snapshot"]["fingerprint"],
                    **counts, "jobs": 0, "outbox": 0,
                }
                commit_started = True
                transaction.commit()
            except BaseException:
                if not commit_started and transaction.is_active:
                    transaction.rollback()
                raise
        return result
    except BaseException:
        if not commit_started:
            _cleanup(files, directories)
        # A failed commit response is uncertain. Keep the new files/schema
        # available for reconciliation instead of breaking a committed corpus.
        raise

