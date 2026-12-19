"""Home Assistant integration tests (run inside a Home Assistant Python environment)."""

from __future__ import annotations

from contextlib import ExitStack
from datetime import timedelta
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

CONFIG_ROOT = os.environ.get("HA_CONFIG_ROOT", "/config")
if CONFIG_ROOT not in sys.path:
    sys.path.insert(0, CONFIG_ROOT)

from custom_components import buildinglink as integration
from custom_components.buildinglink import config_flow, coordinator, diagnostics, push, sensor
from custom_components.buildinglink.api import (
    BuildingLinkAuthError,
    BuildingLinkConnectionError,
    BuildingLinkRateLimitError,
    PackageItem,
)
from custom_components.buildinglink.const import (
    CONF_DEVICE_ID,
    CONF_FCM_CREDENTIALS,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, EVENT_HOMEASSISTANT_STOP
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed


def _mock_entry(
    *,
    entry_id: str = "entry-1",
    title: str = "Example Towers",
    unique_id: str = "acct-uuid-1",
    data: dict | None = None,
    options: dict | None = None,
) -> MagicMock:
    entry = MagicMock(spec=ConfigEntry)
    entry.entry_id = entry_id
    entry.title = title
    entry.unique_id = unique_id
    entry.state = ConfigEntryState.SETUP_IN_PROGRESS
    entry.data = data if data is not None else {
        CONF_USERNAME: "resident",
        CONF_PASSWORD: "secret",
        CONF_DEVICE_ID: "dev-uuid-1",
        CONF_REFRESH_TOKEN: "rt-1",
    }
    entry.options = options if options is not None else {}
    return entry


class TestConfigFlow(unittest.IsolatedAsyncioTestCase):
    """Tests for user, reauth, and reconfigure flows."""

    def _make_flow(self, *, source: str = "user", entry: MagicMock | None = None):
        flow = config_flow.BuildingLinkConfigFlow()
        flow.hass = MagicMock()
        flow.context = {"source": source}
        if entry is not None:
            flow.context["entry_id"] = entry.entry_id
            flow.hass.config_entries.async_get_known_entry.return_value = entry
        flow.async_set_unique_id = AsyncMock()
        flow._abort_if_unique_id_configured = MagicMock()
        flow._abort_if_unique_id_mismatch = MagicMock()
        flow.async_update_reload_and_abort = MagicMock(
            return_value={"type": FlowResultType.ABORT, "reason": "reconfigure_successful"}
        )
        return flow

    def _patch_client(
        self,
        *,
        metadata: dict[str, str] | None = None,
        refresh_token: str | None = None,
        side_effect: Exception | None = None,
    ) -> ExitStack:
        mock_client = MagicMock()
        mock_client.refresh_token = refresh_token
        mock_client.async_validate = AsyncMock(
            return_value=metadata,
            side_effect=side_effect,
        )
        stack = ExitStack()
        stack.enter_context(
            patch.object(config_flow, "async_get_clientsession", return_value=MagicMock())
        )
        stack.enter_context(
            patch.object(config_flow, "BuildingLinkClient", return_value=mock_client)
        )
        return stack

    async def test_user_flow_success(self) -> None:
        flow = self._make_flow()
        with self._patch_client(
            metadata={"account_id": "acct-1", "property_name": "Example Towers"},
            refresh_token="rt-new",
        ):
            result = await flow.async_step_user(
                {CONF_USERNAME: "resident", CONF_PASSWORD: "pw"}
            )

        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY)
        self.assertEqual(result["title"], "Example Towers")
        self.assertEqual(result["data"][CONF_REFRESH_TOKEN], "rt-new")
        flow.async_set_unique_id.assert_awaited_once_with("acct-1")
        flow._abort_if_unique_id_configured.assert_called_once()

    async def test_user_flow_errors(self) -> None:
        for exc, expected_err in [
            (BuildingLinkAuthError("bad"), "invalid_auth"),
            (BuildingLinkConnectionError("net"), "cannot_connect"),
            (RuntimeError("boom"), "unknown"),
        ]:
            flow = self._make_flow()
            with self._patch_client(side_effect=exc):
                result = await flow.async_step_user(
                    {CONF_USERNAME: "resident", CONF_PASSWORD: "pw"}
                )
            self.assertEqual(result["type"], FlowResultType.FORM)
            self.assertEqual(result["errors"]["base"], expected_err)

    async def test_reauth_form_includes_username_placeholder(self) -> None:
        entry = _mock_entry(unique_id="acct-1")
        flow = self._make_flow(source="reauth", entry=entry)
        form = await flow.async_step_reauth_confirm()
        self.assertEqual(form["type"], FlowResultType.FORM)
        self.assertEqual(form["description_placeholders"]["username"], "resident")

    async def test_reauth_confirm_enforces_unique_id_mismatch(self) -> None:
        entry = _mock_entry(unique_id="acct-1")
        flow = self._make_flow(source="reauth", entry=entry)
        with self._patch_client(
            metadata={"account_id": "acct-1", "property_name": "Example Towers"},
            refresh_token="rt-2",
        ):
            await flow.async_step_reauth_confirm(
                {CONF_USERNAME: "resident", CONF_PASSWORD: "newpw"}
            )
        flow.async_set_unique_id.assert_awaited_once_with("acct-1")
        flow._abort_if_unique_id_mismatch.assert_called_once_with(reason="wrong_account")
        flow.async_update_reload_and_abort.assert_called_once()

    async def test_reconfigure_updates_credentials(self) -> None:
        entry = _mock_entry(unique_id="acct-1")
        flow = self._make_flow(source="reconfigure", entry=entry)
        with self._patch_client(
            metadata={"account_id": "acct-1", "property_name": "Example Towers"},
            refresh_token="rt-3",
        ):
            result = await flow.async_step_reconfigure(
                {CONF_USERNAME: "resident", CONF_PASSWORD: "newpw"}
            )
        self.assertEqual(result["type"], FlowResultType.ABORT)
        flow.async_set_unique_id.assert_awaited_once_with("acct-1")
        flow._abort_if_unique_id_mismatch.assert_called_once_with(reason="wrong_account")
        _, kwargs = flow.async_update_reload_and_abort.call_args
        self.assertEqual(kwargs["title"], "Example Towers")
        self.assertEqual(kwargs["data_updates"][CONF_REFRESH_TOKEN], "rt-3")


class TestCoordinatorEntitiesAndDiagnostics(unittest.IsolatedAsyncioTestCase):
    """Tests for coordinator, sensor, icons.json, and diagnostics."""

    def _make_coordinator(self, client: MagicMock, entry: MagicMock | None = None):
        hass = MagicMock()
        entry = entry or _mock_entry()
        with patch("homeassistant.helpers.frame.report_usage"):
            coord = coordinator.BuildingLinkCoordinator(hass, client, entry)
        return coord, hass, entry

    async def test_coordinator_defaults(self) -> None:
        coord, _, _ = self._make_coordinator(MagicMock())
        self.assertFalse(coord.always_update)
        self.assertEqual(coord.update_interval, timedelta(minutes=5))

    async def test_coordinator_translated_exceptions_and_rate_limit(self) -> None:
        client = MagicMock()
        client.async_get_packages = AsyncMock(side_effect=BuildingLinkAuthError("expired"))
        coord, _, _ = self._make_coordinator(client)

        with self.assertRaises(ConfigEntryAuthFailed) as auth_ctx:
            await coord._async_update_data()
        self.assertEqual(auth_ctx.exception.translation_domain, DOMAIN)
        self.assertEqual(auth_ctx.exception.translation_key, "auth_failed")

        client.async_get_packages = AsyncMock(
            side_effect=BuildingLinkRateLimitError("slow down", retry_after=90.0)
        )
        with self.assertRaises(UpdateFailed) as rl_ctx:
            await coord._async_update_data()
        self.assertEqual(rl_ctx.exception.translation_domain, DOMAIN)
        self.assertEqual(rl_ctx.exception.translation_key, "update_failed")
        self.assertEqual(rl_ctx.exception.retry_after, 90.0)

        client.async_get_packages = AsyncMock(side_effect=BuildingLinkConnectionError("timeout"))
        with self.assertRaises(UpdateFailed) as upd_ctx:
            await coord._async_update_data()
        self.assertEqual(upd_ctx.exception.translation_domain, DOMAIN)
        self.assertEqual(upd_ctx.exception.translation_key, "update_failed")

    async def test_sensor_icons_and_translations(self) -> None:
        self.assertEqual(sensor.PARALLEL_UPDATES, 0)
        self.assertEqual(sensor.BuildingLinkPackagesSensor._unrecorded_attributes, frozenset({"packages"}))
        self.assertNotIn("icon", sensor.BuildingLinkPackagesSensor.__dict__)

        pkg1 = PackageItem(carrier="UPS", received_utc="2026-12-15T18:00:00Z")
        pkg2 = PackageItem(carrier="FedEx", received_utc="2026-12-15T20:00:00Z")
        coord, _, _ = self._make_coordinator(MagicMock())
        coord.data = [pkg1, pkg2]

        s = sensor.BuildingLinkPackagesSensor(coord)
        self.assertEqual(s.native_value, 2)
        self.assertIsNone(s.native_unit_of_measurement)
        self.assertEqual(list(s.extra_state_attributes.keys()), ["packages"])
        self.assertEqual(len(s.extra_state_attributes["packages"]), 2)
        self.assertEqual(s.extra_state_attributes["packages"][1]["carrier"], "FedEx")
        self.assertEqual(s.device_info.name, "Example Towers")

        pkg_root = Path(CONFIG_ROOT) / "custom_components/buildinglink"
        icons = json.loads((pkg_root / "icons.json").read_text())
        self.assertEqual(icons["entity"]["sensor"]["packages"]["range"]["0"], "mdi:package-variant")
        self.assertEqual(icons["entity"]["sensor"]["packages"]["range"]["1"], "mdi:package-variant-closed")

        strings = json.loads((pkg_root / "strings.json").read_text())
        en = json.loads((pkg_root / "translations/en.json").read_text())
        self.assertEqual(strings, en)

    async def test_diagnostics_redacts_sensitive_fields(self) -> None:
        pkg = PackageItem(
            carrier="UPS",
            location="Shelf B",
            comment="1Z999AA10123456784",
            received_utc="2026-12-15T18:00:00Z",
        )
        entry = _mock_entry()
        entry.data[CONF_FCM_CREDENTIALS] = {
            "fcm": {"registration": {"token": "secret-fcm-token"}},
            "keys": {"private": "secret-private-key"},
        }
        coord, hass, entry = self._make_coordinator(MagicMock(), entry=entry)
        coord.data = [pkg]
        coord.last_update_success = True
        coord.push_listener = MagicMock()
        coord.push_listener.diagnostics_summary.return_value = {
            "is_started": True,
            "run_state": "STARTED",
            "registered": True,
            "notifications_received": 2,
            "last_notification_utc": "2026-12-16T00:00:00+00:00",
            "last_error": None,
        }
        entry.runtime_data = coord

        diag = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
        self.assertEqual(diag["entry"]["title"], "**REDACTED**")
        self.assertEqual(diag["entry"]["data"][CONF_USERNAME], "**REDACTED**")
        self.assertEqual(diag["entry"]["data"][CONF_PASSWORD], "**REDACTED**")
        self.assertEqual(diag["entry"]["data"][CONF_REFRESH_TOKEN], "**REDACTED**")
        self.assertEqual(diag["entry"]["data"][CONF_DEVICE_ID], "**REDACTED**")
        self.assertEqual(diag["entry"]["data"][CONF_FCM_CREDENTIALS], "**REDACTED**")
        self.assertEqual(diag["coordinator"]["packages"][0]["comment"], "**REDACTED**")
        self.assertEqual(diag["coordinator"]["packages"][0]["carrier"], "UPS")
        self.assertEqual(diag["push"]["notifications_received"], 2)
        self.assertTrue(diag["push"]["registered"])


class TestPushListener(unittest.IsolatedAsyncioTestCase):
    """Tests for BuildingLinkPushListener registration, callbacks, and error handling."""

    async def test_push_listener_start_registers_and_handles_notification(self) -> None:
        hass = MagicMock()
        client = MagicMock()
        client.device_id = "dev-uuid-1"
        client.async_register_push_device = AsyncMock()

        captured: dict = {}
        persisted: list[dict] = []
        refreshes: list[bool] = []

        class FakeFcmClient:
            def __init__(self, *, callback, fcm_config, credentials, credentials_updated_callback, http_client_session):
                captured["callback"] = callback
                captured["fcm_config"] = fcm_config
                self._cred_cb = credentials_updated_callback
                self._started = False
                self.run_state = type("State", (), {"name": "STARTED"})()

            async def checkin_or_register(self) -> str:
                creds = {"fcm": {"registration": {"token": "fcm-tok-abc"}}}
                self._cred_cb(creds)
                return "fcm-tok-abc"

            async def start(self) -> None:
                self._started = True

            async def stop(self) -> None:
                self._started = False

            def is_started(self) -> bool:
                return self._started

        with (
            patch.object(push, "async_get_clientsession", return_value=MagicMock()),
            patch.object(push, "_ResilientFcmPushClient", FakeFcmClient),
        ):
            listener = push.BuildingLinkPushListener(
                hass,
                client,
                on_push=lambda: refreshes.append(True),
                on_credentials_updated=persisted.append,
            )
            with self.assertLogs("custom_components.buildinglink.push", level="INFO") as logs:
                started = await listener.async_start()
                captured["callback"](
                    {"notification": {"title": "New Package", "body": "UPS delivered"}},
                    "pid-42",
                    None,
                )
                await listener.async_stop()

        self.assertTrue(started)
        self.assertTrue(listener.is_registered)
        self.assertEqual(listener.notifications_received, 1)
        self.assertIsNotNone(listener.last_notification_utc)
        self.assertIsNone(listener.last_error)
        self.assertEqual(refreshes, [True])
        self.assertEqual(len(persisted), 1)
        self.assertEqual(push.extract_fcm_token(persisted[0]), "fcm-tok-abc")
        client.async_register_push_device.assert_awaited_once_with("fcm-tok-abc", active=True)
        self.assertTrue(any("push notification received" in m for m in logs.output))
        self.assertTrue(any("pid-42" in m for m in logs.output))

    async def test_push_listener_startup_failure_falls_back_gracefully(self) -> None:
        hass = MagicMock()
        client = MagicMock()
        client.device_id = "dev-uuid-1"
        client.async_register_push_device = AsyncMock(
            side_effect=BuildingLinkConnectionError("push API down")
        )
        stopped = False

        class FakeFcmClient:
            def __init__(self, **_kwargs):
                self.run_state = type("State", (), {"name": "CREATED"})()

            async def checkin_or_register(self) -> str:
                return "fcm-tok-xyz"

            async def start(self) -> None:
                raise AssertionError("start should not be called if registration failed")

            async def stop(self) -> None:
                nonlocal stopped
                stopped = True

            def is_started(self) -> bool:
                return False

        with (
            patch.object(push, "async_get_clientsession", return_value=MagicMock()),
            patch.object(push, "_ResilientFcmPushClient", FakeFcmClient),
        ):
            listener = push.BuildingLinkPushListener(
                hass,
                client,
                on_push=lambda: None,
            )
            with self.assertLogs("custom_components.buildinglink.push", level="WARNING") as logs:
                started = await listener.async_start()

        self.assertFalse(started)
        self.assertFalse(listener.is_registered)
        self.assertTrue(stopped)
        self.assertIn("push API down", listener.last_error or "")
        self.assertTrue(any("continuing with 0:05:00 polling" in m for m in logs.output))

    async def test_resilient_fcm_decrypts_unpadded_multi_param_webpush_headers(self) -> None:
        import base64
        import os

        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        import http_ece

        # Generate receiver (subscriber) and sender P-256 keys + auth secret.
        recv_priv = ec.generate_private_key(ec.SECP256R1())
        recv_der = recv_priv.private_bytes(
            serialization.Encoding.DER,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        recv_pub = recv_priv.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
        sender_priv = ec.generate_private_key(ec.SECP256R1())
        sender_pub = sender_priv.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
        auth_secret = os.urandom(16)
        salt = os.urandom(16)
        plaintext = json.dumps(
            {"notification": {"title": "Package Delivered", "body": "Amazon"}}
        ).encode("utf-8")

        encrypted = http_ece.encrypt(
            plaintext,
            salt=salt,
            private_key=sender_priv,
            dh=recv_pub,
            auth_secret=auth_secret,
            version="aesgcm",
        )

        # Build unpadded base64url strings (87 chars for 65B P-256 key, 22 chars for 16B salt)
        # with extra ';' parameters that previously triggered Incorrect padding in 0.4.5.
        dh_unpadded = base64.urlsafe_b64encode(sender_pub).rstrip(b"=").decode("ascii")
        salt_unpadded = base64.urlsafe_b64encode(salt).rstrip(b"=").decode("ascii")
        self.assertEqual(len(dh_unpadded) % 4, 3)
        self.assertEqual(len(salt_unpadded) % 4, 2)

        creds = {
            "gcm": {"app_id": "wp:test"},
            "keys": {
                "private": base64.urlsafe_b64encode(recv_der).rstrip(b"=").decode("ascii"),
                "secret": base64.urlsafe_b64encode(auth_secret).rstrip(b"=").decode("ascii"),
            },
        }
        received: list[tuple[dict, str]] = []
        client = push._ResilientFcmPushClient(
            callback=lambda obj, pid, _ctx: received.append((obj, pid)),
            fcm_config=MagicMock(),
            credentials=creds,
        )

        kv = lambda k, v: type("KV", (), {"key": k, "value": v})()  # noqa: E731
        msg = type(
            "Msg",
            (),
            {
                "persistent_id": "pid-99",
                "raw_data": encrypted,
                "app_data": [
                    kv("crypto-key", f"p256ecdsa=extra;dh={dh_unpadded}"),
                    kv("encryption", f"salt={salt_unpadded};rs=4096"),
                ],
            },
        )()

        client._handle_data_message(msg)

        self.assertEqual(len(received), 1)
        self.assertEqual(received[0][1], "pid-99")
        self.assertEqual(received[0][0]["notification"]["title"], "Package Delivered")

    async def test_resilient_fcm_survives_corrupt_payload_and_still_notifies(self) -> None:
        received: list[tuple[dict, str]] = []
        client = push._ResilientFcmPushClient(
            callback=lambda obj, pid, _ctx: received.append((obj, pid)),
            fcm_config=MagicMock(),
            credentials={"keys": {"private": "bad", "secret": "bad"}},
        )
        kv = lambda k, v: type("KV", (), {"key": k, "value": v})()  # noqa: E731
        msg = type(
            "Msg",
            (),
            {
                "persistent_id": "pid-bad",
                "raw_data": b"not-valid-ciphertext",
                "app_data": [
                    kv("crypto-key", "dh=AAAA"),
                    kv("encryption", "salt=BBBB"),
                ],
            },
        )()

        with self.assertLogs("custom_components.buildinglink.push", level="WARNING") as logs:
            client._handle_data_message(msg)

        self.assertEqual(len(received), 1)
        self.assertEqual(received[0][1], "pid-bad")
        self.assertIn("decryption_error", received[0][0])
        self.assertTrue(any("Failed to decrypt BuildingLink FCM payload" in m for m in logs.output))

    async def test_push_listener_auto_recovery_and_intentional_stop(self) -> None:
        hass = MagicMock()
        client = MagicMock()
        client.device_id = "dev-uuid-1"
        client.async_register_push_device = AsyncMock()

        created: list[object] = []

        class FakeFcmClient:
            def __init__(self, **_kwargs):
                self.run_state = type("State", (), {"name": "STARTED"})()
                self.stopped = False
                created.append(self)

            async def checkin_or_register(self) -> str:
                return "fcm-tok-rec"

            async def start(self) -> None:
                pass

            async def stop(self) -> None:
                self.stopped = True
                self.run_state = type("State", (), {"name": "STOPPED"})()

            def is_started(self) -> bool:
                return self.run_state.name == "STARTED"

        with (
            patch.object(push, "async_get_clientsession", return_value=MagicMock()),
            patch.object(push, "_ResilientFcmPushClient", FakeFcmClient),
            patch.object(push.time, "monotonic", side_effect=[100.0, 150.0, 500.0, 500.0]),
        ):
            listener = push.BuildingLinkPushListener(
                hass,
                client,
                on_push=lambda: None,
            )
            await listener.async_start()
            self.assertEqual(len(created), 1)

            # Simulate unexpected MCS termination.
            created[0].run_state = type("State", (), {"name": "STOPPED"})()

            # Within cooldown (150 - 100 < 300): should not restart yet.
            await listener.async_ensure_running()
            self.assertEqual(len(created), 1)

            # After cooldown (500 - 100 >= 300): recovers and creates a new client.
            await listener.async_ensure_running()
            self.assertEqual(len(created), 2)
            self.assertTrue(created[0].stopped)

            # Intentional stop (unload/shutdown) must prevent subsequent auto-recovery.
            await listener.async_stop()
            await listener.async_ensure_running()
            self.assertEqual(len(created), 2)


class TestIntegrationLifecycle(unittest.IsolatedAsyncioTestCase):
    """Tests for async_setup_entry, async_unload_entry, and async_remove_entry."""

    async def test_setup_unload_and_shutdown_lifecycle(self) -> None:
        hass = MagicMock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        entry = _mock_entry()

        created_tasks: list = []

        def _capture_task(coro, **_kwargs):
            created_tasks.append(coro)
            return MagicMock()

        hass.async_create_task.side_effect = _capture_task

        stop_listeners: list = []

        def _listen_once(event_type, callback):
            stop_listeners.append((event_type, callback))
            return MagicMock()

        hass.bus.async_listen_once.side_effect = _listen_once

        captured_client_kwargs: dict = {}
        captured_push_kwargs: dict = {}

        mock_client = MagicMock()
        mock_client.async_get_packages = AsyncMock(return_value=[])
        mock_push = MagicMock()
        mock_push.async_start = AsyncMock(return_value=True)
        mock_push.async_stop = AsyncMock()
        mock_push.async_ensure_running = AsyncMock()

        def _fake_client(*_args, **kwargs):
            captured_client_kwargs.update(kwargs)
            return mock_client

        def _fake_push(*_args, **kwargs):
            captured_push_kwargs.update(kwargs)
            return mock_push

        with (
            patch.object(integration, "async_get_clientsession", return_value=MagicMock()),
            patch.object(integration, "BuildingLinkClient", side_effect=_fake_client),
            patch.object(integration, "BuildingLinkPushListener", side_effect=_fake_push),
            patch("homeassistant.helpers.frame.report_usage"),
        ):
            ok = await integration.async_setup_entry(hass, entry)

        self.assertTrue(ok)
        self.assertIs(entry.runtime_data.push_listener, mock_push)
        mock_push.async_start.assert_awaited_once()
        hass.config_entries.async_forward_entry_setups.assert_awaited_once_with(
            entry, integration.PLATFORMS
        )

        # Verify refresh_token and fcm_credentials persistence callbacks skip no-ops and save updates.
        captured_client_kwargs["on_refresh_token"]("rt-1")
        hass.config_entries.async_update_entry.assert_not_called()
        captured_client_kwargs["on_refresh_token"]("rt-2")
        self.assertEqual(
            hass.config_entries.async_update_entry.call_args.kwargs["data"][CONF_REFRESH_TOKEN],
            "rt-2",
        )

        new_creds = {"fcm": {"registration": {"token": "tok-1"}}}
        captured_push_kwargs["on_credentials_updated"](new_creds)
        self.assertEqual(
            hass.config_entries.async_update_entry.call_args.kwargs["data"][CONF_FCM_CREDENTIALS],
            new_creds,
        )

        # Verify push callback schedules coordinator refresh.
        entry.runtime_data.async_request_refresh = AsyncMock()
        captured_push_kwargs["on_push"]()
        self.assertEqual(len(created_tasks), 1)
        await created_tasks[0]
        entry.runtime_data.async_request_refresh.assert_awaited_once()

        # Verify EVENT_HOMEASSISTANT_STOP handler stops push listener.
        self.assertEqual(stop_listeners[0][0], EVENT_HOMEASSISTANT_STOP)
        await stop_listeners[0][1](MagicMock())
        self.assertEqual(mock_push.async_stop.await_count, 1)

        # Verify async_unload_entry unloads platforms and stops push listener.
        unloaded = await integration.async_unload_entry(hass, entry)
        self.assertTrue(unloaded)
        self.assertEqual(mock_push.async_stop.await_count, 2)

    async def test_remove_entry_deactivates_only_when_token_present(self) -> None:
        hass = MagicMock()
        entry_no_fcm = _mock_entry()
        with patch.object(integration, "BuildingLinkClient") as client_cls:
            await integration.async_remove_entry(hass, entry_no_fcm)
        client_cls.assert_not_called()

        entry = _mock_entry()
        entry.data[CONF_FCM_CREDENTIALS] = {"fcm": {"registration": {"token": "tok-rm"}}}
        mock_client = MagicMock()
        mock_client.device_id = "dev-uuid-1"
        mock_client.async_register_push_device = AsyncMock()

        with (
            patch.object(integration, "async_get_clientsession", return_value=MagicMock()),
            patch.object(integration, "BuildingLinkClient", return_value=mock_client),
        ):
            await integration.async_remove_entry(hass, entry)

        mock_client.async_register_push_device.assert_awaited_once_with("tok-rm", active=False)


if __name__ == "__main__":
    unittest.main()
