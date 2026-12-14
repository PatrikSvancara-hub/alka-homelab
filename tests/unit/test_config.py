# Unit tests for application settings and environment overrides.
from secrets import token_urlsafe

import pytest
from pydantic import ValidationError

from src.core.config import Settings


def _s(**kwargs) -> Settings:
    """Create a Settings instance with constructor overrides (highest priority)."""
    return Settings(**kwargs)


def test_database_url_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unconfigured process must not fall back to a known PostgreSQL account."""
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(ValidationError, match=r"database_url\s+Field required") as error:
        Settings(_env_file=None)

    assert "input_value=" not in str(error.value)


@pytest.mark.parametrize("value", ["", " \t "])
def test_database_url_rejects_blank_values(value: str) -> None:
    """A blank environment value is also missing configuration."""
    with pytest.raises(ValidationError, match="DATABASE_URL must not be blank"):
        _s(database_url=value)


@pytest.mark.parametrize(
    "url",
    ["sqlite+aiosqlite:///:memory:", "postgresql+asyncpg://postgres:5432/custom_db"],
)
def test_database_url_keeps_explicit_values(url: str) -> None:
    """Keep local SQLite support and the caller's PostgreSQL database name."""
    assert _s(database_url=url).database_url == url


def test_debug_override():
    s = _s(debug=True)
    assert s.debug is True


def test_cors_origins_is_list():
    s = _s()
    assert isinstance(s.cors_origins, list)


def test_cors_origins_override_list():
    s = _s(cors_origins=["http://a.com", "http://b.com"])
    assert len(s.cors_origins) == 2
    assert "http://a.com" in s.cors_origins


def test_cors_origins_rejects_wildcard():
    """'*' + allow_credentials=True is forbidden by the CORS spec.
    Settings must fail loud at startup instead of silently accepting."""
    with pytest.raises(ValidationError, match="may not contain"):
        _s(cors_origins=["*"])
    with pytest.raises(ValidationError, match="may not contain"):
        _s(cors_origins=["http://a.com", "*"])


def test_cors_origins_rejects_empty():
    """After trimming whitespace/empty entries, the list must not be empty."""
    with pytest.raises(ValidationError, match="empty list"):
        _s(cors_origins=[""])
    with pytest.raises(ValidationError, match="empty list"):
        _s(cors_origins=["   "])


def test_secret_key_rejects_documentation_default():
    """Startup must reject the built-in default and the former example value."""
    for placeholder in ("changeme-replace-in-production", "changeme-replace-with-64-random-chars"):
        with pytest.raises(ValidationError, match="documentation default"):
            _s(secret_key=placeholder)


def test_secret_key_rejects_short_value():
    """JWTs signed with <32-char keys are within practical reverse-search
    range. The validator enforces the minimum entropy floor."""
    for value in ("", "short", "x" * 31):
        with pytest.raises(ValidationError, match="too short"):
            _s(secret_key=value)


def test_secret_key_accepts_strong_value():
    """A 32+ char non-default secret loads cleanly."""
    s = _s(secret_key="x" * 32)
    assert s.secret_key == "x" * 32
    s = _s(secret_key="x" * 64)
    assert len(s.secret_key) == 64
    generated = token_urlsafe(40)
    assert _s(secret_key=generated).secret_key == generated


def test_rate_limit_bypass_env_override(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_BYPASS", "cli-local, n8n-batch")
    s = Settings()
    assert s.rate_limit_bypass == ["cli-local", "n8n-batch"]


def test_cli_api_key_setting_removed():
    """cli_api_key was dropped from Settings in the OWU api_key unification
    refactor — every Alka surface now validates Bearer tokens against
    OWU's api_key Postgres table. Hard-fail if the field resurrects so
    a stray re-introduction can't silently bring back the static-key
    auth path."""
    s = _s()
    assert not hasattr(s, "cli_api_key"), (
        "Settings.cli_api_key was reintroduced. The auth gates use "
        "OwuTokenValidator now; static-key auth would bypass the OWU "
        "permission model."
    )
