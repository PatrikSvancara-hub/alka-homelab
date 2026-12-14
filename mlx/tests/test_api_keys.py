# =============================================================================
# mlx/tests/test_api_keys.py
#
# Admission authentication: the accept/reject matrix, the uniform external
# 401, fail-closed store behavior, dependency-before-admission ordering and
# credential stripping at the backend boundary.
# =============================================================================

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from install_helper import attest_model_dir
from mlx_gateway.api_keys import ApiKeyAuthenticator
from mlx_gateway.app import create_app
from mlx_gateway.config import ApiKeysConfig, Config, Model
from mlx_gateway.exceptions import GatewayError
from mlx_gateway.key_store import KeyRecord, KeyStore, StoreUnavailable, hash_secret

ADMIN_BEARER = "admin-bearer-value"
ADMIN_HEADER_VALUE = "admin-header-value"
USER_BEARER = "mlx-usserbearertokenvalue"
USER_HEADER_NAME = "X-Alka-K-7f3a91c2"
USER_HEADER_VALUE = "usserheadervaluesecret"

CREATED = "2026-10-25T20:00:00Z"


def record(
    key_id: str,
    *,
    admin: bool = False,
    require_both: bool = False,
    bearer: str,
    header_name: str,
    header_value: str,
    expires_at: str | None = None,
    revoked: bool = False,
) -> KeyRecord:
    return KeyRecord(
        id=key_id,
        label=key_id,
        admin=admin,
        require_both=require_both,
        created=CREATED,
        expires_at=expires_at,
        revoked=revoked,
        bearer_sha256=hash_secret(bearer),
        header_name=header_name,
        header_value_sha256=hash_secret(header_value),
    )


def base_records() -> list[KeyRecord]:
    return [
        record(
            "admin",
            admin=True,
            require_both=True,
            bearer=ADMIN_BEARER,
            header_name="X-Alka-Mlx",
            header_value=ADMIN_HEADER_VALUE,
        ),
        record(
            "kuser",
            bearer=USER_BEARER,
            header_name=USER_HEADER_NAME,
            header_value=USER_HEADER_VALUE,
        ),
        record(
            "kexpired",
            bearer="expiredbearertoken",
            header_name="X-Alka-K-000000a1",
            header_value="expiredheadervaluetoo",
            expires_at="2020-01-01T00:00:00Z",
        ),
        record(
            "krevoked",
            bearer="revokedbearertoken!",
            header_name="X-Alka-K-000000a2",
            header_value="revokedheadervaluetoo",
            revoked=True,
        ),
    ]


@pytest.fixture
def store_path(tmp_path: Path) -> Path:
    path = tmp_path / "keys.json"
    KeyStore(path).mutate(lambda _records: base_records())
    return path


def test_rejected_mutation_leaves_store_bytes_untouched(store_path: Path) -> None:
    # Blocking finding #129 (BATR3): a mutate() that produced a record the
    # reader rejects (empty label) used to WRITE the corrupt document anyway,
    # bricking the store for every later read. A rejected mutation must fail
    # with the original bytes still on disk.
    before = store_path.read_bytes()
    broken = KeyRecord(
        id="kuser",
        label="",
        admin=False,
        require_both=True,
        created=CREATED,
        expires_at=None,
        revoked=False,
        bearer_sha256=hash_secret(USER_BEARER),
        header_name=USER_HEADER_NAME,
        header_value_sha256=hash_secret(USER_HEADER_VALUE),
    )

    def corrupt(records: list[KeyRecord]) -> list[KeyRecord]:
        return [broken if rec.id == "kuser" else rec for rec in records]

    with pytest.raises(StoreUnavailable):
        KeyStore(store_path).mutate(corrupt)

    assert store_path.read_bytes() == before
    # The store must stay readable and unchanged in content.
    records = KeyStore(store_path).read()
    assert [rec.label for rec in records if rec.id == "kuser"] == ["kuser"]


def auth(store_path: Path) -> ApiKeyAuthenticator:
    return ApiKeyAuthenticator(store_path)


def headers(**extra: str) -> dict[str, str]:
    return {"host": "gateway", **extra}


def bearer_header(value: str) -> dict[str, str]:
    return {"authorization": f"Bearer {value}"}


def expect_reject(authenticator: ApiKeyAuthenticator, request_headers: dict[str, str]) -> None:
    with pytest.raises(GatewayError) as excinfo:
        authenticator.authenticate(headers(**request_headers))

    assert excinfo.value.status == 401
    assert excinfo.value.code == "KEY_INVALID"
    assert excinfo.value.message == "Invalid API key"


def test_admin_requires_both_values(store_path: Path) -> None:
    authenticator = auth(store_path)
    both = {"authorization": f"Bearer {ADMIN_BEARER}", "X-Alka-Mlx": ADMIN_HEADER_VALUE}

    assert authenticator.authenticate(headers(**both)).record.id == "admin"

    expect_reject(authenticator, bearer_header(ADMIN_BEARER))
    expect_reject(authenticator, {"X-Alka-Mlx": ADMIN_HEADER_VALUE})
    expect_reject(authenticator, {"authorization": f"Bearer {ADMIN_BEARER}", "X-Alka-Mlx": "wrong"})
    expect_reject(authenticator, headers())


def test_user_key_can_require_both(tmp_path: Path) -> None:
    """A non-admin record flagged require_both (the CLI default) requires
    both the Bearer token and the header pair; either alone gets 401."""
    strict = record(
        "kstrict",
        require_both=True,
        bearer="strictbearertoken",
        header_name="X-K-00c0ffee",
        header_value="strictheadervalueto0",
    )
    path = tmp_path / "keys.json"
    KeyStore(path).mutate(lambda _records: [strict])
    authenticator = auth(path)

    both = {
        "authorization": "Bearer strictbearertoken",
        "X-K-00c0ffee": "strictheadervalueto0",
    }
    assert authenticator.authenticate(headers(**both)).record.id == "kstrict"

    expect_reject(authenticator, bearer_header("strictbearertoken"))
    expect_reject(authenticator, {"X-K-00c0ffee": "strictheadervalueto0"})
    expect_reject(
        authenticator,
        {"authorization": "Bearer strictbearertoken", "X-K-00c0ffee": "wrong!"},
    )


def test_strict_record_expired_or_revoked_rejects_full_pair(tmp_path: Path) -> None:
    """Both values of a strict record are worthless once the record is
    expired or revoked — full-pair requests still 401."""
    expired = record(
        "kstrictx",
        require_both=True,
        bearer="strictxbearer!",
        header_name="X-K-0a0b0c0d",
        header_value="strictxheader!!",
        expires_at="2020-01-01T00:00:00Z",
    )
    revoked = record(
        "kstrictr",
        require_both=True,
        bearer="strictrbearer!",
        header_name="X-K-1a1b1c1d",
        header_value="strictrheader!",
        revoked=True,
    )
    path = tmp_path / "keys.json"
    KeyStore(path).mutate(lambda _records: [expired, revoked])
    authenticator = auth(path)

    expect_reject(
        authenticator,
        {"authorization": "Bearer strictxbearer!", "X-K-0a0b0c0d": "strictxheader!!"},
    )
    expect_reject(
        authenticator,
        {"authorization": "Bearer strictrbearer!", "X-K-1a1b1c1d": "strictrheader!"},
    )


def test_strict_and_loose_records_never_pair_across(tmp_path: Path) -> None:
    """Bearer of a strict record + header of a DIFFERENT record authenticates
    only the loose record itself (never the strict one), and the strict
    record's header name is still stripped as a generated credential."""
    strict = record(
        "kstrict1",
        require_both=True,
        bearer="crossstrictbearer",
        header_name="X-K-1111aaaa",
        header_value="crossstrictheader",
    )
    loose = record(
        "kloose1",
        bearer="crossloosebearer!",
        header_name="X-K-2222bbbb",
        header_value="crosslooseheader!",
    )
    path = tmp_path / "keys.json"
    KeyStore(path).mutate(lambda _records: [strict, loose])
    authenticator = auth(path)

    result = authenticator.authenticate(
        headers(
            **{
                "authorization": "Bearer crossstrictbearer",
                "X-K-1111aaaa": "wrong-decoy-value!",
                "X-K-2222bbbb": "crosslooseheader!",
            }
        )
    )
    assert result.record.id == "kloose1"
    assert "x-k-2222bbbb" in result.strip_header_names  # own matched name
    assert "x-k-1111aaaa" in result.strip_header_names  # decoy generated name

    expect_reject(authenticator, {"X-K-1111aaaa": "crossstrictheader"})


def test_admin_accepts_legacy_short_header_value(store_path: Path) -> None:
    legacy_header = "legacy7"
    KeyStore(store_path).mutate(
        lambda _records: [
            record(
                "admin",
                admin=True,
                require_both=True,
                bearer=ADMIN_BEARER,
                header_name="X-Alka-Mlx",
                header_value=legacy_header,
            )
        ]
    )

    result = auth(store_path).authenticate(
        headers(authorization=f"Bearer {ADMIN_BEARER}", **{"X-Alka-Mlx": legacy_header})
    )

    assert result.record.id == "admin"


def test_user_key_accepts_bearer_or_header_pair(store_path: Path) -> None:
    authenticator = auth(store_path)

    assert authenticator.authenticate(headers(**bearer_header(USER_BEARER))).record.id == "kuser"
    assert authenticator.authenticate(
        headers(**{USER_HEADER_NAME: USER_HEADER_VALUE})
    ).record.id == ("kuser")

    both = {**bearer_header(USER_BEARER), USER_HEADER_NAME: USER_HEADER_VALUE}
    result = authenticator.authenticate(headers(**both))

    assert result.record.id == "kuser"
    assert USER_HEADER_NAME.lower() in result.strip_header_names


def test_user_key_rejects_bad_expired_and_revoked(store_path: Path) -> None:
    authenticator = auth(store_path)

    expect_reject(authenticator, bearer_header("wrongbearertoken!!"))
    expect_reject(authenticator, {USER_HEADER_NAME: "wrongheadervalue!!"})
    expect_reject(authenticator, bearer_header("expiredbearertoken"))
    expect_reject(authenticator, {"X-Alka-K-000000a1": "expiredheadervaluetoo"})
    expect_reject(authenticator, bearer_header("revokedbearertoken!"))
    expect_reject(authenticator, {"X-Alka-K-000000a2": "revokedheadervaluetoo"})


def test_reasons_are_internal_only_tokens(store_path: Path, caplog) -> None:
    authenticator = auth(store_path)

    with caplog.at_level("WARNING", logger="mlx.gateway.auth"):
        expect_reject(authenticator, headers())
        expect_reject(authenticator, bearer_header("wrongbearertoken!!"))
        expect_reject(authenticator, bearer_header(ADMIN_BEARER))
        expect_reject(authenticator, bearer_header("expiredbearertoken"))
        expect_reject(authenticator, bearer_header("revokedbearertoken!"))

    logged = caplog.text
    assert "reason=missing" in logged
    assert "reason=unknown" in logged
    assert "reason=partial_pair" in logged
    assert "reason=expired" in logged
    assert "reason=revoked" in logged

    for secret in (ADMIN_BEARER, USER_BEARER, "wrongbearertoken!!"):
        assert secret not in logged


def test_missing_store_fails_closed(tmp_path: Path) -> None:
    authenticator = auth(tmp_path / "absent.json")

    expect_reject(authenticator, bearer_header(USER_BEARER))


def test_malformed_credentials_never_hash(
    store_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Syntax-invalid credentials must short-circuit BEFORE any hashing
    # (per-request cost cap); well-formed-but-unknown secrets ARE hashed and
    # compared. The two classes are separated at the hash seam, not just by
    # the 401 outcome.
    import mlx_gateway.api_keys as api_keys_module

    authenticator = auth(store_path)
    hashed: list[str] = []
    real_hash = api_keys_module.hash_secret

    def spy(value: str) -> str:
        hashed.append(value)
        return real_hash(value)

    monkeypatch.setattr(api_keys_module, "hash_secret", spy)

    for malformed in (
        {"authorization": "Bearer short"},  # under _MIN_BEARER_LENGTH
        {"authorization": "Basic dXNlcjpwYXNz"},  # wrong scheme
        {"authorization": "Bearer nekde-ä"},  # non-printable-ASCII token
        {USER_HEADER_NAME: "non-ascii-hodnota-ä"},  # header secret non-ASCII
    ):
        expect_reject(authenticator, malformed)

    assert hashed == []  # nothing malformed ever reached the hash function

    # Well-formed but unknown secrets DO reach hashing (that is how they are
    # compared and rejected as unknown):
    hashed.clear()
    expect_reject(authenticator, {USER_HEADER_NAME: "x"})
    assert hashed == ["x"]

    hashed.clear()
    expect_reject(authenticator, {"authorization": "Bearer " + "z" * 40})
    assert hashed == ["z" * 40]


def test_header_matching_is_case_insensitive(store_path: Path) -> None:
    authenticator = auth(store_path)

    result = authenticator.authenticate(headers(**{"X-ALKA-K-7F3A91C2": USER_HEADER_VALUE}))

    assert result.record.id == "kuser"


def _strip_names(authenticator: ApiKeyAuthenticator, request_headers: dict[str, str]):
    return authenticator.authenticate(headers(**request_headers)).strip_header_names


def test_strip_covers_matched_and_decoy_generated_names(store_path: Path) -> None:
    authenticator = auth(store_path)

    names = _strip_names(
        authenticator,
        {
            USER_HEADER_NAME: USER_HEADER_VALUE,
            "X-Alka-K-00000000": "decoy-legacy-value",
            "X-K-00000000": "decoy-new-value",
        },
    )

    assert USER_HEADER_NAME.lower() in names
    assert "x-alka-k-00000000" in names  # legacy shape still stripped
    assert "x-k-00000000" in names  # current unbranded shape


@pytest.fixture
def base_config(tmp_path: Path) -> Config:
    models = {}

    for alias in ("Qwen_3_8", "Qwen_3_8_Flash_Next"):
        path = tmp_path / alias
        path.mkdir()
        (path / "config.json").write_text("{}")
        attest_model_dir(path, f"org/{alias}", "a" * 40)
        models[alias] = Model(
            alias=alias,
            backend_id=f"org/{alias}",
            path=path,
            hf_id=f"org/{alias}",
            revision="a" * 40,
            context=262144,
        )

    return Config(
        host="127.0.0.1",
        port=1235,
        backend_host="127.0.0.1",
        backend_port=11234,
        backend_binary=tmp_path / "binary",
        model_dir=tmp_path,
        backend_log=tmp_path / "backend.log",
        max_waiting=8,
        queue_timeout_s=5,
        load_timeout_s=5,
        request_timeout_s=5,
        max_body_bytes=1024 * 1024,
        models=models,
    )


def ok_backend(captured: list[dict[str, str]]):
    def backend(request: httpx.Request) -> httpx.Response:
        if request.url.path in ("/v1/load-model", "/v1/unload-model"):
            body = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "model": {
                        "id": body["model"],
                        "loaded": request.url.path == "/v1/load-model",
                    }
                },
            )

        captured.append({name.lower(): value for name, value in request.headers.items()})
        return httpx.Response(200, json={"ok": True})

    return backend


@asynccontextmanager
async def build_app(config: Config):
    captured: list[dict[str, str]] = []
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(ok_backend(captured)),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            yield app, client, captured
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


ADMIN_HEADERS = {"Authorization": f"Bearer {ADMIN_BEARER}", "X-Alka-Mlx": ADMIN_HEADER_VALUE}


@pytest.mark.asyncio
async def test_disabled_gate_keeps_open_behavior(base_config: Config) -> None:

    async with build_app(base_config) as (_app, client, _captured):
        assert (await client.get("/v1/models")).status_code == 200
        assert (await client.post("/v1/chat/completions", json={})).status_code != 401


@pytest.mark.asyncio
async def test_enabled_gate_matrix_on_app(base_config: Config, store_path: Path) -> None:

    config = replace(base_config, api_keys=ApiKeysConfig(enabled=True, store=store_path))

    async with build_app(config) as (_app, client, _captured):
        unauthenticated = await client.get("/v1/models")
        assert unauthenticated.status_code == 401
        assert unauthenticated.headers["www-authenticate"] == "Bearer"
        assert unauthenticated.json()["error"]["code"] == "KEY_INVALID"

        assert (await client.get("/health")).status_code == 200

        assert (await client.get("/v1/models", headers=ADMIN_HEADERS)).status_code == 200
        assert (
            await client.get("/v1/models", headers={"Authorization": f"Bearer {USER_BEARER}"})
        ).status_code == 200
        assert (
            await client.get("/v1/models", headers={USER_HEADER_NAME: USER_HEADER_VALUE})
        ).status_code == 200

        partial_pair = await client.get(
            "/v1/models", headers={"Authorization": f"Bearer {ADMIN_BEARER}"}
        )
        assert partial_pair.status_code == 401
        assert partial_pair.json() == unauthenticated.json()


@pytest.mark.asyncio
async def test_rejected_inference_has_no_side_effects(
    base_config: Config, store_path: Path
) -> None:

    config = replace(base_config, api_keys=ApiKeysConfig(enabled=True, store=store_path))

    async with build_app(config) as (app, client, captured):
        response = await client.post(
            "/v1/chat/completions",
            content=b"{ not even json",
            headers={"Authorization": "Bearer wrongbearertoken!!"},
        )
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "KEY_INVALID"
        assert captured == []
        assert app.state.gateway.health().active_request is False


@pytest.mark.asyncio
async def test_bad_key_gets_401_not_queue_full(base_config: Config, store_path: Path) -> None:
    config = replace(
        base_config,
        max_waiting=0,
        api_keys=ApiKeysConfig(enabled=True, store=store_path),
    )
    started = asyncio.Event()
    finish = asyncio.Event()

    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            started.set()
            yield b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'
            await finish.wait()
            yield b"data: [DONE]\n\n"

    def backend(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/chat/completions":
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, stream=SlowStream()
            )
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": {"id": body["model"], "loaded": request.url.path == "/v1/load-model"},
            },
        )

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            first = asyncio.create_task(
                client.post(
                    "/v1/chat/completions",
                    json={"model": "Qwen_3_8", "messages": [], "stream": True},
                    headers=ADMIN_HEADERS,
                )
            )
            await asyncio.wait_for(started.wait(), 2)

            rejected = await client.post(
                "/v1/chat/completions",
                json={"model": "Qwen_3_8", "messages": []},
                headers={"Authorization": "Bearer wrongbearertoken!!"},
            )
            assert rejected.status_code == 401
            assert rejected.json()["error"]["code"] == "KEY_INVALID"

            finish.set()
            assert (await first).status_code == 200
    finally:
        finish.set()
        await app.state.gateway.close()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_credentials_are_stripped_before_backend(
    base_config: Config, store_path: Path
) -> None:

    config = replace(base_config, api_keys=ApiKeysConfig(enabled=True, store=store_path))

    async with build_app(config) as (_app, client, captured):
        admin = await client.post(
            "/v1/chat/completions",
            json={"model": "Qwen_3_8", "messages": []},
            headers=ADMIN_HEADERS,
        )
        assert admin.status_code == 200

        user = await client.post(
            "/v1/chat/completions",
            json={"model": "Qwen_3_8", "messages": []},
            headers={
                USER_HEADER_NAME: USER_HEADER_VALUE,
                "X-Alka-K-00000000": "decoy-legacy-value",
                "X-K-00000000": "decoy-new-value",
            },
        )
        assert user.status_code == 200

        bearer_only = await client.post(
            "/v1/chat/completions",
            json={"model": "Qwen_3_8", "messages": []},
            headers={"Authorization": f"Bearer {USER_BEARER}"},
        )
        assert bearer_only.status_code == 200

        assert len(captured) == 3

        for seen in captured:
            assert "authorization" not in seen
            assert "x-alka-mlx" not in seen
            assert ADMIN_BEARER not in seen.values()
            assert ADMIN_HEADER_VALUE not in seen.values()
            assert USER_BEARER not in seen.values()
            assert USER_HEADER_VALUE not in seen.values()
            assert "decoy-legacy-value" not in seen.values()
            assert "decoy-new-value" not in seen.values()

        assert USER_HEADER_NAME.lower() not in captured[1]
        assert "x-alka-k-00000000" not in captured[1]
        assert "x-k-00000000" not in captured[1]


@pytest.mark.asyncio
async def test_expiry_after_admission_still_completes_stream(
    base_config: Config, tmp_path: Path
) -> None:
    soon = (datetime.now(UTC) + timedelta(milliseconds=60)).isoformat()
    store_path = tmp_path / "keys-soon.json"
    KeyStore(store_path).mutate(
        lambda _records: [
            record(
                "ksoon",
                bearer=USER_BEARER,
                header_name=USER_HEADER_NAME,
                header_value=USER_HEADER_VALUE,
                expires_at=soon,
            )
        ]
    )
    config = replace(base_config, api_keys=ApiKeysConfig(enabled=True, store=store_path))

    class DelayedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"a"}}]}\n\n'
            await asyncio.sleep(0.09)
            yield b"data: [DONE]\n\n"

    def backend(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/chat/completions":
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, stream=DelayedStream()
            )
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": {"id": body["model"], "loaded": request.url.path == "/v1/load-model"},
            },
        )

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=config.backend_url,
    )
    app = create_app(config, client=backend_client, manage_backend=False)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={"model": "Qwen_3_8", "messages": [], "stream": True},
                headers={"Authorization": f"Bearer {USER_BEARER}"},
            )
            assert response.status_code == 200
            assert b"[DONE]" in response.content
    finally:
        await app.state.gateway.close()
        await backend_client.aclose()


def test_bearer_scheme_is_case_exact(store_path: Path) -> None:
    authenticator = auth(store_path)

    expect_reject(
        authenticator,
        {"authorization": f"bearer {ADMIN_BEARER}", "X-Alka-Mlx": ADMIN_HEADER_VALUE},
    )
    expect_reject(
        authenticator,
        {"authorization": f"BEARER {ADMIN_BEARER}", "X-Alka-Mlx": ADMIN_HEADER_VALUE},
    )
    expect_reject(authenticator, {"authorization": f"bearer {USER_BEARER}"})


@pytest.mark.asyncio
async def test_generated_names_stripped_even_when_gate_disabled(base_config: Config) -> None:
    async with build_app(base_config) as (_app, client, captured):
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "Qwen_3_8", "messages": []},
            headers={USER_HEADER_NAME: USER_HEADER_VALUE},
        )
        assert response.status_code == 200
        assert captured
        assert USER_HEADER_NAME.lower() not in captured[0]
        assert USER_HEADER_VALUE not in captured[0].values()


class _BodyCountingApp:
    """ASGI wrapper counting http.request messages the inner app actually awaits."""

    def __init__(self, app) -> None:
        self.app = app
        self.body_messages = 0

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def counted_receive():
            message = await receive()
            if message["type"] == "http.request":
                self.body_messages += 1
            return message

        await self.app(scope, counted_receive, send)


@pytest.mark.asyncio
async def test_rejected_request_reads_zero_body_bytes(
    base_config: Config,
    store_path: Path,
) -> None:
    config = replace(base_config, api_keys=ApiKeysConfig(enabled=True, store=store_path))
    captured: list[dict[str, str]] = []
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(ok_backend(captured)),
        base_url=config.backend_url,
    )
    counted = _BodyCountingApp(create_app(config, client=backend_client, manage_backend=False))

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=counted),
            base_url="http://gateway",
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={"model": "Qwen_3_8", "messages": [{"role": "user", "content": "x" * 4096}]},
                headers={"Authorization": "Bearer wrongbearertoken!!"},
            )
            assert response.status_code == 401
            assert counted.body_messages == 0
            assert captured == []
    finally:
        await counted.app.state.gateway.close()
        await backend_client.aclose()
