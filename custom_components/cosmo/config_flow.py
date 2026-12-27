"""Config flows for Family Connection email codes and legacy passwords.

Supports multiple watches (add the integration again to add a second kid's
watch — the picker excludes watches already configured elsewhere) and
reconfiguring an existing entry to point at a different watch, e.g. after a
broken watch is replaced with a new one under a new FiLIP device_id.
"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import CosmoApiError, CosmoAuthError, CosmoClient
from .const import (
    BACKEND_FAMILY,
    BACKEND_LEGACY,
    CONF_BACKEND,
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_LOCATION_TIMEOUT_MINUTES,
    CONF_PASSWORD,
    CONF_SESSION,
    DEFAULT_LOCATION_TIMEOUT_MINUTES,
    DOMAIN,
)
from .family_api import (
    FamilyCaptchaError,
    FamilyConnectionClient,
    FamilyOtpError,
    FamilyRateLimitError,
    FamilyRetryState,
)

_LOGGER = logging.getLogger(__name__)


class CosmoOptionsFlow(OptionsFlow):
    """Configure the selected watch's maximum GPS fix age."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_LOCATION_TIMEOUT_MINUTES,
                    default=self.config_entry.options.get(
                        CONF_LOCATION_TIMEOUT_MINUTES, DEFAULT_LOCATION_TIMEOUT_MINUTES
                    ),
                ): vol.All(int, vol.Range(min=5, max=240))
            }
        )
        if user_input is not None:
            return self.async_create_entry(title="", data=schema(user_input))
        return self.async_show_form(step_id="init", data_schema=schema)


class CosmoConfigFlow(ConfigFlow, domain=DOMAIN):
    """Explicit backend selection, independent authentication and stable identities."""

    VERSION = 2

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> CosmoOptionsFlow:
        return CosmoOptionsFlow()

    def __init__(self) -> None:
        self._email: str | None = None
        self._password: str | None = None
        self._devices: list[dict[str, Any]] = []
        self._backend = BACKEND_LEGACY
        self._family_client: FamilyConnectionClient | None = None
        self._family_mode = "user"

    @callback
    def async_remove(self) -> None:
        """HA calls this on completion or explicit cancellation of a flow."""
        if self._family_client is not None:
            client, self._family_client = self._family_client, None
            self.hass.async_create_task(client.close(), "cosmo_flow_close")
        super().async_remove()

    async def _close_family(self) -> None:
        if self._family_client is not None:
            client, self._family_client = self._family_client, None
            await client.close()

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            self._backend = user_input[CONF_BACKEND]
            if self._backend == BACKEND_FAMILY:
                return await self.async_step_family_email()
            return await self.async_step_legacy()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_BACKEND, default=BACKEND_FAMILY): vol.In(
                        {
                            BACKEND_FAMILY: "Family Connection (email code)",
                            BACKEND_LEGACY: "Legacy Mission Control (password)",
                        }
                    )
                }
            ),
        )

    async def async_step_family_email(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            try:
                vol.Email()(email)
            except vol.Invalid:
                errors = {"base": "invalid_email"}
            else:
                # Keep the same client across retries: rate deadlines must survive.
                if self._family_client is None:
                    retry_state = None
                    if entry_id := self.context.get("entry_id"):
                        retry_state = self.hass.data.setdefault(DOMAIN, {}).setdefault(
                            entry_id, FamilyRetryState()
                        )
                    self._family_client = FamilyConnectionClient(
                        self.hass, retry_state=retry_state
                    )
                try:
                    await self._family_client.send_otp(email)
                except FamilyCaptchaError:
                    await self._close_family()
                    return self.async_abort(reason="captcha_required")
                except FamilyRateLimitError:
                    errors = {"base": "rate_limited"}
                except (CosmoApiError, CosmoAuthError):
                    errors = {"base": "cannot_connect"}
                else:
                    self._email = email
                    return await self.async_step_family_otp()
        return self.async_show_form(
            step_id="family_email",
            errors=errors,
            data_schema=vol.Schema(
                {vol.Required(CONF_EMAIL, default=self._email or ""): str}
            ),
        )

    async def async_step_family_otp(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        if self._family_client is None:
            return await self.async_step_family_email()
        if user_input is not None:
            code = user_input.pop("otp", "")
            try:
                if user_input.get("resend", False):
                    await self._family_client.send_otp(self._email)
                else:
                    await self._family_client.verify_otp(self._email, code)
                    self._devices = await self._family_client.get_devices()
                    if self._family_mode == "reauth":
                        entry = self._get_reauth_entry()
                        if not any(
                            str(d["id"]) == str(entry.data[CONF_DEVICE_ID])
                            for d in self._devices
                        ):
                            errors = {"base": "watch_not_found"}
                        else:
                            session = self._family_client.export_session()
                            await self._close_family()
                            return self.async_update_reload_and_abort(
                                entry,
                                data_updates={
                                    CONF_EMAIL: self._email,
                                    CONF_SESSION: session,
                                },
                            )
                    else:
                        entry = (
                            self._get_reconfigure_entry()
                            if self._family_mode == "reconfigure"
                            else None
                        )
                        claimed = self._other_entry_device_ids(
                            skip_entry_id=entry.entry_id if entry else None
                        )
                        devices = self._devices
                        self._devices = [
                            d for d in devices if str(d["id"]) not in claimed
                        ]
                        if not self._devices:
                            await self._close_family()
                            return self.async_abort(
                                reason="no_devices"
                                if not devices
                                else "all_devices_configured"
                            )
                        if entry:
                            return await self.async_step_reconfigure_device()
                        return await self.async_step_device()
            except FamilyCaptchaError:
                await self._close_family()
                return self.async_abort(reason="captcha_required")
            except FamilyRateLimitError:
                errors = {"base": "rate_limited"}
            except (FamilyOtpError, CosmoAuthError):
                errors = {"base": "invalid_otp"}
            except ValueError:
                errors = {"base": "invalid_otp_format"}
            except CosmoApiError:
                errors = {"base": "cannot_connect"}
            finally:
                code = None
        return self.async_show_form(
            step_id="family_otp",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Optional("otp"): selector.TextSelector(
                        selector.TextSelectorConfig(
                            type=selector.TextSelectorType.PASSWORD
                        )
                    ),
                    vol.Optional("resend", default=False): bool,
                }
            ),
        )

    async def _family_create(self, device) -> ConfigFlowResult:
        device_id = str(device["id"])
        unique_id = f"{BACKEND_FAMILY}:{device_id}"
        entry = (
            self._get_reconfigure_entry()
            if self._family_mode == "reconfigure"
            else None
        )
        claimed = self._other_entry_device_ids(
            skip_entry_id=entry.entry_id if entry else None
        )
        if device_id in claimed:
            await self._close_family()
            return self.async_abort(reason="already_configured")
        name = device.get("firstName") or "Cosmo Watch"
        data = {
            CONF_BACKEND: BACKEND_FAMILY,
            CONF_EMAIL: self._email,
            CONF_DEVICE_ID: device_id,
            "name": name,
            CONF_SESSION: self._family_client.export_session(),
        }
        await self._close_family()
        if entry:
            return self.async_update_reload_and_abort(
                entry, unique_id=unique_id, title=name, data=data
            )
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=name, data=data)

    async def _authenticate(
        self, email: str, password: str
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """Log in and list the account's watches. Returns (devices, errors)."""
        client = CosmoClient(async_get_clientsession(self.hass), email, password)
        try:
            await client.login()
            devices = await client.get_devices()
        except CosmoAuthError:
            return [], {"base": "invalid_auth"}
        except CosmoApiError:
            return [], {"base": "cannot_connect"}
        return devices, {}

    def _other_entry_device_ids(self, *, skip_entry_id: str | None = None) -> set[str]:
        """device_ids already claimed by other Cosmo entries."""
        return {
            str(entry.data[CONF_DEVICE_ID])
            for entry in self._async_current_entries()
            if entry.entry_id != skip_entry_id
            and entry.data.get(CONF_BACKEND, BACKEND_LEGACY) == self._backend
        }

    def _device_options(self, devices: list[dict[str, Any]]) -> dict[str, str]:
        return {str(d["id"]): d.get("firstName") or f"Watch {d['id']}" for d in devices}

    # --- initial setup: sign in, then pick a not-yet-configured watch -------

    async def async_step_legacy(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._email = user_input[CONF_EMAIL].strip().lower()
            self._password = user_input[CONF_PASSWORD]
            devices, errors = await self._authenticate(self._email, self._password)
            if not errors:
                already = self._other_entry_device_ids()
                self._devices = [d for d in devices if str(d["id"]) not in already]
                if not self._devices:
                    reason = "no_devices" if not devices else "all_devices_configured"
                    return self.async_abort(reason=reason)
                return await self.async_step_device()

        return self.async_show_form(
            step_id="legacy",
            data_schema=vol.Schema(
                {vol.Required(CONF_EMAIL): str, vol.Required(CONF_PASSWORD): str}
            ),
            errors=errors,
        )

    async def async_step_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if len(self._devices) == 1:
            return await self._create(self._devices[0])
        if user_input is not None:
            chosen = next(
                d for d in self._devices if str(d["id"]) == user_input[CONF_DEVICE_ID]
            )
            return await self._create(chosen)
        return self.async_show_form(
            step_id="device",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DEVICE_ID): vol.In(
                        self._device_options(self._devices)
                    )
                }
            ),
        )

    async def _create(self, device: dict[str, Any]) -> ConfigFlowResult:
        device_id = str(device["id"])
        if self._backend == BACKEND_FAMILY:
            return await self._family_create(device)
        await self.async_set_unique_id(device_id)
        self._abort_if_unique_id_configured()
        name = device.get("firstName") or "Cosmo Watch"
        return self.async_create_entry(
            title=name,
            data={
                CONF_BACKEND: BACKEND_LEGACY,
                CONF_EMAIL: self._email,
                CONF_PASSWORD: self._password,
                CONF_DEVICE_ID: device_id,
                "name": name,
                "model": device.get("hardwareName"),
            },
        )

    # --- reauthentication updates credentials only, never watch/entity identity ---

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        self._email = entry.data[CONF_EMAIL]
        if entry.data.get(CONF_BACKEND) == BACKEND_FAMILY:
            self._backend = BACKEND_FAMILY
            self._family_mode = "reauth"
            return await self.async_step_family_email()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip().lower()
            password = user_input[CONF_PASSWORD]
            devices, errors = await self._authenticate(email, password)
            if not errors:
                if not any(
                    str(d["id"]) == str(entry.data[CONF_DEVICE_ID]) for d in devices
                ):
                    errors = {"base": "watch_not_found"}
                else:
                    return self.async_update_reload_and_abort(
                        entry, data_updates={CONF_EMAIL: email, CONF_PASSWORD: password}
                    )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_EMAIL, default=self._email): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
        )

    # --- reconfigure: swap which watch an existing entry talks to (e.g. the
    # watch broke and got replaced) without losing entities/history, which
    # are keyed off entry_id, not device_id. See custom_components/cosmo/entity.py.

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        self._email = entry.data[CONF_EMAIL]
        if entry.data.get(CONF_BACKEND) == BACKEND_FAMILY:
            self._backend = BACKEND_FAMILY
            self._family_mode = "reconfigure"
            return await self.async_step_family_email()
        self._password = entry.data[CONF_PASSWORD]
        return await self.async_step_reconfigure_auth()

    async def async_step_reconfigure_auth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._email = user_input[CONF_EMAIL].strip().lower()
            self._password = user_input[CONF_PASSWORD]
            devices, errors = await self._authenticate(self._email, self._password)
            if not errors:
                if not devices:
                    return self.async_abort(reason="no_devices")
                self._devices = devices
                return await self.async_step_reconfigure_device()

        return self.async_show_form(
            step_id="reconfigure_auth",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_EMAIL, default=self._email): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
        )

    async def async_step_reconfigure_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        chosen: dict[str, Any] | None = None
        if user_input is not None:
            chosen = next(
                d for d in self._devices if str(d["id"]) == user_input[CONF_DEVICE_ID]
            )
        elif len(self._devices) == 1:
            chosen = self._devices[0]

        if chosen is not None:
            if self._backend == BACKEND_FAMILY:
                return await self._family_create(chosen)
            device_id = str(chosen["id"])
            claimed = self._other_entry_device_ids(skip_entry_id=entry.entry_id)
            if device_id in claimed:
                return self.async_abort(reason="already_configured")
            name = chosen.get("firstName") or entry.data.get("name") or "Cosmo Watch"
            return self.async_update_reload_and_abort(
                entry,
                unique_id=device_id,
                title=name,
                data={
                    CONF_BACKEND: BACKEND_LEGACY,
                    CONF_EMAIL: self._email,
                    CONF_PASSWORD: self._password,
                    CONF_DEVICE_ID: device_id,
                    "name": name,
                    "model": chosen.get("hardwareName"),
                },
            )

        return self.async_show_form(
            step_id="reconfigure_device",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DEVICE_ID): vol.In(
                        self._device_options(self._devices)
                    )
                }
            ),
        )
