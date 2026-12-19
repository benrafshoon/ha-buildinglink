"""Firebase Cloud Messaging (FCM) push listener for BuildingLink."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
import json
import logging
import time
from typing import Any

from firebase_messaging import FcmPushClient, FcmRegisterConfig

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import BuildingLinkClient
from .const import (
    FCM_API_KEY,
    FCM_APP_ID,
    FCM_PROJECT_ID,
    FCM_SENDER_ID,
    PUSH_RETRY_COOLDOWN_SECONDS,
    SCAN_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)
_ACTIVE_RUN_STATES = frozenset(
    {"STARTED", "STARTING_TASKS", "STARTING_CONNECTION", "STARTING_LOGIN", "RESETTING"}
)


def _parse_webpush_header(header_value: str) -> dict[str, str]:
    """Parse key=value parameters from a Web Push Crypto-Key or Encryption header."""
    params: dict[str, str] = {}
    for segment in header_value.replace(",", ";").split(";"):
        key, sep, value = segment.strip().partition("=")
        if sep and (clean_key := key.strip().lower()):
            params[clean_key] = value.strip().strip('"')
    return params


def _pad_b64url(value: str) -> str:
    """Restore missing '=' padding on a base64url string."""
    stripped = value.strip()
    return stripped + "=" * (-len(stripped) % 4)


class _ResilientFcmPushClient(FcmPushClient):
    """FcmPushClient subclass fixing unpadded base64url/multi-param Web Push headers.

    firebase-messaging 0.4.5 calls urlsafe_b64decode() on Crypto-Key (dh=) and
    Encryption (salt=) without restoring base64 padding or stripping extra ';'
    parameters (such as p256ecdsa=...), raising binascii.Error and terminating
    the MCS listener on incoming pushes.
    """

    def _handle_data_message(self, msg: Any) -> None:
        """Decrypt and dispatch an MCS DataMessageStanza without crashing the listener."""
        if (
            self._app_data_by_key(msg, "message_type", do_not_raise=True)
            == "deleted_messages"
        ):
            return

        persistent_id = str(getattr(msg, "persistent_id", ""))
        crypto_params = _parse_webpush_header(
            self._app_data_by_key(msg, "crypto-key", do_not_raise=True)
        )
        enc_params = _parse_webpush_header(
            self._app_data_by_key(msg, "encryption", do_not_raise=True)
        )
        dh = crypto_params.get("dh", "")
        salt = enc_params.get("salt", "")
        raw_data = getattr(msg, "raw_data", b"")

        if not (dh and salt and self.credentials and raw_data):
            _LOGGER.debug(
                "Ignoring unencrypted MCS data message (persistent_id=%s)",
                persistent_id,
            )
            return

        payload: dict[str, Any]
        try:
            decrypted = FcmPushClient._decrypt_raw_data(
                self.credentials, _pad_b64url(dh), _pad_b64url(salt), raw_data
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "Failed to decrypt BuildingLink FCM payload (persistent_id=%s, "
                "crypto_key_params=%s, encryption_params=%s, dh_len=%d, "
                "salt_len=%d, raw_len=%d): %s: %s",
                persistent_id,
                sorted(crypto_params),
                sorted(enc_params),
                len(dh),
                len(salt),
                len(raw_data),
                type(err).__name__,
                err,
            )
            payload = {"decryption_error": f"{type(err).__name__}: {err}"}
        else:
            try:
                parsed = json.loads(decrypted.decode("utf-8"))
                payload = parsed if isinstance(parsed, dict) else {"message": parsed}
            except (UnicodeDecodeError, ValueError):
                payload = {"message": decrypted.decode("utf-8", errors="replace")}

        try:
            self.callback(payload, persistent_id, self.callback_context)
        except Exception:
            _LOGGER.exception(
                "Unexpected exception in BuildingLink push callback (persistent_id=%s)",
                persistent_id,
            )


def extract_fcm_token(credentials: Any) -> str | None:
    """Extract the stored FCM registration token from an FcmPushClient credentials dict."""
    if not isinstance(credentials, dict):
        return None
    fcm = credentials.get("fcm")
    if not isinstance(fcm, dict):
        return None
    registration = fcm.get("registration")
    if not isinstance(registration, dict):
        return None
    token = registration.get("token")
    return token if isinstance(token, str) and token else None


class BuildingLinkPushListener:
    """Manages FCM registration and listens for BuildingLink push notifications."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: BuildingLinkClient,
        *,
        on_push: Callable[[], None],
        fcm_credentials: dict[str, Any] | None = None,
        on_credentials_updated: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._hass = hass
        self._client = client
        self._on_push = on_push
        self._fcm_credentials = fcm_credentials
        self._on_credentials_updated = on_credentials_updated
        self._fcm_client: Any | None = None

        self.is_registered: bool = False
        self.notifications_received: int = 0
        self.last_notification_utc: str | None = None
        self.last_error: str | None = None
        self._start_lock = asyncio.Lock()
        self._last_start_attempt: float = 0.0
        self._stopped_intentionally: bool = False

    @property
    def is_started(self) -> bool:
        """Return True if the FCM MCS listener has completed login and is running."""
        return bool(self._fcm_client and self._fcm_client.is_started())

    @property
    def run_state(self) -> str:
        """Return the current FcmPushClient run state name."""
        if self._fcm_client is None:
            return "NOT_CREATED"
        state = getattr(self._fcm_client, "run_state", None)
        return str(getattr(state, "name", state))

    def diagnostics_summary(self) -> dict[str, Any]:
        """Return non-sensitive push listener health telemetry for diagnostics."""
        return {
            "is_started": self.is_started,
            "run_state": self.run_state,
            "registered": self.is_registered,
            "notifications_received": self.notifications_received,
            "last_notification_utc": self.last_notification_utc,
            "last_error": self.last_error,
        }

    def _handle_credentials_updated(self, credentials: dict[str, Any]) -> None:
        """Persist updated FCM credentials."""
        self._fcm_credentials = credentials
        _LOGGER.debug(
            "Updated BuildingLink FCM credentials (has_token=%s)",
            extract_fcm_token(credentials) is not None,
        )
        if self._on_credentials_updated is not None:
            self._on_credentials_updated(credentials)

    def _handle_notification(
        self, obj: dict[str, Any], persistent_id: str, _context: Any
    ) -> None:
        """Handle an incoming decrypted FCM push notification."""
        try:
            self.notifications_received += 1
            self.last_notification_utc = datetime.now(UTC).isoformat()

            notif = obj.get("notification")
            title = notif.get("title") if isinstance(notif, dict) else None
            body = notif.get("body") if isinstance(notif, dict) else None
            data = obj.get("data")
            data_keys = sorted(data.keys()) if isinstance(data, dict) else []

            _LOGGER.info(
                "BuildingLink push notification received (#%d, persistent_id=%s, title=%r, keys=%s); triggering package refresh",
                self.notifications_received,
                persistent_id,
                title,
                sorted(obj.keys()),
            )
            _LOGGER.debug(
                "BuildingLink push payload details (persistent_id=%s, body_len=%d, data_keys=%s)",
                persistent_id,
                len(body) if isinstance(body, str) else 0,
                data_keys,
            )
            self._on_push()
        except Exception as err:
            self.last_error = f"{type(err).__name__}: {err}"
            _LOGGER.exception(
                "Error handling BuildingLink push notification (persistent_id=%s)",
                persistent_id,
            )

    async def async_start(self) -> bool:
        """Check in with FCM, register device with BuildingLink, and start listening."""
        async with self._start_lock:
            self._stopped_intentionally = False
            self._last_start_attempt = time.monotonic()

            if self.run_state in _ACTIVE_RUN_STATES:
                return True
            if self._fcm_client is not None:
                await self._async_stop_client()

            fcm_config = FcmRegisterConfig(
                project_id=FCM_PROJECT_ID,
                app_id=FCM_APP_ID,
                api_key=FCM_API_KEY,
                messaging_sender_id=FCM_SENDER_ID,
            )
            fcm_client = _ResilientFcmPushClient(
                callback=self._handle_notification,
                fcm_config=fcm_config,
                credentials=self._fcm_credentials,
                credentials_updated_callback=self._handle_credentials_updated,
                http_client_session=async_get_clientsession(self._hass),
            )
            self._fcm_client = fcm_client

            try:
                token = await fcm_client.checkin_or_register()
                if not isinstance(token, str) or not token:
                    raise RuntimeError("FCM checkin returned an empty registration token")

                await self._client.async_register_push_device(token, active=True)
                self.is_registered = True

                if self._stopped_intentionally:
                    await self._async_stop_client()
                    return False

                await fcm_client.start()
                self.last_error = None
                _LOGGER.info(
                    "BuildingLink FCM push listener started (device_id=%s, token_len=%d, run_state=%s)",
                    self._client.device_id,
                    len(token),
                    self.run_state,
                )
                return True
            except Exception as err:
                self.last_error = f"{type(err).__name__}: {err}"
                self.is_registered = False
                _LOGGER.warning(
                    "BuildingLink FCM push setup failed (%s: %s); continuing with %s polling",
                    type(err).__name__,
                    err,
                    SCAN_INTERVAL,
                )
                _LOGGER.debug("BuildingLink FCM push setup traceback", exc_info=True)
                await self._async_stop_client()
                return False

    async def async_ensure_running(self) -> None:
        """Restart the FCM push listener if it failed or terminated, respecting cooldown."""
        if self._stopped_intentionally or self.run_state in _ACTIVE_RUN_STATES:
            return
        if (
            self._last_start_attempt > 0
            and time.monotonic() - self._last_start_attempt < PUSH_RETRY_COOLDOWN_SECONDS
        ):
            return
        _LOGGER.info(
            "BuildingLink FCM push listener not running (run_state=%s); attempting recovery",
            self.run_state,
        )
        await self.async_start()

    async def _async_stop_client(self) -> None:
        """Stop the underlying FcmPushClient without marking an intentional shutdown."""
        fcm_client = self._fcm_client
        self._fcm_client = None
        if fcm_client is None:
            return
        try:
            await fcm_client.stop()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "Error stopping BuildingLink FCM push listener (%s: %s)",
                type(err).__name__,
                err,
            )
        else:
            _LOGGER.info(
                "BuildingLink FCM push listener stopped (notifications_received=%d, last_notification_utc=%s)",
                self.notifications_received,
                self.last_notification_utc,
            )

    async def async_stop(self) -> None:
        """Stop the FCM push listener and close its MCS connection."""
        self._stopped_intentionally = True
        await self._async_stop_client()
