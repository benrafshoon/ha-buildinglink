"""Async API client for BuildingLink package deliveries.

Authenticates against BuildingLink's central OAuth2/OIDC server
(``auth.buildinglink.com``) using the Authorization Code + PKCE flow so that
routine token renewals use ``refresh_token`` rather than re-submitting the
HTML login form. Queries open package deliveries from the regional EventLog
JSON API (``eventlog-us1.buildinglink.com``).

Uses only Python's standard library and ``aiohttp``.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import hashlib
from html.parser import HTMLParser
import json
import logging
import secrets
import time
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlparse
import uuid

import aiohttp

from .const import (
    API_KEY,
    AUTH_HOST,
    AUTHORIZE_URL,
    AUTHORIZED_PROPERTIES_PATH,
    CLIENT_ID,
    EVENTLOG_HOST,
    EVENTLOG_PACKAGES_PATH,
    MAX_REDIRECT_HOPS,
    PROPERTIES_HOST,
    PUSH_APPLICATION_ID,
    PUSH_DEVICE_REGISTRATION_PATH,
    PUSH_HOST,
    REDIRECT_URI,
    REQUEST_TIMEOUT_SECONDS,
    SCOPE,
    TOKEN_EXPIRY_MARGIN_SECONDS,
    TOKEN_URL,
    USER_AGENT,
)

_LOGGER = logging.getLogger(__name__)

_REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_CLOUDFLARE_MARKERS = (
    "checking your browser",
    "just a moment",
    "cf-please-wait",
    "cf_chl_opt",
    "attention required",
)


class BuildingLinkError(Exception):
    """Base exception for BuildingLink API errors."""


class BuildingLinkAuthError(BuildingLinkError):
    """Raised when credentials are invalid or authentication fails."""


class BuildingLinkConnectionError(BuildingLinkError):
    """Raised on transient network, timeout, or upstream server failures."""


class BuildingLinkRateLimitError(BuildingLinkConnectionError):
    """Raised when BuildingLink or Cloudflare responds with HTTP 429."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class PackageItem:
    """Normalized representation of a waiting BuildingLink package."""

    carrier: str | None = None
    location: str | None = None
    comment: str | None = None
    received_utc: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict omitting empty fields."""
        data: dict[str, Any] = {
            "carrier": self.carrier,
            "location": self.location,
            "comment": self.comment,
            "received": self.received_utc,
        }
        return {k: v for k, v in data.items() if v not in (None, "")}


class _LoginFormParser(HTMLParser):
    """Minimal stdlib HTML parser to extract form action and hidden inputs."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_form = False
        self.form_found = False
        self.action: str | None = None
        self.hidden_inputs: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}

        if tag == "form" and not self.form_found:
            self._in_form = True
            self.form_found = True
            self.action = attr_map.get("action", "")
            return

        if (
            tag == "input"
            and self._in_form
            and attr_map.get("type", "").lower() == "hidden"
            and (name := attr_map.get("name", ""))
        ):
            self.hidden_inputs[name] = attr_map.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form" and self._in_form:
            self._in_form = False


def parse_login_form(html: str, page_url: str) -> tuple[str, dict[str, str]]:
    """Parse an HTML login form into (action_url, hidden_fields)."""
    parser = _LoginFormParser()
    parser.feed(html)

    if not parser.form_found:
        raise BuildingLinkAuthError("Login form not found on auth page")

    action_url = urljoin(page_url, parser.action or "")
    _ensure_auth_origin(action_url)
    return action_url, dict(parser.hidden_inputs)


def _ensure_auth_origin(url: str) -> None:
    """Verify URL stays strictly on BuildingLink's auth host before sending credentials."""
    parsed = urlparse(url)
    if f"{parsed.scheme}://{parsed.netloc}".lower() != AUTH_HOST:
        raise BuildingLinkAuthError(f"Unexpected redirect target during login: {parsed.netloc}")


def _pkce_pair() -> tuple[str, str]:
    """Generate a PKCE (code_verifier, S256 code_challenge) pair."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _extract_auth_code(callback_url: str, expected_state: str) -> str:
    """Extract and validate OAuth2 authorization code and state from callback URI."""
    query = parse_qs(urlparse(callback_url).query)
    state = query.get("state", [None])[0]
    if state != expected_state:
        raise BuildingLinkAuthError("OAuth callback state mismatch")
    code = query.get("code", [None])[0]
    if not code:
        raise BuildingLinkAuthError("OAuth callback missing authorization code")
    return code


def _looks_like_cloudflare_challenge(html: str) -> bool:
    """Return True if HTML looks like a Cloudflare interstitial challenge."""
    lowered = html.lower()
    return any(marker in lowered for marker in _CLOUDFLARE_MARKERS)


def _parse_retry_after(header_value: str | None) -> float | None:
    """Parse an HTTP Retry-After header (delta seconds or HTTP-date) into seconds."""
    if not header_value:
        return None
    stripped = header_value.strip()
    if not stripped:
        return None
    try:
        seconds = float(stripped)
        return max(1.0, seconds)
    except ValueError:
        pass
    try:
        retry_dt = parsedate_to_datetime(stripped)
        if retry_dt.tzinfo is None:
            retry_dt = retry_dt.replace(tzinfo=UTC)
        delta = (retry_dt - datetime.now(UTC)).total_seconds()
        return max(1.0, delta)
    except (TypeError, ValueError, OverflowError):
        return None


def _decode_jwt_claims(token: str) -> dict[str, Any]:
    """Decode JWT payload claims without verifying signature (for account/display metadata)."""
    parts = token.split(".")
    if len(parts) < 2:
        return {}
    payload = parts[1]
    padding = "=" * (-len(payload) % 4)
    try:
        decoded = base64.urlsafe_b64decode(payload + padding)
        data = json.loads(decoded.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


async def _async_read_json(resp: aiohttp.ClientResponse, context: str) -> Any:
    """Parse JSON from an aiohttp response, raising BuildingLinkConnectionError on HTML/invalid JSON."""
    text = await resp.text()
    if _looks_like_cloudflare_challenge(text):
        raise BuildingLinkConnectionError(
            f"BuildingLink returned a Cloudflare challenge during {context}"
        )
    try:
        return json.loads(text)
    except ValueError as err:
        raise BuildingLinkConnectionError(
            f"Invalid JSON response during {context} (HTTP {resp.status})"
        ) from err


def _extract_str(value: Any) -> str | None:
    """Return a non-empty stripped string or None."""
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def parse_packages_payload(payload: Any) -> list[PackageItem]:
    """Normalize an OData resident-all response ({entities: [...]}) into PackageItems."""
    if not isinstance(payload, dict) or not isinstance(payload.get("entities"), list):
        _LOGGER.warning("Unexpected BuildingLink packages payload shape: %s", type(payload).__name__)
        return []

    packages: list[PackageItem] = []
    for record in payload["entities"]:
        if not isinstance(record, dict):
            continue

        event_type = record.get("eventType")
        carrier = (
            _extract_str(event_type.get("abbreviatedDescription"))
            if isinstance(event_type, dict)
            else None
        )

        event_location = record.get("eventLocation")
        location = (
            _extract_str(event_location.get("description"))
            if isinstance(event_location, dict)
            else None
        )

        packages.append(
            PackageItem(
                carrier=carrier,
                location=location,
                comment=_extract_str(record.get("openComment")),
                received_utc=_extract_str(record.get("openUtc")),
            )
        )

    return packages


class BuildingLinkClient:
    """Async client for BuildingLink authentication and open package retrieval."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        *,
        refresh_token: str | None = None,
        device_id: str | None = None,
        on_refresh_token: Callable[[str], None] | None = None,
        auth_session_factory: Callable[
            [], AbstractAsyncContextManager[aiohttp.ClientSession]
        ],
    ) -> None:
        self._session = session
        self._username = username
        self._password = password
        self._refresh_token = refresh_token
        self._device_id = device_id or str(uuid.uuid4())
        self._on_refresh_token = on_refresh_token
        self._auth_session_factory = auth_session_factory
        self._access_token: str | None = None
        self._token_deadline: float = 0.0
        self._token_lock = asyncio.Lock()

    @property
    def device_id(self) -> str:
        """Return the persistent client device UUID."""
        return self._device_id

    @property
    def refresh_token(self) -> str | None:
        """Return the latest OAuth2 refresh token."""
        return self._refresh_token

    def _store_tokens(self, payload: Any) -> str:
        """Cache tokens from an OAuth2 token response and notify callback if rotated."""
        if not isinstance(payload, dict):
            raise BuildingLinkConnectionError("Unexpected token response format")

        access_token = payload.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise BuildingLinkAuthError("Token response missing access_token")

        self._access_token = access_token
        try:
            expires_in = int(payload.get("expires_in", 900))
        except (TypeError, ValueError):
            expires_in = 900
        self._token_deadline = time.monotonic() + max(
            30, expires_in - TOKEN_EXPIRY_MARGIN_SECONDS
        )

        new_refresh = payload.get("refresh_token")
        if isinstance(new_refresh, str) and new_refresh and new_refresh != self._refresh_token:
            self._refresh_token = new_refresh
            if self._on_refresh_token is not None:
                self._on_refresh_token(new_refresh)

        return access_token

    def _valid_cached_token(self, stale_token: str | None) -> str | None:
        """Return cached access token if non-expired and distinct from stale_token."""
        if (
            self._access_token is not None
            and time.monotonic() < self._token_deadline
            and self._access_token != stale_token
        ):
            return self._access_token
        return None

    async def async_get_access_token(self, *, stale_token: str | None = None) -> str:
        """Return a valid Bearer access token, serialized to prevent refresh races.

        When ``stale_token`` is supplied (e.g. after an HTTP 401), forces a refresh
        only if the cached token has not already been replaced by another coroutine.
        """
        if token := self._valid_cached_token(stale_token):
            return token

        async with self._token_lock:
            if token := self._valid_cached_token(stale_token):
                return token

            if stale_token is not None and self._access_token == stale_token:
                self._access_token = None

            if self._refresh_token:
                try:
                    return await self._async_post_token(
                        self._session,
                        {
                            "client_id": CLIENT_ID,
                            "grant_type": "refresh_token",
                            "refresh_token": self._refresh_token,
                        },
                        "token refresh",
                    )
                except BuildingLinkAuthError as err:
                    _LOGGER.debug(
                        "Refresh token rejected (%s); falling back to credential login",
                        err,
                    )

            return await self._async_login_with_credentials()

    async def _async_post_token(
        self,
        session: aiohttp.ClientSession,
        data: dict[str, str],
        context: str,
    ) -> str:
        """POST form-encoded parameters to BuildingLink's OAuth2 token endpoint."""
        headers = {
            "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
        }
        try:
            async with session.post(
                TOKEN_URL, data=data, headers=headers, timeout=_REQUEST_TIMEOUT
            ) as resp:
                if resp.status == 429:
                    raise BuildingLinkRateLimitError(
                        f"Rate limited during {context}",
                        retry_after=_parse_retry_after(resp.headers.get("Retry-After")),
                    )
                if resp.status in (400, 401, 403):
                    body = await resp.text()
                    raise BuildingLinkAuthError(
                        f"{context} rejected ({resp.status}): {body[:200]}"
                    )
                if resp.status >= 500:
                    raise BuildingLinkConnectionError(
                        f"BuildingLink auth server error during {context} ({resp.status})"
                    )
                resp.raise_for_status()
                payload = await _async_read_json(resp, context)
        except (BuildingLinkAuthError, BuildingLinkConnectionError):
            raise
        except (aiohttp.ClientError, TimeoutError) as err:
            raise BuildingLinkConnectionError(f"Network error during {context}: {err}") from err

        return self._store_tokens(payload)

    async def _async_login_with_credentials(self) -> str:
        """Run OAuth2 Authorization Code + PKCE login against auth.buildinglink.com."""
        verifier, challenge = _pkce_pair()
        expected_state = secrets.token_hex(8)
        query = urlencode(
            {
                "client_id": CLIENT_ID,
                "response_type": "code",
                "redirect_uri": REDIRECT_URI,
                "scope": SCOPE,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": expected_state,
                "nonce": secrets.token_urlsafe(16),
            }
        )
        headers = {"User-Agent": USER_AGENT}

        try:
            async with self._auth_session_factory() as auth_session:
                code = await self._async_authorize(
                    auth_session, f"{AUTHORIZE_URL}?{query}", headers, expected_state
                )
                return await self._async_post_token(
                    auth_session,
                    {
                        "client_id": CLIENT_ID,
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": REDIRECT_URI,
                        "code_verifier": verifier,
                    },
                    "token exchange",
                )
        except (BuildingLinkAuthError, BuildingLinkConnectionError):
            raise
        except (aiohttp.ClientError, TimeoutError) as err:
            raise BuildingLinkConnectionError(f"Network error during login: {err}") from err

    async def _async_authorize(
        self,
        session: aiohttp.ClientSession,
        start_url: str,
        headers: dict[str, str],
        expected_state: str,
    ) -> str:
        """Follow auth redirects, submit credentials once, and capture the OAuth code."""
        url = start_url
        callback_scheme = REDIRECT_URI.split(":", 1)[0] + ":"
        submitted = False

        resp_cm = session.get(url, headers=headers, allow_redirects=False, timeout=_REQUEST_TIMEOUT)
        for _ in range(MAX_REDIRECT_HOPS):
            async with resp_cm as resp:
                if resp.status in _REDIRECT_STATUSES:
                    location = resp.headers.get("Location")
                    if not location:
                        raise BuildingLinkAuthError("Redirect response missing Location header")
                    if location.startswith(callback_scheme):
                        return _extract_auth_code(location, expected_state)
                    url = urljoin(url, location)
                    _ensure_auth_origin(url)
                    resp_cm = session.get(
                        url, headers=headers, allow_redirects=False, timeout=_REQUEST_TIMEOUT
                    )
                    continue

                if resp.status == 429:
                    raise BuildingLinkRateLimitError(
                        "BuildingLink auth rate limited",
                        retry_after=_parse_retry_after(resp.headers.get("Retry-After")),
                    )

                html = await resp.text()
                if resp.status >= 500:
                    raise BuildingLinkConnectionError(
                        f"BuildingLink auth server error ({resp.status})"
                    )
                if _looks_like_cloudflare_challenge(html):
                    raise BuildingLinkConnectionError(
                        "BuildingLink returned a Cloudflare challenge page"
                    )
                if resp.status != 200 or submitted:
                    raise BuildingLinkAuthError("Invalid BuildingLink username or password")

            form_url, form = parse_login_form(html, url)
            form["Username"] = self._username
            form["Password"] = self._password
            form["RememberLogin"] = "false"

            submitted = True
            url = form_url
            resp_cm = session.post(
                form_url, data=form, headers=headers, allow_redirects=False, timeout=_REQUEST_TIMEOUT
            )

        raise BuildingLinkAuthError("Too many redirects during BuildingLink login")

    async def async_get_user_metadata(self) -> dict[str, str]:
        """Look up immutable account ID from JWT and property name from authorized-properties."""
        metadata: dict[str, str] = {}
        token = await self.async_get_access_token()

        claims = _decode_jwt_claims(token)
        if account_id := (
            _extract_str(claims.get("sub_uuid")) or _extract_str(claims.get("sub"))
        ):
            metadata["account_id"] = account_id
        active_property_id = _extract_str(claims.get("property_id"))

        try:
            _, data = await self._async_api_request(
                "GET",
                f"{PROPERTIES_HOST}{AUTHORIZED_PROPERTIES_PATH}",
                context="Properties API",
                params={"TypeNodeFilter": "/5/", "device-id": self._device_id},
                parse_json=True,
            )
            if isinstance(data, dict):
                props = (data.get("authorizedProperties") or {}).get("data")
                if isinstance(props, list):
                    dict_props = [p for p in props if isinstance(p, dict)]
                    matched = next(
                        (
                            p
                            for p in dict_props
                            if active_property_id
                            and str(p.get("legacyId", "")) == active_property_id
                        ),
                        dict_props[0] if dict_props else None,
                    )
                    if matched and (prop_name := _extract_str(matched.get("name"))):
                        metadata["property_name"] = prop_name
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Optional authorized-properties fetch failed: %s", err)

        return metadata

    def _api_headers(self, access_token: str) -> dict[str, str]:
        """Build headers required by BuildingLink's regional AWS APIs."""
        return {
            "Authorization": f"Bearer {access_token}",
            "X-API-Key": API_KEY,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "X-Correlation-Id": str(uuid.uuid4()),
        }

    async def _async_api_request(
        self,
        method: str,
        url: str,
        *,
        context: str,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        parse_json: bool = False,
        allow_statuses: tuple[int, ...] = (),
    ) -> tuple[int, Any]:
        """Execute an authenticated request against a regional BuildingLink API, retrying once on 401."""
        token = await self.async_get_access_token()
        request_fn = getattr(self._session, method.lower())
        kwargs: dict[str, Any] = {"params": params, "timeout": _REQUEST_TIMEOUT}
        if json_body is not None:
            kwargs["json"] = json_body

        try:
            for attempt in range(2):
                async with request_fn(
                    url, headers=self._api_headers(token), **kwargs
                ) as resp:
                    if resp.status == 401 and attempt == 0:
                        token = await self.async_get_access_token(stale_token=token)
                        continue
                    if resp.status in allow_statuses:
                        return resp.status, None
                    if resp.status == 429:
                        raise BuildingLinkRateLimitError(
                            f"{context} rate limited",
                            retry_after=_parse_retry_after(resp.headers.get("Retry-After")),
                        )
                    if resp.status in (401, 403):
                        raise BuildingLinkAuthError(f"{context} unauthorized ({resp.status})")
                    resp.raise_for_status()
                    payload = await _async_read_json(resp, context) if parse_json else None
                    return resp.status, payload
        except (BuildingLinkAuthError, BuildingLinkConnectionError):
            raise
        except aiohttp.ClientResponseError as err:
            raise BuildingLinkConnectionError(
                f"{context} error ({err.status}): {err.message}"
            ) from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise BuildingLinkConnectionError(f"Network error during {context}: {err}") from err

        raise BuildingLinkAuthError(f"{context} unauthorized (401)")

    async def async_register_push_device(
        self, fcm_token: str, *, active: bool = True
    ) -> None:
        """Register, update, or deactivate this device's FCM push token with BuildingLink."""
        url = f"{PUSH_HOST}{PUSH_DEVICE_REGISTRATION_PATH}"
        status, _ = await self._async_api_request(
            "PATCH",
            url,
            context="Push registration API",
            params={
                "deviceId": self._device_id,
                "applicationId": str(PUSH_APPLICATION_ID),
                "device-id": self._device_id,
            },
            json_body={"pnsHandle": fcm_token, "isActive": active},
            allow_statuses=(404,),
        )
        if status != 404:
            _LOGGER.debug(
                "Updated BuildingLink push device registration (device_id=%s, active=%s, status=%s)",
                self._device_id,
                active,
                status,
            )
            return

        if not active:
            _LOGGER.debug(
                "Push device registration not found on deactivate (device_id=%s)",
                self._device_id,
            )
            return

        _LOGGER.debug(
            "Creating new BuildingLink push device registration (device_id=%s)",
            self._device_id,
        )
        post_status, _ = await self._async_api_request(
            "POST",
            url,
            context="Push registration API",
            params={"device-id": self._device_id},
            json_body={
                "deviceId": self._device_id,
                "applicationId": PUSH_APPLICATION_ID,
                "pnsHandle": fcm_token,
                "isActive": True,
            },
        )
        _LOGGER.debug(
            "Created BuildingLink push device registration (device_id=%s, status=%s)",
            self._device_id,
            post_status,
        )

    async def async_get_packages(self) -> list[PackageItem]:
        """Fetch all open packages/deliveries for the resident's unit."""
        _, payload = await self._async_api_request(
            "GET",
            f"{EVENTLOG_HOST}{EVENTLOG_PACKAGES_PATH}",
            context="EventLog API",
            params={
                "$expand": "Location,Type",
                "$filter": "IsOpen eq true and Type/IsShownOnTenantHomePage eq true",
                "device-id": self._device_id,
            },
            parse_json=True,
        )
        if _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug("BuildingLink EventLog payload: %s", json.dumps(payload))
        return parse_packages_payload(payload)

    async def async_validate(self) -> dict[str, str]:
        """Validate credentials and EventLog API access; return account/property metadata."""
        await self._async_login_with_credentials()
        await self.async_get_packages()
        return await self.async_get_user_metadata()
