from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from typing import Annotated

from pydantic import AnyHttpUrl, BeforeValidator, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _token_hashes(value: object) -> dict[str, str]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("MCP_CLIENT_TOKEN_HASHES must be a JSON object") from exc
    if not isinstance(value, dict):
        raise ValueError("MCP_CLIENT_TOKEN_HASHES must be a JSON object")  # noqa: TRY004 - Pydantic requires ValueError
    return {str(name): str(token_hash).lower() for name, token_hash in value.items()}


TokenHashMap = Annotated[dict[str, str], NoDecode, BeforeValidator(_token_hashes)]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        extra="ignore",
        case_sensitive=True,
    )

    DOCMOST_BASE_URL: AnyHttpUrl
    DOCMOST_SERVICE_EMAIL: str
    DOCMOST_SERVICE_PASSWORD: SecretStr
    GATEWAY_API_TOKEN: SecretStr

    DOCMOST_REQUEST_TIMEOUT_SECONDS: float = 30
    DOCMOST_EXPORT_TIMEOUT_SECONDS: float = 300
    DOCMOST_MAX_UPLOAD_BYTES: int = 52_428_800
    DOCMOST_MAX_DOWNLOAD_BYTES: int = 10_485_760
    DOCMOST_CONTRACT_VERSION: str = "0.98.2"

    DOCMOST_GATEWAY_URL: AnyHttpUrl = "http://127.0.0.1:8765"
    DOCMOST_GATEWAY_HOST: str = "127.0.0.1"
    DOCMOST_GATEWAY_PORT: int = 8765
    LOG_LEVEL: str = "INFO"

    @model_validator(mode="after")
    def validate_security(self) -> Settings:
        if not self.DOCMOST_SERVICE_PASSWORD.get_secret_value():
            raise ValueError("DOCMOST_SERVICE_PASSWORD must not be empty")
        token = self.GATEWAY_API_TOKEN.get_secret_value()
        if len(token) < 32:
            raise ValueError("GATEWAY_API_TOKEN must contain at least 32 characters")
        if token == self.DOCMOST_SERVICE_PASSWORD.get_secret_value():
            raise ValueError("GATEWAY_API_TOKEN must differ from the Docmost password")
        return self

    @property
    def docmost_base_url(self) -> str:
        return str(self.DOCMOST_BASE_URL).rstrip("/")

    @property
    def gateway_url(self) -> str:
        return str(self.DOCMOST_GATEWAY_URL).rstrip("/")


class McpSettings(BaseSettings):
    """MCP-only settings: deliberately excludes Docmost credentials."""

    model_config = SettingsConfigDict(
        extra="ignore",
        case_sensitive=True,
    )

    DOCMOST_GATEWAY_URL: AnyHttpUrl = "http://127.0.0.1:8765"
    GATEWAY_API_TOKEN: SecretStr
    DOCMOST_REQUEST_TIMEOUT_SECONDS: float = 30

    @model_validator(mode="after")
    def validate_gateway_token(self) -> McpSettings:
        if len(self.GATEWAY_API_TOKEN.get_secret_value()) < 32:
            raise ValueError("GATEWAY_API_TOKEN must contain at least 32 characters")
        return self

    @property
    def gateway_url(self) -> str:
        return str(self.DOCMOST_GATEWAY_URL).rstrip("/")


class McpHttpSettings(McpSettings):
    """Remote MCP settings with independently revocable client credentials."""

    DOCMOST_MAX_UPLOAD_BYTES: int = Field(default=52_428_800, gt=0)
    MCP_CLIENT_TOKEN_HASHES: TokenHashMap
    MCP_HTTP_HOST: str = "0.0.0.0"
    MCP_HTTP_PORT: int = 8766
    MCP_HTTP_PATH: str = "/mcp"
    MCP_MAX_AUTHORIZATION_HEADER_BYTES: int = 4096
    LOG_LEVEL: str = "INFO"

    @field_validator("MCP_HTTP_PATH")
    @classmethod
    def validate_http_path(cls, value: str) -> str:
        if not value.startswith("/") or value == "/":
            raise ValueError("MCP_HTTP_PATH must start with '/' and must not be root")
        return value.rstrip("/")

    @model_validator(mode="after")
    def validate_mcp_client_tokens(self) -> McpHttpSettings:
        if not self.MCP_CLIENT_TOKEN_HASHES:
            raise ValueError("MCP_CLIENT_TOKEN_HASHES must contain at least one client")
        for client_id, token_hash in self.MCP_CLIENT_TOKEN_HASHES.items():
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", client_id):
                raise ValueError(f"Invalid MCP client id: {client_id!r}")
            if not re.fullmatch(r"[0-9a-f]{64}", token_hash):
                raise ValueError(f"Invalid SHA-256 token hash for MCP client {client_id!r}")
        hashes = list(self.MCP_CLIENT_TOKEN_HASHES.values())
        if len(hashes) != len(set(hashes)):
            raise ValueError("MCP client token hashes must be unique")
        gateway_hash = hashlib.sha256(
            self.GATEWAY_API_TOKEN.get_secret_value().encode("utf-8")
        ).hexdigest()
        if gateway_hash in self.MCP_CLIENT_TOKEN_HASHES.values():
            raise ValueError("MCP client tokens must differ from GATEWAY_API_TOKEN")
        if self.MCP_MAX_AUTHORIZATION_HEADER_BYTES < 64:
            raise ValueError("MCP_MAX_AUTHORIZATION_HEADER_BYTES must be at least 64")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


@lru_cache
def get_mcp_settings() -> McpSettings:
    return McpSettings()  # type: ignore[call-arg]


@lru_cache
def get_mcp_http_settings() -> McpHttpSettings:
    return McpHttpSettings()  # type: ignore[call-arg]
