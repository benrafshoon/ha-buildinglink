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
    API_HOST,
    APIM_SUBSCRIPTION_KEY,
    AUTH_HOST,
    AUTHORIZE_URL,
    AUTHORIZED_PROPERTIES_PATH,
    CLIENT_ID,
    EVENTLOG_API_KEY,
    EVENTLOG_HOST,
    EVENTLOG_PACKAGES_PATH,
    MAX_REDIRECT_HOPS,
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

    id: str
    carrier: str | None = None
    location: str | None = None
    tracking: str | None = None
    comment: str | None = None
    received_utc: str | None = None
    counter: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict omitting empty fields."""
        data: dict[str, Any] = {
            "id": self.id,
            "carrier": self.carrier,
            "location": self.location,
            "tracking": self.tracking,
            "comment": self.comment,
            "received": self.received_utc,
            "counter": self.counter,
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
        tag_lower = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if tag_lower == "form" and not self.form_found:
            self._in_form = True
            self.form_found = True
            self.action = attr_map.get("action", "")
            return

        if (
            tag_lower == "input"
            and self._in_form
            and attr_map.get("type", "").lower() == "hidden"
            and (name := attr_map.get("name", ""))
        ):
            self.hidden_inputs[name] = attr_map.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "form" and self._in_form:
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


def _split_comment(comment: str) -> tuple[str | None, str | None]:
    """Heuristically split free-text comment (e.g. 'Shelf , TBA123') into (location, tracking)."""
    if not comment:
        return None, None
    location: str | None = None
    tracking: str | None = None
    for part in (segment.strip() for segment in comment.split(",")):
        if not part:
            continue
        compact = part.replace(" ", "")
        if " " not in part and len(compact) >= 8 and any(ch.isdigit() for ch in compact):
            tracking = part
        elif location is None:
            location = part
    return location, tracking


def _extract_str(value: Any) -> str | None:
    """Return a non-empty stripped string or None."""
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _first_str(mapping: dict[str, Any], *keys: str) -> str | None:
    """Return the first non-empty string value for the given keys."""
    for key in keys:
        if val := _extract_str(mapping.get(key)):
            return val
    return None


def parse_packages_payload(payload: Any) -> list[PackageItem]:
    """Normalize an OData resident-all response ({entities: [...]}) into PackageItems."""
    if not isinstance(payload, dict) or not isinstance(payload.get("entities"), list):
        _LOGGER.warning("Unexpected BuildingLink packages payload shape: %s", type(payload).__name__)
        return []

    packages: list[PackageItem] = []
    for idx, record in enumerate(payload["entities"]):
        if not isinstance(record, dict):
            continue

        event_type = record.get("eventType")
        carrier = (
            _first_str(event_type, "abbreviatedDescription", "description", "name")
            if isinstance(event_type, dict)
            else None
        )

        comment = _extract_str(record.get("openComment"))

        loc_obj = record.get("location")
        location = (
            _first_str(loc_obj, "name", "description", "abbreviatedDescription")
            if isinstance(loc_obj, dict)
            else _extract_str(loc_obj)
        )
        parsed_location, tracking = _split_comment(comment or "")
        location = location or parsed_location

        raw_id = record.get("id") or f"pkg-{idx}"
        raw_counter = record.get("counter")

        packages.append(
            PackageItem(
                id=str(raw_id),
                carrier=carrier,
                location=location,
                tracking=tracking,
                comment=comment,
                received_utc=_extract_str(record.get("openUtc")),
                counter=raw_counter if isinstance(raw_counter, int) else None,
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
        ]
        | None = None,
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
    def refresh_token(self) -> str | None:
        """Return the latest OAuth2 refresh token."""
        return self._refresh_token

    @property
    def is_token_valid(self) -> bool:
        """Return True if a non-expired access token is cached."""
        return self._access_token is not None and time.monotonic() < self._token_deadline

    def _create_auth_session(self) -> AbstractAsyncContextManager[aiohttp.ClientSession]:
        """Create an isolated session with its own cookie jar for interactive login."""
        if self._auth_session_factory is not None:
            return self._auth_session_factory()
        return aiohttp.ClientSession(
            timeout=_REQUEST_TIMEOUT,
            cookie_jar=aiohttp.CookieJar(),
        )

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
            self.is_token_valid
            and self._access_token is not None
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
            async with self._create_auth_session() as auth_session:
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
        if account_id := _first_str(claims, "sub_uuid", "sub"):
            metadata["account_id"] = account_id
        active_property_id = _extract_str(claims.get("property_id"))

        try:
            async with self._session.get(
                f"{API_HOST}{AUTHORIZED_PROPERTIES_PATH}",
                params={"TypeNodeFilter": "/5/", "device-id": self._device_id},
                headers={
                    "Authorization": f"Bearer {token}",
                    "Ocp-Apim-Subscription-Key": APIM_SUBSCRIPTION_KEY,
                    "Accept": "application/json",
                    "User-Agent": USER_AGENT,
                    "X-Correlation-Id": str(uuid.uuid4()),
                },
                timeout=_REQUEST_TIMEOUT,
            ) as resp:
                if resp.status == 200:
                    data = await _async_read_json(resp, "authorized properties")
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

    def _eventlog_headers(self, access_token: str) -> dict[str, str]:
        """Build headers required by BuildingLink's EventLog API."""
        return {
            "Authorization": f"Bearer {access_token}",
            "X-API-Key": EVENTLOG_API_KEY,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "X-Correlation-Id": str(uuid.uuid4()),
        }

    async def _async_fetch_eventlog(
        self,
        path: str,
        params: dict[str, str] | None = None,
    ) -> Any:
        """Execute an authenticated GET to EventLog, retrying once on 401."""
        url = f"{EVENTLOG_HOST}{path}"
        token = await self.async_get_access_token()

        try:
            for attempt in range(2):
                async with self._session.get(
                    url,
                    headers=self._eventlog_headers(token),
                    params=params,
                    timeout=_REQUEST_TIMEOUT,
                ) as resp:
                    if resp.status == 401 and attempt == 0:
                        token = await self.async_get_access_token(stale_token=token)
                        continue
                    if resp.status == 429:
                        raise BuildingLinkRateLimitError(
                            "EventLog API rate limited",
                            retry_after=_parse_retry_after(resp.headers.get("Retry-After")),
                        )
                    if resp.status in (401, 403):
                        raise BuildingLinkAuthError(
                            f"EventLog API unauthorized ({resp.status})"
                        )
                    resp.raise_for_status()
                    return await _async_read_json(resp, "EventLog fetch")
        except (BuildingLinkAuthError, BuildingLinkConnectionError):
            raise
        except aiohttp.ClientResponseError as err:
            raise BuildingLinkConnectionError(
                f"EventLog API error ({err.status}): {err.message}"
            ) from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise BuildingLinkConnectionError(
                f"Network error fetching BuildingLink packages: {err}"
            ) from err

    async def async_get_packages(self) -> list[PackageItem]:
        """Fetch all open packages/deliveries for the resident's unit."""
        params = {
            "$expand": "Location,Type",
            "$filter": "IsOpen eq true and Type/IsShownOnTenantHomePage eq true",
            "device-id": self._device_id,
        }
        payload = await self._async_fetch_eventlog(EVENTLOG_PACKAGES_PATH, params=params)
        return parse_packages_payload(payload)

    async def async_validate(self) -> dict[str, str]:
        """Validate credentials and EventLog API access; return account/property metadata."""
        await self._async_login_with_credentials()
        await self.async_get_packages()
        return await self.async_get_user_metadata()
