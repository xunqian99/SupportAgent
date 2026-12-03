"""Configuration surface for the separate diagnostic lab."""

import re
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError


class SupportLabSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SUPPORTLAB_", env_file=".env", extra="ignore")
    database_url: str = Field(repr=False)
    broker_url: str = Field(repr=False)
    downstream_url: str
    queue: str = "supportlab.tasks"
    downstream_timeout_seconds: float = Field(default=2, gt=0, le=30, allow_inf_nan=False)
    broker_timeout_seconds: float = Field(default=1, gt=0, le=5, allow_inf_nan=False)
    db_connect_timeout_seconds: int = Field(default=3, strict=True, ge=1, le=10)
    worker_name: str = "supportlab@%h"
    log_dir: Path = Path("data/supportlab/logs")

    @field_validator("database_url")
    @classmethod
    def separate_database(cls, value):
        try:
            url = make_url(value)
            valid = url.drivername == "postgresql+psycopg" and url.database == "supportlab" and url.host and not url.query
        except (ValueError, SQLAlchemyError):
            valid = False
        if not valid:
            raise ValueError("Lab必须使用独立supportlab PostgreSQL数据库，连接参数由服务统一设置")
        return value

    @field_validator("broker_url", "downstream_url")
    @classmethod
    def fixed_network_targets(cls, value, info):
        try:
            url = urlsplit(value)
            _ = url.port
            valid = bool(url.hostname) and not url.query and not url.fragment and not any(char.isspace() for char in value)
            if info.field_name == "broker_url":
                valid = valid and url.scheme == "redis" and re.fullmatch(r"/(?:[0-9]|1[0-5])", url.path)
            else:
                valid = valid and url.scheme in {"http", "https"} and not url.username and not url.password and url.path == "/work"
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("Lab网络目标必须为固定、无覆盖参数的登记地址")
        return value

    @field_validator("queue", "worker_name")
    @classmethod
    def independent_queue_and_worker(cls, value, info):
        pattern = r"supportlab\.[a-zA-Z0-9_.-]{1,80}" if info.field_name == "queue" else r"supportlab@[a-zA-Z0-9_.%\-]{1,100}"
        if re.fullmatch(pattern, value) is None:
            raise ValueError("Lab队列和worker必须有独立supportlab标识")
        return value

    @field_validator("db_connect_timeout_seconds", mode="before")
    @classmethod
    def environment_integer(cls, value):
        if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
            return int(value)
        return value


class SupportLabProbeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SUPPORTLAB_", env_file=".env", extra="ignore", hide_input_in_errors=True)
    environment_id: str = "supportlab"
    owner_id: str
    mcp_token: SecretStr = Field(exclude=True, repr=False)
    api_url: str
    broker_probe_url: SecretStr = Field(exclude=True, repr=False)
    database_probe_url: SecretStr = Field(exclude=True, repr=False)
    dependency_url: str
    queue: str = "supportlab.tasks"
    worker_name: str = "supportlab@worker"
    log_dir: Path = Path("data/supportlab/logs")
    network_timeout_seconds: float = Field(default=1, gt=0, le=3, allow_inf_nan=False)
    probe_timeout_seconds: float = Field(default=5, gt=0, le=10, allow_inf_nan=False)
    allowed_hosts: list[str] = ["localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*", "supportlab-mcp", "supportlab-mcp:*"]

    @field_validator("owner_id")
    @classmethod
    def canonical_owner(cls, value):
        try:
            if str(UUID(value)) != value:
                raise ValueError
        except ValueError:
            raise ValueError("MCP owner必须是规范账户UUID") from None
        return value

    @field_validator("environment_id", "queue", "worker_name")
    @classmethod
    def registered_identifiers(cls, value, info):
        patterns = {"environment_id": r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}",
                    "queue": r"supportlab\.[a-zA-Z0-9_.-]{1,80}", "worker_name": r"supportlab@[a-zA-Z0-9_.-]{1,100}"}
        if re.fullmatch(patterns[info.field_name], value) is None:
            raise ValueError("探针标识必须来自固定登记且worker不能含模板")
        return value

    @field_validator("mcp_token")
    @classmethod
    def read_only_credential(cls, value):
        text = value.get_secret_value()
        if not 16 <= len(text) <= 256 or any(not 33 <= ord(char) <= 126 for char in text):
            raise ValueError("MCP凭据必须为16至256个可打印ASCII字符")
        return value

    @field_validator("api_url", "dependency_url")
    @classmethod
    def fixed_http_endpoint(cls, value, info):
        try:
            url = urlsplit(value)
            _ = url.port
            expected = "/health" if info.field_name == "api_url" else "/probe"
            valid = url.scheme in {"http", "https"} and url.hostname and url.path == expected and not (
                url.username or url.password or url.query or url.fragment or any(char.isspace() for char in value)
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("探针HTTP目标必须为固定健康/探测路径")
        return value

    @field_validator("broker_probe_url", "database_probe_url")
    @classmethod
    def fixed_secret_target(cls, value, info):
        text = value.get_secret_value()
        try:
            if info.field_name == "database_probe_url":
                url = make_url(text)
                valid = url.drivername in {"postgresql", "postgresql+psycopg"} and url.host and url.database == "supportlab" and not url.query
                valid = valid and not any(char.isspace() for char in text) and "#" not in text
            else:
                url = urlsplit(text)
                _ = url.port
                valid = url.scheme == "redis" and url.hostname and not (url.query or url.fragment) and re.fullmatch(r"/(?:[0-9]|1[0-5])", url.path)
                valid = valid and not any(char.isspace() for char in text)
        except (ValueError, SQLAlchemyError):
            valid = False
        if not valid:
            raise ValueError("探针连接必须为无覆盖参数的独立登记目标")
        return value

    @field_validator("network_timeout_seconds", "probe_timeout_seconds", mode="before")
    @classmethod
    def numeric_budget(cls, value):
        if isinstance(value, bool):
            raise ValueError("探针预算不能为bool")
        return value

    @field_validator("allowed_hosts")
    @classmethod
    def exact_host_allowlist(cls, value):
        if not value or len(value) != len(set(value)) or len(value) > 20 or any(
            re.fullmatch(r"[a-zA-Z0-9_.-]+(?::(?:[0-9]{1,5}|\*))?", host) is None for host in value
        ):
            raise ValueError("MCP Host白名单必须为非空固定主机集")
        return value


class SupportLabBootstrapSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SUPPORTLAB_", env_file=".env", extra="ignore", hide_input_in_errors=True)
    probe_database_password: SecretStr = Field(exclude=True, repr=False)

    @field_validator("probe_database_password")
    @classmethod
    def valid_probe_password(cls, value):
        password = value.get_secret_value()
        if not 16 <= len(password) <= 128 or any(ord(char) < 32 for char in password) or not password.strip():
            raise ValueError("只读数据库密码必须为16至128个单行字符")
        return value
