"""Immutable private versions of a lab's native delay-directory binding.

These file primitives do not grant authority over a Docker resource. The host
manager owns the instance lock and validates current resource and mount facts.
"""

import json
import os
import stat
import tempfile
from datetime import UTC, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from .supportlab_control_files import _instance, _links
from .supportlab_manifest import FullID, LabControlError

MAX_BINDING_BYTES = 16384
_Instance = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


def native_directory(value):
    """Validate native path shape without reading or creating its directory."""
    try:
        path = Path(value)
        text = str(path)
        text.encode("utf-8")
        if (not path.is_absolute() or path.parent == path or ".." in path.parts
                or not 0 < len(text) <= 4096 or "\x00" in text
                or text.startswith(("\\\\", "//"))):
            raise ValueError
        return path
    except (ValueError, TypeError, OSError):
        raise LabControlError("delay_binding_mismatch") from None


def directory_identity(value):
    """Read an actual ordinary directory's identity; never follow visible links."""
    try:
        path = native_directory(value)
        _links(path)
        facts = path.lstat()
        if not stat.S_ISDIR(facts.st_mode):
            raise ValueError
        return facts.st_dev, facts.st_ino
    except (ValueError, TypeError, OSError):
        raise LabControlError("delay_binding_mismatch") from None


class DelayBinding(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, hide_input_in_errors=True,
        revalidate_instances="always",
    )

    schema_version: Literal["supportlab-delay-binding-v1"]
    instance_id: _Instance
    manifest_sha256: _Digest
    daemon_id: Annotated[str, Field(min_length=1, max_length=128)]
    downstream_id: FullID
    runtime_directory: Annotated[str, Field(min_length=1, max_length=4096, repr=False)]
    directory_device: Annotated[int, Field(ge=0)]
    directory_inode: Annotated[int, Field(gt=0)]
    mount_source: Annotated[str, Field(min_length=1, max_length=4096, repr=False)]
    mount_destination: Literal["/app/supportlab-delay"]
    mount_type: Literal["bind"]
    read_only: Literal[True]
    created_at: AwareDatetime

    @field_validator("runtime_directory", "mount_source")
    @classmethod
    def native_paths(cls, value):
        native_directory(value)
        # Preserve the daemon's original Source string in this version.
        return value

    @field_validator("daemon_id")
    @classmethod
    def opaque_daemon(cls, value):
        if any(not 33 <= ord(character) <= 126 for character in value):
            raise ValueError("Docker标识必须为有界单行ASCII")
        return value

    @field_validator("read_only", mode="before")
    @classmethod
    def exact_readonly(cls, value):
        if type(value) is not bool or value is not True:
            raise ValueError("延迟目录必须为严格只读绑定")
        return value

    @field_validator("created_at")
    @classmethod
    def utc_created_at(cls, value):
        if value.utcoffset() != timedelta(0):
            raise ValueError("目录绑定时间必须使用UTC")
        return value.astimezone(UTC)


def _checked(value):
    try:
        if not isinstance(value, DelayBinding):
            raise ValueError
        return DelayBinding.model_validate(value)
    except (ValueError, TypeError, AttributeError):
        raise LabControlError("delay_binding_invalid") from None


def binding_bytes(binding):
    """The exact allowed persisted representation, including its final newline."""
    checked = _checked(binding)
    try:
        raw = json.dumps(
            checked.model_dump(mode="json"), sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8") + b"\n"
        if len(raw) > MAX_BINDING_BYTES:
            raise ValueError
        return raw
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise LabControlError("delay_binding_invalid") from None


def binding_fingerprint(binding):
    return sha256(binding_bytes(binding)).hexdigest()


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _nonfinite(value):
    raise ValueError


def _parse(raw):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_BINDING_BYTES:
            raise ValueError
        json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_nonfinite)
        item = DelayBinding.model_validate_json(raw)
        if binding_bytes(item) != raw:
            raise ValueError
        return item
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise LabControlError("delay_binding_invalid") from None


def _identity(facts):
    return facts.st_dev, facts.st_ino


def _regular(path):
    _links(path)
    facts = path.lstat()
    if not stat.S_ISREG(facts.st_mode) or facts.st_nlink != 1:
        raise LabControlError("control_path_invalid")
    return facts


def _sync_directory(path):
    if os.name == "posix":
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


class DelayBindingStore:
    def __init__(self, root):
        try:
            self.root = Path(root).absolute()
            native_directory(self.root)
        except (ValueError, TypeError, OSError):
            raise LabControlError("control_path_invalid") from None

    def _path(self, instance_id):
        return self.root / _instance(instance_id) / "delay-binding-v1.json"

    def save(self, binding):
        checked = _checked(binding)
        raw = binding_bytes(checked)
        target = self._path(checked.instance_id)
        temporary, descriptor = None, None
        try:
            _links(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            _links(target)
            if not stat.S_ISDIR(target.parent.lstat().st_mode):
                raise LabControlError("control_path_invalid")
            try:
                existing = target.lstat()
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISREG(existing.st_mode):
                    raise LabControlError("control_path_invalid")
                # A competing complete publication is never overwritten, even
                # while its temporary hard-link name is being cleaned up.
                raise LabControlError("delay_binding_exists")
            descriptor, name = tempfile.mkstemp(prefix=".delay-binding-", suffix=".tmp", dir=target.parent)
            temporary = Path(name)
            stream = os.fdopen(descriptor, "wb")
            descriptor = None
            with stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
                written = _identity(os.fstat(stream.fileno()))
            _links(target)
            os.link(temporary, target, follow_symlinks=False)
            temporary.unlink()
            temporary = None
            if _identity(_regular(target)) != written:
                raise LabControlError("control_path_invalid")
            _sync_directory(target.parent)
            return target
        except LabControlError:
            raise
        except FileExistsError:
            raise LabControlError("delay_binding_exists") from None
        except (NotADirectoryError, IsADirectoryError):
            raise LabControlError("control_path_invalid") from None
        except OSError:
            raise LabControlError("control_storage_error") from None
        finally:
            cleanup_failed = False
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    cleanup_failed = True
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    cleanup_failed = True
            if cleanup_failed:
                raise LabControlError("control_storage_error") from None

    def load(self, instance_id):
        target = self._path(instance_id)
        descriptor = None
        try:
            before = _regular(target)
            descriptor = os.open(
                target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0),
            )
            opened = os.fstat(descriptor)
            if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                    or _identity(before) != _identity(opened)):
                raise LabControlError("control_path_invalid")
            raw = bytearray()
            while len(raw) < MAX_BINDING_BYTES + 1:
                part = os.read(descriptor, MAX_BINDING_BYTES + 1 - len(raw))
                if not part:
                    break
                raw.extend(part)
            if _identity(_regular(target)) != _identity(opened):
                raise LabControlError("control_path_invalid")
            item = _parse(bytes(raw))
            if item.instance_id != instance_id:
                raise LabControlError("delay_binding_mismatch")
            return item
        except LabControlError:
            raise
        except FileNotFoundError:
            raise LabControlError("delay_binding_missing") from None
        except (NotADirectoryError, IsADirectoryError):
            raise LabControlError("control_path_invalid") from None
        except OSError:
            raise LabControlError("control_storage_error") from None
        finally:
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    raise LabControlError("control_storage_error") from None
