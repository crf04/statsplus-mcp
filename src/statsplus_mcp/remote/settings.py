"""Remote-server configuration: environment variables, one place.

Distinct from `api.Settings` (the `/api` client's own settings, unchanged by
this work): this covers the OAuth/Firebase/Postgres configuration the local
stdio server never needed.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from statsplus_mcp.api import ConfigurationError
from statsplus_mcp.envutil import flag as _flag
from statsplus_mcp.envutil import required as _env_required
from statsplus_mcp.remote.crypto import ENV_VAR as ENCRYPTION_KEY_ENV_VAR
from statsplus_mcp.remote.crypto import load_encryption_key

WEB_ORIGINS = ("https://courtai.app", "https://www.courtai.app", "https://staging.courtai.app")


def _required(name: str) -> str:
    return _env_required(name, ConfigurationError)


def _origins(value: str) -> tuple[str, ...]:
    return tuple(url.strip() for url in value.split(",") if url.strip())


@dataclass(frozen=True)
class RemoteSettings:
    api_base_url: str
    firebase_api_key: str
    firebase_project_id: str
    database_url: str
    encryption_key: bytes
    issuer_url: str  # the MCP's own public HTTPS URL, e.g. https://mcp.courtai.app
    send_date_to: bool = False
    sheet_filters: bool = False
    # Earlier public URLs of this same server (e.g. its Railway address before it moved to
    # mcp.courtai.app on 2026-10-17). Connectors added from one keep sending it as their
    # resource indicator, and grants made there are stored with it; both count as this server.
    legacy_issuer_urls: tuple[str, ...] = ()
    # The web app origins the Report Builder routes admit (crf04/statsplus#382): production (courtai.app
    # redirects to www) and staging, unless STATSPLUS_WEB_ORIGINS lists others (e.g. a local frontend).
    web_origins: tuple[str, ...] = WEB_ORIGINS

    @property
    def resource_url(self) -> str:
        return f"{self.issuer_url.rstrip('/')}/mcp"

    @property
    def legacy_resource_urls(self) -> tuple[str, ...]:
        return tuple(f"{url.rstrip('/')}/mcp" for url in self.legacy_issuer_urls)

    @classmethod
    def from_env(cls) -> RemoteSettings:
        return cls(
            api_base_url=_required("STATSPLUS_API_BASE_URL"),
            firebase_api_key=_required("STATSPLUS_FIREBASE_API_KEY"),
            firebase_project_id=_required("STATSPLUS_FIREBASE_PROJECT_ID"),
            database_url=_required("DATABASE_URL"),
            encryption_key=load_encryption_key(),
            issuer_url=_required("STATSPLUS_ISSUER_URL"),
            legacy_issuer_urls=_origins(os.environ.get("STATSPLUS_LEGACY_ISSUER_URLS", "")),
            web_origins=_origins(os.environ.get("STATSPLUS_WEB_ORIGINS", "")) or WEB_ORIGINS,
            send_date_to=_flag("STATSPLUS_GAME_LOGS_DATE_TO"),
            sheet_filters=_flag("STATSPLUS_SHEET_FILTERS"),
        )


__all__ = ["ENCRYPTION_KEY_ENV_VAR", "RemoteSettings"]
