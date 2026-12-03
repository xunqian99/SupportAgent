"""Strict, bounded runtime configuration in an operator-owned local directory.

This file primitive does not provide the later binding, journal or instance
lock. A replacement may take effect even when its final durability check fails.
"""

import json
import os
import re
import stat
import tempfile
from pathlib import Path

_CODES = frozenset({
    "delay_path_invalid", "delay_config_missing", "delay_config_invalid",
    "delay_storage_error", "delay_exists",
})


class DelayConfigError(ValueError):
    def __init__(self, code):
        self.code = code if code in _CODES else "delay_storage_error"
        super().__init__("下游配置当前不可用")


def _identity(value):
    return value.st_dev, value.st_ino


def _no_links(path):
    for part in reversed((path, *path.parents)):
        try:
            value = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(value.st_mode) or getattr(value, "st_file_attributes", 0) & 0x400:
            raise DelayConfigError("delay_path_invalid")


def _regular(path):
    _no_links(path)
    value = path.lstat()
    if not stat.S_ISREG(value.st_mode) or value.st_nlink != 1:
        raise DelayConfigError("delay_path_invalid")
    return value


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _constant(value):
    raise ValueError


def _delay(value):
    if type(value) is not int or value not in {0, 5000}:
        raise DelayConfigError("delay_config_invalid")
    return value


class DelayFile:
    def __init__(self, directory, instance_id):
        try:
            path = Path(directory)
            path_text = str(path)
            path_text.encode("utf-8")
            if (not path.is_absolute() or path.parent == path or ".." in path.parts
                    or "\x00" in path_text or path_text.startswith(("\\\\", "//"))
                    or type(instance_id) is not str or re.fullmatch(r"[0-9a-f]{32}", instance_id) is None):
                raise ValueError
        except (ValueError, TypeError, OSError):
            raise DelayConfigError("delay_path_invalid") from None
        self.directory, self.instance_id = path, instance_id
        self.path = path / "delay.json"

    def _directory(self, *, create=False):
        _no_links(self.directory)
        if create:
            self.directory.mkdir(parents=True, exist_ok=True)
        _no_links(self.directory)
        value = self.directory.lstat()
        if not stat.S_ISDIR(value.st_mode):
            raise DelayConfigError("delay_path_invalid")
        return _identity(value)

    def _check_directory(self, expected):
        if self._directory() != expected:
            raise DelayConfigError("delay_path_invalid")

    def _read(self):
        descriptor = None
        try:
            directory = self._directory()
            before = _regular(self.path)
            descriptor = os.open(
                self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0),
            )
            opened = os.fstat(descriptor)
            if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                    or _identity(before) != _identity(opened)):
                raise DelayConfigError("delay_path_invalid")
            raw = bytearray()
            while len(raw) < 1025:
                chunk = os.read(descriptor, 1025 - len(raw))
                if not chunk:
                    break
                raw.extend(chunk)
            self._check_directory(directory)
            if _identity(_regular(self.path)) != _identity(opened):
                raise DelayConfigError("delay_path_invalid")
            if len(raw) > 1024:
                raise DelayConfigError("delay_config_invalid")
            try:
                value = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant)
                if (type(value) is not dict or set(value) != {"schema_version", "instance_id", "delay_ms"}
                        or value["schema_version"] != "supportlab-delay-v1"
                        or value["instance_id"] != self.instance_id):
                    raise ValueError
                result = _delay(value["delay_ms"])
            except (ValueError, UnicodeError, RecursionError, OverflowError):
                raise DelayConfigError("delay_config_invalid") from None
            return result, _identity(opened)
        except DelayConfigError:
            raise
        except FileNotFoundError:
            raise DelayConfigError("delay_config_missing") from None
        except (NotADirectoryError, IsADirectoryError):
            raise DelayConfigError("delay_path_invalid") from None
        except OSError:
            raise DelayConfigError("delay_storage_error") from None
        finally:
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    raise DelayConfigError("delay_storage_error") from None

    def _sync_directory(self):
        if os.name == "posix":
            descriptor = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

    def _publish(self, delay_ms, *, create):
        temporary, descriptor = None, None
        try:
            expected_file = None if create else self._read()[1]
            directory = self._directory(create=create)
            _no_links(self.path)
            if create:
                try:
                    existing = self.path.lstat()
                except FileNotFoundError:
                    pass
                else:
                    if not stat.S_ISREG(existing.st_mode):
                        raise DelayConfigError("delay_path_invalid")
                    raise DelayConfigError("delay_exists")
            descriptor, name = tempfile.mkstemp(prefix=".delay-", suffix=".tmp", dir=self.directory)
            temporary = Path(name)
            stream = os.fdopen(descriptor, "wb")
            descriptor = None  # The stream now owns it, including exceptional exits.
            with stream:
                value = {"schema_version": "supportlab-delay-v1", "instance_id": self.instance_id, "delay_ms": delay_ms}
                stream.write(json.dumps(value, separators=(",", ":")).encode("utf-8") + b"\n")
                stream.flush()
                os.fsync(stream.fileno())
                written = _identity(os.fstat(stream.fileno()))
            self._check_directory(directory)
            _no_links(self.path)
            if create:
                os.link(temporary, self.path, follow_symlinks=False)
                temporary.unlink()
            else:
                if _identity(_regular(self.path)) != expected_file:
                    raise DelayConfigError("delay_path_invalid")
                os.replace(temporary, self.path)
            temporary = None
            self._check_directory(directory)
            if _identity(_regular(self.path)) != written:
                raise DelayConfigError("delay_path_invalid")
            self._sync_directory()
        except DelayConfigError:
            raise
        except FileExistsError:
            raise DelayConfigError("delay_exists") from None
        except FileNotFoundError:
            raise DelayConfigError("delay_config_missing") from None
        except (NotADirectoryError, IsADirectoryError):
            raise DelayConfigError("delay_path_invalid") from None
        except OSError:
            raise DelayConfigError("delay_storage_error") from None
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
                raise DelayConfigError("delay_storage_error") from None

    def create(self):
        self._publish(0, create=True)

    def read(self):
        return self._read()[0]

    def set(self, delay_ms):
        self._publish(_delay(delay_ms), create=False)
