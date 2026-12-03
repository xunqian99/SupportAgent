"""Immutable host manifests inside an operator-owned, trusted local directory.

The host directory is not shared with the Agent or MCP. Visible links/reparse
points are refused. This does not promise protection from a local administrator
renaming trusted parent directories concurrently with an operation.
"""

import os
import re
import stat
import tempfile
from pathlib import Path


def _error(code):
    from .supportlab_manifest import LabControlError

    return LabControlError(code)


def _instance(value):
    if type(value) is not str or re.fullmatch(r"[0-9a-f]{32}", value) is None:
        raise _error("control_path_invalid")
    return value


def _links(path):
    for part in reversed((path, *path.parents)):
        try:
            value = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(value.st_mode) or getattr(value, "st_file_attributes", 0) & 0x400:
            raise _error("control_path_invalid")


class ManifestStore:
    def __init__(self, root):
        self.root = Path(root).absolute()

    def _path(self, instance_id):
        return self.root / _instance(instance_id) / "manifest.json"

    def save(self, manifest):
        from .supportlab_manifest import LabControlError, parse_manifest

        try:
            checked = parse_manifest(manifest.model_dump_json().encode("utf-8"))
        except LabControlError:
            raise
        except (AttributeError, TypeError, ValueError):
            raise _error("manifest_invalid") from None
        target = self._path(checked.instance_id)
        temporary = None
        try:
            _links(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            _links(target)
            if not target.parent.is_dir():
                raise _error("control_path_invalid")
            descriptor, temporary_name = tempfile.mkstemp(prefix=".manifest-", suffix=".tmp", dir=target.parent)
            temporary = Path(temporary_name)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(checked.model_dump_json().encode("utf-8") + b"\n")
                stream.flush()
                os.fsync(stream.fileno())
                written = os.fstat(stream.fileno())
            _links(target)
            # Linking a fully written sibling publishes without replacing an
            # existing registration, including when two host processes race.
            os.link(temporary, target, follow_symlinks=False)
            _links(target)
            published = target.lstat()
            if (published.st_dev, published.st_ino) != (written.st_dev, written.st_ino):
                raise _error("control_path_invalid")
            if os.name == "posix":
                directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            return target
        except LabControlError:
            raise
        except FileExistsError:
            raise _error("manifest_exists") from None
        except (NotADirectoryError, IsADirectoryError):
            raise _error("control_path_invalid") from None
        except OSError:
            raise _error("control_storage_error") from None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    # Never remove the published identity to hide a cleanup
                    # failure. The caller receives a safe failure instead.
                    raise _error("control_storage_error") from None

    def load(self, instance_id):
        from .supportlab_manifest import LabControlError, parse_manifest

        target = self._path(instance_id)
        descriptor = None
        try:
            _links(target)
            before = target.lstat()
            if not stat.S_ISREG(before.st_mode):
                raise _error("control_path_invalid")
            descriptor = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode) or (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
                raise _error("control_path_invalid")
            chunks, remaining = [], 65537
            while remaining:
                chunk = os.read(descriptor, min(8192, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            _links(target)
            after = target.lstat()
            if (after.st_dev, after.st_ino) != (opened.st_dev, opened.st_ino):
                raise _error("control_path_invalid")
            result = parse_manifest(b"".join(chunks))
            if result.instance_id != instance_id:
                raise _error("identity_mismatch")
            return result
        except LabControlError:
            raise
        except FileNotFoundError:
            raise _error("manifest_missing") from None
        except (NotADirectoryError, IsADirectoryError):
            raise _error("control_path_invalid") from None
        except OSError:
            raise _error("control_storage_error") from None
        finally:
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    raise _error("control_storage_error") from None
