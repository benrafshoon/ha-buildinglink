"""Config, reauth, and reconfigure flows for BuildingLink."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any
import uuid

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import async_auth_session
from .api import BuildingLinkAuthError, BuildingLinkClient, BuildingLinkError
from .const import (
    CONF_DEVICE_ID,
    CONF_PROPERTY_NAME,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

_CREDENTIALS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): TextSelector(
            TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="username")
        ),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD, autocomplete="current-password"
            )
        ),
    }
)


def _build_entry_title(username: str, metadata: dict[str, str]) -> str:
    """Choose a descriptive config entry title."""
    if prop := metadata.get("property_name"):
        return prop
    return f"BuildingLink ({username})"


def _build_entry_data(
    username: str,
    password: str,
    device_id: str,
    metadata: dict[str, str],
    refresh_token: str | None,
) -> dict[str, Any]:
    """Assemble config entry data/update dictionary from validated credentials."""
    data: dict[str, Any] = {
        CONF_USERNAME: username,
        CONF_PASSWORD: password,
        CONF_DEVICE_ID: device_id,
    }
    if refresh_token:
        data[CONF_REFRESH_TOKEN] = refresh_token
    if prop := metadata.get("property_name"):
        data[CONF_PROPERTY_NAME] = prop
    return data


class BuildingLinkConfigFlow(ConfigFlow, domain=DOMAIN):  # type: ignore[call-arg]
    """Handle config, reauth, and reconfigure flows for BuildingLink."""

    VERSION = 1

    async def _async_validate_credentials(
        self,
        username: str,
        password: str,
        device_id: str,
    ) -> tuple[dict[str, str], str | None]:
        """Validate credentials against BuildingLink and return (metadata, refresh_token)."""
        client = BuildingLinkClient(
            async_get_clientsession(self.hass),
            username,
            password,
            device_id=device_id,
            auth_session_factory=lambda: async_auth_session(self.hass),
        )
        metadata = await client.async_validate()
        return metadata, client.refresh_token

    async def _async_try_validate(
        self,
        username: str,
        password: str,
        device_id: str,
        log_context: str,
    ) -> tuple[dict[str, str] | None, str | None, dict[str, str]]:
        """Validate credentials and map exceptions to config flow error keys."""
        try:
            metadata, refresh_token = await self._async_validate_credentials(
                username, password, device_id
            )
        except BuildingLinkAuthError:
            return None, None, {"base": "invalid_auth"}
        except BuildingLinkError:
            return None, None, {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected error during BuildingLink %s", log_context)
            return None, None, {"base": "unknown"}
        return metadata, refresh_token, {}

    async def _async_verify_unique_id_match(
        self,
        username: str,
        metadata: dict[str, str],
    ) -> None:
        """Ensure reauth/reconfigure credentials belong to the same account."""
        unique_id = metadata.get("account_id") or username.lower()
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_mismatch(reason="wrong_account")

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle initial setup via the Home Assistant UI."""
        errors: dict[str, str] = {}

        if user_input is not None:
            username = user_input[CONF_USERNAME].strip()
            password = user_input[CONF_PASSWORD]
            device_id = str(uuid.uuid4())
            metadata, refresh_token, errors = await self._async_try_validate(
                username, password, device_id, "setup"
            )
            if metadata is not None:
                unique_id = metadata.get("account_id") or username.lower()
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()

                return self.async_create_entry(
                    title=_build_entry_title(username, metadata),
                    data=_build_entry_data(
                        username, password, device_id, metadata, refresh_token
                    ),
                )

        suggested = {CONF_USERNAME: user_input.get(CONF_USERNAME, "")} if user_input else {}
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                _CREDENTIALS_SCHEMA, suggested
            ),
            errors=errors,
        )

    async def _async_update_credentials_step(
        self,
        entry: ConfigEntry,
        step_id: str,
        user_input: dict[str, Any] | None,
        *,
        update_title: bool = False,
        description_placeholders: dict[str, str] | None = None,
    ) -> ConfigFlowResult:
        """Shared credential update handler for reauth_confirm and reconfigure."""
        errors: dict[str, str] = {}

        if user_input is not None:
            username = user_input[CONF_USERNAME].strip()
            password = user_input[CONF_PASSWORD]
            device_id = entry.data.get(CONF_DEVICE_ID) or str(uuid.uuid4())

            metadata, refresh_token, errors = await self._async_try_validate(
                username, password, device_id, step_id
            )
            if metadata is not None:
                await self._async_verify_unique_id_match(username, metadata)
                updates = _build_entry_data(
                    username, password, device_id, metadata, refresh_token
                )
                if update_title:
                    return self.async_update_reload_and_abort(
                        entry,
                        title=_build_entry_title(username, metadata),
                        data_updates=updates,
                    )
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates=updates,
                )

        existing_username = entry.data.get(CONF_USERNAME, "")
        suggested = {
            CONF_USERNAME: (
                user_input.get(CONF_USERNAME) if user_input else existing_username
            ),
        }
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                _CREDENTIALS_SCHEMA, suggested
            ),
            description_placeholders=description_placeholders,
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication when credentials become invalid."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm updated BuildingLink credentials."""
        reauth_entry = self._get_reauth_entry()
        return await self._async_update_credentials_step(
            reauth_entry,
            "reauth_confirm",
            user_input,
            description_placeholders={
                "username": reauth_entry.data.get(CONF_USERNAME, "")
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow updating BuildingLink credentials in place."""
        return await self._async_update_credentials_step(
            self._get_reconfigure_entry(),
            "reconfigure",
            user_input,
            update_title=True,
        )
