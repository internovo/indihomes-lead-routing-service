"""
Centralized configuration for the Lead Routing Service (Phase 3).
Everything is read from environment variables (see .env.example), same
convention as Indiihomes-chatbot-phase2/config.py - secrets never live
in code.
"""
from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # --- Auth between the chatbot backends and this service ---
    lead_routing_shared_secret: str = ""

    # --- Where project -> salesperson comes from ---
    # IndiHomes' Cosmos DB is shut down (Dec 2026) and its projects now
    # live in propOG. propog: GET {PROPOG_COMPAT_URL}/project-sales-persons
    # (app/services/propog_projects.py). cosmos: the original direct query
    # (cosmos_projects.py). Default cosmos so a deploy changes nothing until
    # the env var is flipped; see claude.md "Cutover".
    project_source: Literal["propog", "cosmos"] = "cosmos"
    # e.g. http://172.16.0.4:3001/compat/indihomes/api/v1 (no trailing slash needed)
    propog_compat_url: str = ""
    # propOG's INDIHOMES_COMPAT_TOKEN.
    propog_compat_token: str = ""
    propog_compat_timeout_seconds: float = 10.0

    # --- Cosmos DB ---
    cosmos_endpoint: str = ""
    cosmos_key: str = ""
    # Alternative to endpoint+key: a full connection string copied via the
    # single "Copy" button next to Primary/Secondary Connection String in
    # the Portal's Keys blade. Preferred over cosmos_key when set - see
    # _build_cosmos_client() in this module's docstring note below and
    # scripts/inspect_cosmos_document.py. Exists because the bare-key
    # copy field in the Portal (a masked/dotted input) has repeatedly
    # proven easy to under- or over-select manually; the connection
    # string's copy button copies exactly one self-contained value with
    # no ambiguity about where it starts/ends.
    cosmos_connection_string: str = ""
    cosmos_database: str = "indihomes-db"
    cosmos_properties_container: str = "properties"

    # Field-name knobs (see README "Field-name assumptions") - change
    # here, no code change needed, once verified against a live
    # document. Every one of these is validated against an identifier
    # allowlist (see app/utils/field_validation.py) before it is ever
    # interpolated into a Cosmos SQL query - see cosmos_projects.py.
    cosmos_project_code_field: str = "projectName"
    cosmos_salesperson_name_field: str = "salesPerson"
    cosmos_salesperson_phone_field: str = "salesPersonNumber"
    # Primary property-name field shown in the WhatsApp message. Falls
    # back to buildingName then the project code field itself if this
    # specific document has it blank - see cosmos_projects.py's
    # _pick_property_name().
    cosmos_property_name_field: str = "displayName"

    # Authoritative idempotency + audit store (see
    # app/repositories/routing_log.py). Required in production - a
    # blank value here means the service falls back to a local JSON
    # file that is NOT safe across multiple replicas or ephemeral
    # hosting; that fallback exists only for local development and
    # tests. See README "Multi-instance / idempotency behavior".
    cosmos_log_container: str = ""

    # --- WATI ---
    wati_api_endpoint: str = ""   # e.g. live-mt-server.wati.io/12345 (no scheme, no trailing slash)
    wati_api_key: str = ""        # full "Bearer ..." string
    wati_template_name: str = "salesperson_lead_notification"
    wati_request_timeout_seconds: int = 15
    # Same safety convention as Indihomes-chatbot-V1/crm_service.py's
    # CRM_DRY_RUN: defaults true so a fresh deploy can never spam a
    # real salesperson before someone deliberately flips this.
    wati_dry_run: bool = True

    # --- Misc ---
    port: int = 8080
    log_level: str = "INFO"
    environment: str = "development"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Secrets/keys are extremely sensitive to a stray trailing newline or
    # space from a copy-paste out of a browser/portal - Cosmos's HMAC key
    # signing in particular fails with a generic "Unauthorized / wrong
    # key" error that gives no hint the key itself has invisible
    # whitespace on it (this bit a real deployment - see
    # scripts/inspect_cosmos_document.py's key-shape diagnostic, added
    # for the same reason). Stripping here fixes it everywhere at once:
    # this settings object is the single source every part of the
    # service reads these values from.
    @field_validator("cosmos_key", "cosmos_connection_string", "wati_api_key", "lead_routing_shared_secret", "propog_compat_token", mode="before")
    @classmethod
    def _strip_secret_whitespace(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("project_source", mode="before")
    @classmethod
    def _normalise_project_source(cls, v):
        return v.strip().lower() if isinstance(v, str) else v


@lru_cache
def get_settings() -> Settings:
    """Settings are cached so we only parse the environment once."""
    return Settings()
