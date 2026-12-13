"""The platform's shared sign-in as this service reads it: settings, cookie verification and the origin rule."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from atliq.agents import Principal, PrincipalSigner
from fastapi import Request

from atliq_rag.config import Settings, SettingsError, normalize_base_path
from atliq_rag.core.errors import Forbidden
from atliq_rag.core.platform import COOKIE, ISSUER, check_cookie_origin, cookie_api_key, verify_cookie

KEY = b"k" * 32
OTHER_KEY = b"o" * 32


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def settings_with(**env: str) -> Settings:
    return Settings.from_env({"PLATFORM_SESSION_KEY": b64(KEY), **env})


def token(
    key: bytes = KEY, issuer: str = ISSUER, ttl_s: int = 43200, now: float | None = None, user: str = "ada"
) -> str:
    signer = PrincipalSigner(key, ttl_s=ttl_s, issuer=issuer, now=(lambda: now) if now is not None else None)
    return signer.sign(Principal(id=user, roles=["ops", "finance_lead"]), run_id="platform", agent="platform")


def request(method: str = "POST", **headers: str) -> Request:
    raw = [(k.lower().replace("_", "-").encode(), v.encode()) for k, v in headers.items()]
    scope: dict[str, Any] = {
        "type": "http",
        "method": method,
        "path": "/v1/collections",
        "headers": raw,
        "query_string": b"",
    }
    return Request(scope)


# -------------------------------------------------------------------------------------------- settings


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("", ""), ("  ", ""), ("/rag", "/rag"), ("/rag/", "/rag"), ("/a/b", "/a/b")],
)
def test_base_path_is_normalised(raw: str, expected: str) -> None:
    assert normalize_base_path(raw) == expected


def test_a_lone_slash_means_no_base_path() -> None:
    assert normalize_base_path("/") == ""


@pytest.mark.parametrize("raw", ["rag", "//x", "/a b", "/a?b", "http://x/y", "/../x", "/./x"])
def test_a_malformed_base_path_stops_the_service(raw: str) -> None:
    with pytest.raises(SettingsError):
        normalize_base_path(raw)


def test_settings_urls_and_defaults() -> None:
    alone = Settings.from_env({})
    assert alone.base_path == "" and alone.platform_url == "" and alone.platform_session_key == b""
    assert alone.url("/ui/pipelines") == "/ui/pipelines" and alone.cookie_path == "/"
    behind = Settings.from_env({"BASE_PATH": "/rag/", "PLATFORM_URL": "http://localhost:8700/"})
    assert behind.url("/ui/pipelines") == "/rag/ui/pipelines" and behind.cookie_path == "/rag"
    assert behind.platform_link("/builder/tools") == "http://localhost:8700/builder/tools"
    assert Settings.from_env({"PLATFORM_URL": "/"}).platform_link("/builder/") == "/builder/"


def test_the_session_key_must_be_base64_of_at_least_32_bytes() -> None:
    assert Settings.from_env({"PLATFORM_SESSION_KEY": b64(KEY)}).platform_session_key == KEY
    url_safe = base64.urlsafe_b64encode(bytes(range(40))).decode()
    assert Settings.from_env({"PLATFORM_SESSION_KEY": url_safe}).platform_session_key == bytes(range(40))
    with pytest.raises(SettingsError):
        Settings.from_env({"PLATFORM_SESSION_KEY": b64(b"short")})
    with pytest.raises(SettingsError):
        Settings.from_env({"PLATFORM_SESSION_KEY": "not base64 !!"})
    assert "PLATFORM_SESSION_KEY" not in repr(settings_with())


# -------------------------------------------------------------------------------------------- the cookie


def test_a_valid_platform_cookie_gives_the_principal() -> None:
    principal = verify_cookie(settings_with(), token())
    assert principal is not None and principal.id == "ada" and principal.roles == ("ops", "finance_lead")
    key = cookie_api_key(principal)
    assert key.role == "admin" and key.has_all_pipelines and key.name == "platform:ada"


def test_nothing_is_accepted_without_the_shared_key() -> None:
    assert verify_cookie(Settings.from_env({}), token()) is None
    assert verify_cookie(settings_with(), None) is None
    assert verify_cookie(settings_with(), "") is None


def test_a_forged_cookie_is_rejected() -> None:
    good = token()
    head, body, sig = good.split(".")
    tampered_body = (
        base64.urlsafe_b64encode(base64.urlsafe_b64decode(body + "==").replace(b'"ada"', b'"eve"'))
        .decode()
        .rstrip("=")
    )
    assert verify_cookie(settings_with(), f"{head}.{tampered_body}.{sig}") is None
    assert verify_cookie(settings_with(), f"{head}.{body}.{sig[:-2]}AA") is None
    assert verify_cookie(settings_with(), "garbage") is None
    assert verify_cookie(settings_with(), "a.b.c") is None
    assert verify_cookie(settings_with(), good + ".extra") is None


def test_an_unsigned_token_is_rejected() -> None:
    header = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').decode().rstrip("=")
    body = token().split(".")[1]
    assert verify_cookie(settings_with(), f"{header}.{body}.") is None


def test_an_expired_cookie_is_rejected() -> None:
    old = token(now=1_000_000.0)  # issued long ago: well past its twelve hours
    assert verify_cookie(settings_with(), old) is None
    assert verify_cookie(settings_with(), token(ttl_s=1, now=1_000_000.0)) is None


def test_a_cookie_older_than_twelve_hours_is_rejected_even_with_a_long_expiry() -> None:
    import time

    stale = token(ttl_s=10 * 86400, now=time.time() - 13 * 3600)
    assert verify_cookie(settings_with(), stale) is None


def test_the_wrong_issuer_and_the_wrong_key_are_rejected() -> None:
    assert verify_cookie(settings_with(), token(issuer="atliq")) is None
    assert verify_cookie(settings_with(), token(issuer="somebody-else")) is None
    assert verify_cookie(settings_with(), token(key=OTHER_KEY)) is None


def test_the_cookie_name_is_the_platforms() -> None:
    assert COOKIE == "atliq_session"


# -------------------------------------------------------------------------------------------- origin rule


def refused(req: Request, settings: Settings | None = None) -> bool:
    try:
        check_cookie_origin(req, settings or settings_with())
    except Forbidden:
        return True
    return False


def test_reads_never_need_the_header() -> None:
    assert not refused(request("GET"))
    assert not refused(request("HEAD", origin="https://evil.example"))


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_a_state_changing_request_needs_proof_of_origin(method: str) -> None:
    assert refused(request(method, host="app.example"))  # no header, no Origin
    assert not refused(request(method, host="app.example", x_requested_by="atliq-console"))
    assert not refused(request(method, host="app.example", origin="https://app.example"))


def test_a_foreign_origin_is_refused_even_with_the_header() -> None:
    assert refused(request(host="app.example", origin="https://evil.example", x_requested_by="x"))
    assert refused(request(host="app.example", origin="null"))
    assert refused(request(host="app.example", origin="https://app.example:9999"))


def test_an_empty_header_is_no_proof() -> None:
    assert refused(request(host="app.example", x_requested_by="  "))


def test_the_forwarded_host_counts_only_behind_the_gateway() -> None:
    behind = settings_with(BASE_PATH="/rag")
    req = request(host="rag:8701", origin="https://platform.example", x_forwarded_host="platform.example")
    assert not refused(req, behind)
    assert refused(req, settings_with())  # standalone: a forwarded host is not trusted
