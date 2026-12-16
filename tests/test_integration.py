"""Home Assistant integration tests (run inside a Home Assistant Python environment)."""

from __future__ import annotations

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

from custom_components.buildinglink import config_flow, coordinator, diagnostics, sensor
from custom_components.buildinglink.api import (
    BuildingLinkAuthError,
    BuildingLinkConnectionError,
    BuildingLinkRateLimitError,
    PackageItem,
)
from custom_components.buildinglink.const import (
    CONF_DEVICE_ID,
    CONF_PROPERTY_NAME,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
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
    entry.data = data if data is not None else {
        CONF_USERNAME: "resident",
        CONF_PASSWORD: "secret",
        CONF_DEVICE_ID: "dev-uuid-1",
        CONF_REFRESH_TOKEN: "rt-1",
        CONF_PROPERTY_NAME: "Example Towers",
    }
    entry.options = options if options is not None else {}
    return entry


class TestConfigFlow(unittest.IsolatedAsyncioTestCase):
    """Tests for user, reauth, reconfigure, and options flows."""

    def _make_flow(self, *, source: str = "user", entry: MagicMock | None = None):
        flow = config_flow.BuildingLinkConfigFlow()
        flow.hass = MagicMock()
        flow.context = {"source": source}
        if entry is not None:
            flow.context["entry_id"] = entry.entry_id
            flow.hass.config_entries.async_get_entry.return_value = entry
            flow.hass.config_entries.async_get_known_entry.return_value = entry
        flow.async_set_unique_id = AsyncMock()
        flow._abort_if_unique_id_configured = MagicMock()
        flow._abort_if_unique_id_mismatch = MagicMock()
        flow.async_update_reload_and_abort = MagicMock(
            return_value={"type": FlowResultType.ABORT, "reason": "reconfigure_successful"}
        )
        return flow

    async def test_user_flow_success(self) -> None:
        flow = self._make_flow()
        with patch.object(
            flow,
            "_async_validate_credentials",
            AsyncMock(return_value=({"account_id": "acct-1", "property_name": "Example Towers"}, "rt-new")),
        ):
            result = await flow.async_step_user(
                {CONF_USERNAME: "resident", CONF_PASSWORD: "pw"}
            )

        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY)
        self.assertEqual(result["title"], "Example Towers")
        self.assertEqual(result["data"][CONF_PROPERTY_NAME], "Example Towers")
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
            with patch.object(flow, "_async_validate_credentials", AsyncMock(side_effect=exc)):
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
        with patch.object(
            flow,
            "_async_validate_credentials",
            AsyncMock(return_value=({"account_id": "acct-1", "property_name": "Example Towers"}, "rt-2")),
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
        with patch.object(
            flow,
            "_async_validate_credentials",
            AsyncMock(return_value=({"account_id": "acct-1", "property_name": "Example Towers"}, "rt-3")),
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

    async def test_no_options_flow_for_polling(self) -> None:
        self.assertFalse(hasattr(config_flow, "BuildingLinkOptionsFlow"))
        self.assertNotIn("async_get_options_flow", config_flow.BuildingLinkConfigFlow.__dict__)


class TestCoordinatorEntitiesAndDiagnostics(unittest.IsolatedAsyncioTestCase):
    """Tests for coordinator, sensor, event entity, icons.json, and diagnostics."""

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

    async def test_sensor_chronological_latest_package_across_timezones(self) -> None:
        # 18:00-05:00 == 23:00Z, which is LATER than 20:00Z despite "18" < "20" lexicographically.
        earlier_utc = PackageItem(id="1", carrier="UPS", received_utc="2026-12-15T20:00:00Z")
        later_est = PackageItem(id="2", carrier="FedEx", received_utc="2026-12-15T18:00:00-05:00")
        coord, _, _ = self._make_coordinator(MagicMock())
        coord.data = [earlier_utc, later_est]

        s = sensor.BuildingLinkPackagesSensor(coord)
        self.assertEqual(s.extra_state_attributes["latest_package"]["id"], "2")

    async def test_sensor_icons_and_translations(self) -> None:
        self.assertEqual(sensor.PARALLEL_UPDATES, 0)
        self.assertEqual(sensor.BuildingLinkPackagesSensor._unrecorded_attributes, frozenset({"packages"}))
        self.assertNotIn("icon", sensor.BuildingLinkPackagesSensor.__dict__)

        pkg1 = PackageItem(id="1", carrier="UPS", received_utc="2026-12-15T18:00:00Z")
        pkg2 = PackageItem(id="2", carrier="FedEx", received_utc="2026-12-15T20:00:00Z")
        coord, _, _ = self._make_coordinator(MagicMock())
        coord.data = [pkg1, pkg2]

        s = sensor.BuildingLinkPackagesSensor(coord)
        self.assertEqual(s.native_value, 2)
        self.assertEqual(s.extra_state_attributes["latest_package"]["id"], "2")
        self.assertEqual(s.device_info.name, "Example Towers")

        pkg_root = Path(CONFIG_ROOT) / "custom_components/buildinglink"
        icons = json.loads((pkg_root / "icons.json").read_text())
        self.assertEqual(icons["entity"]["sensor"]["packages"]["range"]["0"], "mdi:package-variant")
        self.assertEqual(icons["entity"]["sensor"]["packages"]["range"]["1"], "mdi:package-variant-closed")
        self.assertNotIn("event", icons["entity"])

        strings = json.loads((pkg_root / "strings.json").read_text())
        en = json.loads((pkg_root / "translations/en.json").read_text())
        self.assertEqual(strings, en)

    async def test_diagnostics_redacts_sensitive_fields(self) -> None:
        pkg = PackageItem(
            id="1",
            carrier="UPS",
            location="Shelf B",
            tracking="1Z999AA10123456784",
            comment="Shelf B, 1Z999AA10123456784",
            received_utc="2026-12-15T18:00:00Z",
        )
        coord, hass, entry = self._make_coordinator(MagicMock())
        coord.data = [pkg]
        coord.last_update_success = True
        entry.runtime_data = coord

        diag = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
        self.assertEqual(diag["entry"]["title"], "**REDACTED**")
        self.assertEqual(diag["entry"]["data"][CONF_USERNAME], "**REDACTED**")
        self.assertEqual(diag["entry"]["data"][CONF_PASSWORD], "**REDACTED**")
        self.assertEqual(diag["entry"]["data"][CONF_REFRESH_TOKEN], "**REDACTED**")
        self.assertEqual(diag["entry"]["data"][CONF_DEVICE_ID], "**REDACTED**")
        self.assertEqual(diag["coordinator"]["packages"][0]["comment"], "**REDACTED**")
        self.assertEqual(diag["coordinator"]["packages"][0]["tracking"], "**REDACTED**")
        self.assertEqual(diag["coordinator"]["packages"][0]["carrier"], "UPS")


if __name__ == "__main__":
    unittest.main()
