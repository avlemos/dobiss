from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SCAN_INTERVAL
from .const import DOMAIN, DEFAULT_PORT, DEFAULT_SCAN_INTERVAL, MIN_SCAN_INTERVAL
from .dobiss import async_can_connect
import voluptuous as vol

# Config GUI
from homeassistant.core import callback

# Options Flow is registered on the ConfigFlow class
class DobissConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """The config flow for the Dobiss Domotics integration."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        return await setupStep(self, user_input, True, "user")

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return DobissOptionsFlowHandler()


class DobissOptionsFlowHandler(config_entries.OptionsFlow):
    """Handle the Dobiss options flow.

    Do not assign self.config_entry in __init__: since HA 2024.11 it is a
    read-only property that only resolves after the flow is initialized.
    """

    async def async_step_init(self, user_input=None):
        errors = {}

        if user_input is not None:
            # Verify the controller is reachable before saving new connection params
            if await async_can_connect(user_input[CONF_HOST], user_input[CONF_PORT]):
                # Store options (do not modify data here)
                return self.async_create_entry(title="", data={
                    CONF_HOST: user_input[CONF_HOST],
                    CONF_PORT: user_input[CONF_PORT],
                    CONF_SCAN_INTERVAL: user_input[CONF_SCAN_INTERVAL],
                })
            errors["base"] = "invalid_host"

        # Defaults: prefer submitted input (on validation error), then existing
        # options, then data, then global defaults
        def _current(key, default):
            if user_input is not None and key in user_input:
                return user_input[key]
            return self.config_entry.options.get(
                key, self.config_entry.data.get(key, default)
            )

        data_schema = {
            vol.Required(CONF_HOST, default=_current(CONF_HOST, "")): str,
            vol.Optional(CONF_PORT, default=_current(CONF_PORT, DEFAULT_PORT)): int,
            vol.Optional(CONF_SCAN_INTERVAL, default=_current(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)): vol.All(int, vol.Range(min=MIN_SCAN_INTERVAL)),
        }
        return self.async_show_form(step_id="init", data_schema=vol.Schema(data_schema), errors=errors)


def _config_schema(host=None, port=DEFAULT_PORT, scan=DEFAULT_SCAN_INTERVAL):
    """Build the config form schema, optionally pre-filling submitted values."""
    schema = {}
    if host is None:
        schema[vol.Required(CONF_HOST)] = str
    else:
        schema[vol.Required(CONF_HOST, default=host)] = str
    schema[vol.Optional(CONF_PORT, default=port)] = int
    schema[vol.Optional(CONF_SCAN_INTERVAL, default=scan)] = vol.All(int, vol.Range(min=MIN_SCAN_INTERVAL))
    return vol.Schema(schema)


async def setupStep(flow, user_input, check_unique=True, step_name="user"):
    # Not filled in yet: show an empty form
    if user_input is None:
        return flow.async_show_form(step_id=step_name, data_schema=_config_schema())

    # Don't configure the same controler twice
    if check_unique:
        await flow.async_set_unique_id(f"dobiss-{user_input[CONF_HOST]}")
        flow._abort_if_unique_id_configured()

    # Verify the controller is reachable and answers like a Dobiss before saving
    if await async_can_connect(user_input[CONF_HOST], user_input[CONF_PORT]):
        return flow.async_create_entry(
            title=f"{user_input[CONF_HOST]}:{user_input[CONF_PORT]}",
            data={
                "host": user_input[CONF_HOST],
                "port": user_input[CONF_PORT],
                "scan_interval": user_input[CONF_SCAN_INTERVAL]
            }
        )

    # Validation failed: re-show the form with the submitted values pre-filled
    return flow.async_show_form(
        step_id=step_name,
        data_schema=_config_schema(
            host=user_input[CONF_HOST],
            port=user_input[CONF_PORT],
            scan=user_input[CONF_SCAN_INTERVAL],
        ),
        errors={"base": "invalid_host"},
    )
