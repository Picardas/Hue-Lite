"""Setup asks three things (home zone, dimmers, the Lights dashboard) and
finds or creates the role labels; the options flow can point each role at
another label."""

from typing import Any

import probatio as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers.selector import BooleanSelector, EntitySelector, EntitySelectorConfig, LabelSelector

from .const import CONF_DASHBOARD, CONF_DIMMERS, CONF_PRESENCE, DEFAULT_PRESENCE, DOMAIN, NAME, ROLES, label_option


def _schema(labels: bool) -> vol.Schema:
    fields: dict[Any, Any] = {}
    if labels:
        fields.update({vol.Required(label_option(role)): LabelSelector() for role in ROLES})
    fields[vol.Required(CONF_PRESENCE, default=DEFAULT_PRESENCE)] = EntitySelector(EntitySelectorConfig(domain="zone"))
    fields[vol.Required(CONF_DIMMERS, default=True)] = BooleanSelector()
    fields[vol.Required(CONF_DASHBOARD, default=True)] = BooleanSelector()
    return vol.Schema(fields)


@callback
def role_labels(hass: HomeAssistant) -> dict[str, str]:
    """Each role's label: an existing one with its usual id or name, or a new one."""
    registry = lr.async_get(hass)
    options: dict[str, str] = {}
    taken: set[str] = set()
    for role, (label_id, name, icon, color, description) in ROLES.items():
        by_id = registry.async_get_label(label_id)
        label = (
            by_id
            if by_id and by_id.label_id not in taken
            else next(
                (
                    lbl
                    for lbl in registry.async_list_labels()
                    if lbl.label_id not in taken and lbl.name.casefold() == name.casefold()
                ),
                None,
            )
        )
        if label is None:
            candidate = name
            suffix = 2
            while registry.async_get_label_by_name(candidate) is not None:
                candidate = f"{name} {suffix}"
                suffix += 1
            label = registry.async_create(candidate, icon=icon, color=color, description=description)
        taken.add(label.label_id)
        options[label_option(role)] = label.label_id
    return options


class HueLiteConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1
    MINOR_VERSION = 3

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title=NAME, data={}, options={**user_input, **role_labels(self.hass)})
        return self.async_show_form(step_id="user", data_schema=_schema(labels=False))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> HueLiteOptionsFlow:
        return HueLiteOptionsFlow()


class HueLiteOptionsFlow(OptionsFlowWithReload):
    """Changing the options reloads Hue-Lite with them."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(_schema(labels=True), self.config_entry.options),
        )
