"""Unit tests for the BuildingLink API client and parsers."""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
import importlib.util
import json
import os
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

# Load const.py and api.py in isolation so tests run without Home Assistant installed.
PKG_DIR = Path(
    os.environ.get(
        "BUILDINGLINK_PKG_DIR",
        str(Path(__file__).resolve().parent.parent / "custom_components" / "buildinglink"),
    )
)


def _load_module(module_name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_pkg = types.ModuleType("buildinglink")
_pkg.__path__ = [str(PKG_DIR)]
sys.modules["buildinglink"] = _pkg

const = _load_module("buildinglink.const", PKG_DIR / "const.py")
api = _load_module("buildinglink.api", PKG_DIR / "api.py")


REALISTIC_LOGIN_HTML = """<!DOCTYPE html>
<html><body>
<form id="form1" class="login-form" action="" method="post">
  <input type="hidden" id="ReturnUrl" name="ReturnUrl" value="/connect/authorize/callback?client_id=android-resident-app&amp;state=abc" />
  <input type="text" id="UserName" name="Username" value="">
  <input type="password" id="Password" name="Password">
  <input type="checkbox" id="RememberLogin" name="RememberLogin" value="true">
  <input name="__RequestVerificationToken" type="hidden" value="csrf-tok-123" />
  <input name="RememberLogin" type="hidden" value="false">
</form>
</body></html>
"""


def _make_jwt(claims: dict) -> str:
    payload_b64 = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"eyJhbGciOiJSUzI1NiJ9.{payload_b64}.sig"


class FakeResponse:
    """Minimal async context manager emulating aiohttp.ClientResponse."""

    def __init__(
        self,
        *,
        status: int = 200,
        body: str | None = None,
        json_data=None,
        headers: dict[str, str] | None = None,
        delay: float = 0.0,
    ) -> None:
        self.status = status
        self._body = body if body is not None else (json.dumps(json_data) if json_data is not None else "")
        self.headers = headers or {}
        self._delay = delay

    async def text(self) -> str:
        if self._delay:
            await asyncio.sleep(self._delay)
        return self._body

    def raise_for_status(self) -> None:
        if self.status >= 400:
            import aiohttp
            from aiohttp import RequestInfo
            from yarl import URL

            raise aiohttp.ClientResponseError(
                RequestInfo(URL("https://example.test"), "GET", {}, URL("https://example.test")),
                (),
                status=self.status,
                message=f"HTTP {self.status}",
            )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class FakeSession:
    """Scripted aiohttp.ClientSession stand-in for unit tests."""

    def __init__(self, responses: list[FakeResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, str, dict]] = []

    def get(self, url: str, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self._responses.pop(0)

    def post(self, url: str, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self._responses.pop(0)

    def patch(self, url: str, **kwargs):
        self.calls.append(("PATCH", url, kwargs))
        return self._responses.pop(0)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class TestParsers(unittest.TestCase):
    """Tests for form parsing, JWT decoding, and package normalization."""

    def test_parse_login_form_empty_action_and_entities(self) -> None:
        page_url = "https://auth.buildinglink.com/Account/Login?ReturnUrl=%2Fconnect%2Fauthorize"
        action, hidden = api.parse_login_form(REALISTIC_LOGIN_HTML, page_url)
        self.assertEqual(action, page_url)
        self.assertEqual(hidden["__RequestVerificationToken"], "csrf-tok-123")
        self.assertEqual(
            hidden["ReturnUrl"],
            "/connect/authorize/callback?client_id=android-resident-app&state=abc",
        )

    def test_parse_login_form_rejects_external_action(self) -> None:
        evil_html = '<form action="https://evil.example/steal" method="post"></form>'
        with self.assertRaises(api.BuildingLinkAuthError):
            api.parse_login_form(evil_html, "https://auth.buildinglink.com/Account/Login")

    def test_parse_packages_odata_entities_shape(self) -> None:
        payload = {
            "lastRecordVersion": "42",
            "entities": [
                {
                    "id": "evt-1",
                    "counter": 101,
                    "openComment": "1Z999AA10123456784",
                    "openUtc": "2026-12-15T18:00:00Z",
                    "eventType": {"id": "1", "abbreviatedDescription": "UPS"},
                    "eventLocation": {"id": "loc-1", "description": "Mailroom Shelf B", "isActive": True},
                }
            ],
        }
        items = api.parse_packages_payload(payload)
        self.assertEqual(len(items), 1)
        self.assertEqual(
            items[0].to_dict(),
            {
                "carrier": "UPS",
                "location": "Mailroom Shelf B",
                "comment": "1Z999AA10123456784",
                "received": "2026-12-15T18:00:00Z",
            },
        )

    def test_parse_packages_unexpected_shape_returns_empty(self) -> None:
        self.assertEqual(api.parse_packages_payload([]), [])
        self.assertEqual(api.parse_packages_payload({}), [])


class TestClientAsync(unittest.IsolatedAsyncioTestCase):
    """Async tests for PKCE auth, state checks, lock serialization, metadata, and errors."""

    def _make_client(
        self,
        api_session: FakeSession,
        username: str = "u",
        password: str = "p",
        *,
        auth_session: FakeSession | None = None,
        **kwargs,
    ):
        @asynccontextmanager
        async def _factory():
            yield auth_session if auth_session is not None else FakeSession([])

        return api.BuildingLinkClient(
            api_session,
            username,
            password,
            auth_session_factory=_factory,
            **kwargs,
        )

    async def test_pkce_login_validates_state_and_fetches_packages(self) -> None:
        auth_session = FakeSession(
            [
                FakeResponse(
                    status=302,
                    headers={"Location": "/Account/Login?ReturnUrl=%2Fcb"},
                ),
                FakeResponse(status=200, body=REALISTIC_LOGIN_HTML),
                FakeResponse(
                    status=302,
                    headers={"Location": "/connect/authorize/callback?x=1"},
                ),
                FakeResponse(
                    status=302,
                    headers={"Location": f"{const.REDIRECT_URI}?code=AUTHCODE&state=fixedstate"},
                ),
                FakeResponse(
                    status=200,
                    json_data={
                        "access_token": "AT-1",
                        "refresh_token": "RT-1",
                        "expires_in": 900,
                    },
                ),
            ]
        )
        api_session = FakeSession(
            [
                FakeResponse(
                    status=200,
                    json_data={
                        "entities": [
                            {
                                "id": "p1",
                                "openComment": "Bin 2, TBA12345678",
                                "openUtc": "2026-12-15T20:00:00Z",
                                "eventType": {"abbreviatedDescription": "FedEx"},
                            }
                        ]
                    },
                )
            ]
        )
        rotated: list[str] = []
        factory_used = False

        @asynccontextmanager
        async def _factory():
            nonlocal factory_used
            factory_used = True
            yield auth_session

        with patch.object(api.secrets, "token_hex", return_value="fixedstate"):
            client = api.BuildingLinkClient(
                api_session,
                "resident@example.com",
                "secret",
                on_refresh_token=rotated.append,
                auth_session_factory=_factory,
            )
            packages = await client.async_get_packages()

        self.assertTrue(factory_used)
        self.assertEqual(len(packages), 1)
        self.assertEqual(packages[0].carrier, "FedEx")
        self.assertEqual(client.refresh_token, "RT-1")
        self.assertEqual(rotated, ["RT-1"])

        # Verify PKCE parameters and trimmed $expand.
        _, auth_url, _ = auth_session.calls[0]
        qs = parse_qs(urlparse(auth_url).query)
        self.assertEqual(qs["client_id"], [const.CLIENT_ID])
        self.assertEqual(qs["code_challenge_method"], ["S256"])
        self.assertEqual(qs["state"], ["fixedstate"])

        _, api_url, api_kwargs = api_session.calls[0]
        self.assertTrue(api_url.endswith(const.EVENTLOG_PACKAGES_PATH))
        self.assertEqual(api_kwargs["params"]["$expand"], "Location,Type")
        self.assertEqual(api_kwargs["headers"]["Authorization"], "Bearer AT-1")
        self.assertEqual(api_kwargs["headers"]["X-API-Key"], const.API_KEY)

    async def test_oauth_state_mismatch_raises_auth_error(self) -> None:
        auth_session = FakeSession(
            [
                FakeResponse(
                    status=302,
                    headers={"Location": f"{const.REDIRECT_URI}?code=AUTHCODE&state=wrong"},
                ),
            ]
        )

        with patch.object(api.secrets, "token_hex", return_value="expected"):
            client = self._make_client(FakeSession([]), auth_session=auth_session)
            with self.assertRaises(api.BuildingLinkAuthError):
                await client.async_get_packages()

    async def test_concurrent_token_refresh_serialized_by_lock(self) -> None:
        api_session = FakeSession(
            [
                FakeResponse(
                    status=200,
                    json_data={
                        "access_token": "AT-NEW",
                        "refresh_token": "RT-NEW",
                        "expires_in": 900,
                    },
                    delay=0.05,
                ),
            ]
        )
        client = self._make_client(api_session, refresh_token="RT-OLD")
        t1, t2 = await asyncio.gather(
            client.async_get_access_token(),
            client.async_get_access_token(),
        )
        self.assertEqual(t1, "AT-NEW")
        self.assertEqual(t2, "AT-NEW")
        # Only one refresh POST should have been issued.
        self.assertEqual(len(api_session.calls), 1)

    async def test_200_html_error_page_raises_connection_error(self) -> None:
        api_session = FakeSession(
            [
                FakeResponse(status=200, body="<html><title>Server Error</title></html>"),
            ]
        )
        client = self._make_client(api_session)
        client._access_token = "AT"
        client._token_deadline = 1e12

        with self.assertRaises(api.BuildingLinkConnectionError):
            await client.async_get_packages()

    async def test_user_metadata_reads_jwt_account_id_and_authorized_property(self) -> None:
        jwt = _make_jwt({"sub_uuid": "acct-uuid-999", "property_id": "2002"})
        api_session = FakeSession(
            [
                FakeResponse(
                    status=200,
                    json_data={
                        "authorizedProperties": {
                            "count": 2,
                            "data": [
                                {"name": "Other Building", "legacyId": 1001},
                                {"name": "Example Towers", "legacyId": 2002},
                            ],
                        }
                    },
                )
            ]
        )
        client = self._make_client(api_session)
        client._access_token = jwt
        client._token_deadline = 1e12

        metadata = await client.async_get_user_metadata()
        self.assertEqual(metadata["account_id"], "acct-uuid-999")
        self.assertEqual(metadata["property_name"], "Example Towers")
        _, url, kwargs = api_session.calls[0]
        self.assertEqual(url, f"{const.PROPERTIES_HOST}{const.AUTHORIZED_PROPERTIES_PATH}")
        self.assertEqual(kwargs["headers"]["X-API-Key"], const.API_KEY)

    async def test_bad_credentials_raise_auth_error(self) -> None:
        auth_session = FakeSession(
            [
                FakeResponse(status=302, headers={"Location": "/Account/Login?ReturnUrl=%2Fcb"}),
                FakeResponse(status=200, body=REALISTIC_LOGIN_HTML),
                FakeResponse(status=200, body=REALISTIC_LOGIN_HTML),
            ]
        )
        client = self._make_client(FakeSession([]), "u", "wrong", auth_session=auth_session)
        with self.assertRaises(api.BuildingLinkAuthError):
            await client.async_get_packages()

    async def test_cloudflare_challenge_raises_connection_error(self) -> None:
        auth_session = FakeSession(
            [FakeResponse(status=200, body="<html><title>Just a moment...</title></html>")]
        )
        client = self._make_client(FakeSession([]), auth_session=auth_session)
        with self.assertRaises(api.BuildingLinkConnectionError):
            await client.async_get_packages()

    async def test_404_raises_connection_error(self) -> None:
        api_session = FakeSession([FakeResponse(status=404)])
        client = self._make_client(api_session)
        client._access_token = "AT"
        client._token_deadline = 1e12

        with self.assertRaises(api.BuildingLinkConnectionError):
            await client.async_get_packages()

    async def test_401_triggers_refresh_and_retry(self) -> None:
        api_session = FakeSession(
            [
                FakeResponse(status=401),
                FakeResponse(
                    status=200,
                    json_data={"access_token": "AT-2", "refresh_token": "RT-2", "expires_in": 900},
                ),
                FakeResponse(status=200, json_data={"entities": []}),
            ]
        )
        client = self._make_client(api_session, refresh_token="RT-1")
        client._access_token = "EXPIRED"
        client._token_deadline = 1e12

        packages = await client.async_get_packages()
        self.assertEqual(packages, [])
        self.assertEqual(client.refresh_token, "RT-2")

    async def test_concurrent_401_stale_token_refreshes_only_once(self) -> None:
        api_session = FakeSession(
            [
                FakeResponse(
                    status=200,
                    json_data={"access_token": "AT-FRESH", "refresh_token": "RT-2", "expires_in": 900},
                    delay=0.05,
                ),
            ]
        )
        client = self._make_client(api_session, refresh_token="RT-1")
        client._access_token = "EXPIRED"
        client._token_deadline = 1e12

        t1, t2 = await asyncio.gather(
            client.async_get_access_token(stale_token="EXPIRED"),
            client.async_get_access_token(stale_token="EXPIRED"),
        )
        self.assertEqual(t1, "AT-FRESH")
        self.assertEqual(t2, "AT-FRESH")
        self.assertEqual(len(api_session.calls), 1)

    async def test_429_rate_limit_parses_retry_after_seconds_and_http_date(self) -> None:
        api_session = FakeSession(
            [
                FakeResponse(status=429, headers={"Retry-After": "42"}),
            ]
        )
        client = self._make_client(api_session)
        client._access_token = "AT"
        client._token_deadline = 1e12

        with self.assertRaises(api.BuildingLinkRateLimitError) as ctx:
            await client.async_get_packages()
        self.assertEqual(ctx.exception.retry_after, 42.0)

        # Also verify HTTP-date parsing helper.
        parsed_future = api._parse_retry_after("Wed, 21 Oct 2099 07:28:00 GMT")
        self.assertIsNotNone(parsed_future)
        assert parsed_future is not None
        self.assertGreater(parsed_future, 1.0)
        self.assertIsNone(api._parse_retry_after("not-a-date"))

    async def test_register_push_device_patch_success(self) -> None:
        api_session = FakeSession([FakeResponse(status=204)])
        client = self._make_client(api_session, device_id="dev-123")
        client._access_token = "AT"
        client._token_deadline = 1e12

        await client.async_register_push_device("fcm-tok-1", active=True)

        self.assertEqual(len(api_session.calls), 1)
        method, url, kwargs = api_session.calls[0]
        self.assertEqual(method, "PATCH")
        self.assertEqual(url, f"{const.PUSH_HOST}{const.PUSH_DEVICE_REGISTRATION_PATH}")
        self.assertEqual(kwargs["params"]["deviceId"], "dev-123")
        self.assertEqual(kwargs["params"]["applicationId"], str(const.PUSH_APPLICATION_ID))
        self.assertEqual(kwargs["json"], {"pnsHandle": "fcm-tok-1", "isActive": True})
        self.assertEqual(kwargs["headers"]["X-API-Key"], const.API_KEY)

    async def test_register_push_device_404_creates_via_post(self) -> None:
        api_session = FakeSession(
            [
                FakeResponse(status=404, body='{"title":"Invalid Key","status":404}'),
                FakeResponse(status=201, json_data={"isActive": True, "pnsHandle": "fcm-tok-2"}),
            ]
        )
        client = self._make_client(api_session, device_id="dev-456")
        client._access_token = "AT"
        client._token_deadline = 1e12

        await client.async_register_push_device("fcm-tok-2", active=True)

        self.assertEqual(len(api_session.calls), 2)
        self.assertEqual(api_session.calls[0][0], "PATCH")
        method, url, kwargs = api_session.calls[1]
        self.assertEqual(method, "POST")
        self.assertEqual(url, f"{const.PUSH_HOST}{const.PUSH_DEVICE_REGISTRATION_PATH}")
        self.assertEqual(
            kwargs["json"],
            {
                "deviceId": "dev-456",
                "applicationId": const.PUSH_APPLICATION_ID,
                "pnsHandle": "fcm-tok-2",
                "isActive": True,
            },
        )

    async def test_register_push_device_deactivate_404_is_noop(self) -> None:
        api_session = FakeSession([FakeResponse(status=404)])
        client = self._make_client(api_session, device_id="dev-789")
        client._access_token = "AT"
        client._token_deadline = 1e12

        await client.async_register_push_device("fcm-tok-3", active=False)

        self.assertEqual(len(api_session.calls), 1)
        self.assertEqual(api_session.calls[0][0], "PATCH")


if __name__ == "__main__":
    unittest.main()
