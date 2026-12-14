# FastAPI settings loaded from environment variables and the local .env file.
import json

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings.sources.providers.dotenv import DotEnvSettingsSource
from pydantic_settings.sources.providers.env import EnvSettingsSource

_COMMA_LIST_FIELDS = {
    "cors_origins",
    "rate_limit_bypass",
}


def _decode_comma_list(field_name: str, value: str) -> list[str] | str:
    if field_name in _COMMA_LIST_FIELDS and isinstance(value, str):
        stripped = value.strip()

        if not stripped.startswith("["):
            return [v.strip() for v in stripped.split(",") if v.strip()]

    return json.loads(value)


class _CommaListEnvSource(EnvSettingsSource):
    def decode_complex_value(self, field_name: str, field_info, value: str):
        return _decode_comma_list(field_name, value)


class _CommaListDotEnvSource(DotEnvSettingsSource):
    def decode_complex_value(self, field_name: str, field_info, value: str):
        return _decode_comma_list(field_name, value)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    database_url: str

    secret_key: str = "changeme-replace-in-production"
    algorithm: str = "HS256"

    @field_validator("database_url")
    @classmethod
    def _require_database_url(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("DATABASE_URL must not be blank")

        return value

    @field_validator("secret_key")
    @classmethod
    def _reject_weak_secret(cls, value: str) -> str:
        if value in ("changeme-replace-in-production", "changeme-replace-with-64-random-chars"):
            raise ValueError(
                "SECRET_KEY is still the documentation default. Generate "
                "a strong value (e.g. `python -c 'import secrets; "
                "print(secrets.token_urlsafe(40))'`) and set it in .env."
            )
        if len(value) < 32:
            raise ValueError(
                f"SECRET_KEY is too short ({len(value)} chars). Use at "
                "least 32 chars of high-entropy material — JWTs signed "
                "with shorter keys are practical to forge."
            )
        return value

    openwebui_url: str = "http://open-webui:8080"

    owu_token_negative_cache_ttl_seconds: float = 5.0
    owu_token_negative_cache_max: int = 2048

    alka_trusted_internal_hosts: list[str] = ["open-webui"]

    alka_strict_peer_check: bool = True

    cors_origins: list[str] = ["http://localhost:3000", "http://localhost:8000"]

    @field_validator("cors_origins")
    @classmethod
    def _reject_wildcard_origins(cls, value: list[str]) -> list[str]:
        cleaned = [v.strip() for v in value if v and v.strip()]
        if any(v == "*" for v in cleaned):
            raise ValueError(
                "CORS_ORIGINS may not contain '*' — list exact origins "
                "(scheme + host + port) instead. Wildcard origins are "
                "incompatible with allow_credentials=True and would let "
                "any site read authenticated responses."
            )
        if not cleaned:
            raise ValueError(
                "CORS_ORIGINS resolved to an empty list — set at least one explicit origin."
            )
        return cleaned

    rate_limit_enabled: bool = True
    rate_limit_per_minute: int = 60
    rate_limit_bypass: list[str] = []
    redis_url: str = ""

    debug: bool = False
    log_level: str = "INFO"

    searxng_url: str = "http://searxng:8080"
    searxng_timeout: float = 10.0
    searxng_max_results: int = 12
    searxng_general_news_engines: str = "yandex,duckduckgo,yahoo,startpage"
    searxng_relevance_gate_enabled: bool = True

    web_searxng_proxy_enabled: bool = True
    web_searxng_proxy_url_guard_timeout: float = 3.0
    web_searxng_proxy_url_guard_budget_s: float = 8.0
    web_searxng_proxy_url_guard_cache_ttl_positive_s: float = 600.0
    web_searxng_proxy_url_guard_cache_ttl_negative_s: float = 3600.0
    web_searxng_proxy_url_guard_cache_max_entries: int = 1000
    web_searxng_proxy_result_count_cap: int = 10
    web_searxng_canonical_hosts: str = (
        "python.org,ziglang.org,github.com,hub.docker.com,docs.searxng.org,"
        "shmu.sk,vlada.gov.sk,ndsas.sk,eznamka.sk,openai.com,platform.openai.com"
    )
    web_searxng_cache_ttl_latest_s: int = 120
    web_searxng_strict_tokens: bool = False
    web_searxng_proxy_rate_limit_per_min: int = 60
    mcp_web_search_max_results: int = 10
    mcp_web_search_rate_limit_per_min: int = 150
    mcp_web_search_content_max_pages: int = 2
    mcp_web_search_content_max_chars: int = 3000
    mcp_web_search_content_timeout: float = 5.0
    searxng_cache_ttl_seconds: int = 600

    cli_tasks_enabled: bool = True

    token_estimate_chars_per_token: float = 3.5
    tiktoken_enabled: bool = True
    tiktoken_encoding: str = "o200k_base"
    tiktoken_num_threads: int = 8
    tiktoken_message_overhead: int = 4
    tiktoken_image_tokens: int = 1024

    sse_heartbeat_enabled: bool = True
    sse_heartbeat_interval_seconds: float = 15.0

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,
        init_settings,
        env_settings,
        dotenv_settings,
        file_secret_settings,
    ):
        return (
            init_settings,
            _CommaListEnvSource(
                settings_cls,
                case_sensitive=env_settings.case_sensitive,
                env_prefix=env_settings.env_prefix,
                env_ignore_empty=env_settings.env_ignore_empty,
                env_parse_none_str=env_settings.env_parse_none_str,
            ),
            _CommaListDotEnvSource(
                settings_cls,
                env_file=dotenv_settings.env_file,
                env_file_encoding=dotenv_settings.env_file_encoding,
                case_sensitive=dotenv_settings.case_sensitive,
                env_prefix=dotenv_settings.env_prefix,
                env_ignore_empty=dotenv_settings.env_ignore_empty,
                env_parse_none_str=dotenv_settings.env_parse_none_str,
            ),
            file_secret_settings,
        )


settings = Settings()
