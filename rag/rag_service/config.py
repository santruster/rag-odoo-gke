"""Runtime settings, read from environment variables (no hardcoded paths, hosts or secrets)."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env_list(name: str) -> list[str]:
    raw = os.environ.get(name, "")
    return [item.strip().rstrip("/") for item in raw.split(",") if item.strip()]


@dataclass(frozen=True)
class Settings:
    # Where corpus, indexes and versions live: file:///... locally, gs://... in GCP.
    artifacts_uri: str
    # Static list of Ollama base URLs (local dev). When empty, OLLAMA_SERVICE is resolved by DNS.
    ollama_urls: list[str]
    # Headless Service name of the Ollama StatefulSet: one A record per ready pod.
    ollama_service: str
    ollama_port: int
    dns_refresh_seconds: float
    chat_timeout_seconds: float
    embed_timeout_seconds: float
    database_url: str
    active_version_poll_seconds: float
    retry_after_seconds: int
    llm_model: str
    embed_model: str
    docs_base: str
    port: int


def load_settings() -> Settings:
    env = os.environ.get
    return Settings(
        artifacts_uri=env("ARTIFACTS_URI", "file:///tmp/rag-artifacts").rstrip("/"),
        ollama_urls=_env_list("OLLAMA_URLS"),
        ollama_service=env("OLLAMA_SERVICE", "ollama"),
        ollama_port=int(env("OLLAMA_PORT", "8080")),
        dns_refresh_seconds=float(env("OLLAMA_DNS_REFRESH_SECONDS", "15")),
        chat_timeout_seconds=float(env("OLLAMA_CHAT_TIMEOUT_SECONDS", "300")),
        embed_timeout_seconds=float(env("OLLAMA_EMBED_TIMEOUT_SECONDS", "120")),
        database_url=env("DATABASE_URL", ""),
        active_version_poll_seconds=float(env("ACTIVE_VERSION_POLL_SECONDS", "10")),
        retry_after_seconds=int(env("RETRY_AFTER_SECONDS", "30")),
        llm_model=env("LLM_MODEL", "qwen2.5:3b"),
        embed_model=env("EMBED_MODEL", "bge-m3"),
        docs_base=env("ODOO_DOCS_BASE", "https://www.odoo.com/documentation/18.0/es_419/"),
        port=int(env("PORT", "8080")),
    )
