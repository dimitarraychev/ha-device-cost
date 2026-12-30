"""Config, options and device flows for Device Cost Tracker."""
from __future__ import annotations

from typing import Any

try:  # Home Assistant 2026.10+ validates with probatio (API compatible with voluptuous)
    import probatio as vol
except ImportError:  # pragma: no cover
    import voluptuous as vol

from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, CONF_NAME, STATE_OFF
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import device_registry as dr, entity_registry as er, selector

from .const import (
    ACCUMULATING_SENSORS,
    CALCULATION_SENSORS,
    CONF_ADVANCED,
    CONF_CALCULATION_SENSORS,
    CONF_COST_ENTITY,
    CONF_COST_SENSORS,
    CONF_CURRENCY,
    CONF_DASHBOARD,
    CONF_DEVICE_ID,
    CONF_ENERGY_ENTITY,
    CONF_FIXED_PRICE,
    CONF_METHOD,
    CONF_OFF_ENTITY,
    CONF_OFF_STATES,
    CONF_POWER_ENTITY,
    CONF_PRICE_ENTITY,
    CONF_PRICE_MODE,
    CONF_SENSORS,
    CONF_SOURCE,
    CONF_TOTAL_SENSORS,
    CONF_UPDATE_INTERVAL,
    CONF_USE_OFF,
    COST_SENSORS,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    METHOD_LEFT,
    METHODS,
    POWER_SENSORS,
    PRICE_ENTITY,
    PRICE_FIXED,
    PRICE_MODES,
    PRICE_SHARED,
    SUBENTRY_TYPE,
)
from .scan import SOURCE_ORDER, ScanResult, Source, async_scan_device
from .util import area_name, read_number

def _price_entity_selector() -> selector.EntitySelector:
    return selector.EntitySelector(selector.EntitySelectorConfig(domain=["sensor", "input_number", "number"]))


def _fixed_price_selector() -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(min=0, step="any", mode=selector.NumberSelectorMode.BOX)
    )


def _list_selector(options: list[str], translation_key: str, *, multiple: bool = False) -> selector.SelectSelector:
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options,
            multiple=multiple,
            sort=False,
            translation_key=translation_key,
            mode=selector.SelectSelectorMode.LIST,
        )
    )


# -- service entry: the shared electricity price ----------------------------
def _price_schema(hass: HomeAssistant) -> vol.Schema:
    return vol.Schema(
        {
            vol.Optional(CONF_PRICE_ENTITY): _price_entity_selector(),
            vol.Optional(CONF_FIXED_PRICE): _fixed_price_selector(),
            vol.Required(CONF_CURRENCY, default=hass.config.currency): selector.TextSelector(),
            vol.Optional(CONF_TOTAL_SENSORS, default=COST_SENSORS): _list_selector(
                COST_SENSORS, "cost_sensors", multiple=True
            ),
            vol.Required(CONF_DASHBOARD, default=True): selector.BooleanSelector(),
        }
    )


def _validate_price(data: dict[str, Any]) -> dict[str, str]:
    if not data.get(CONF_PRICE_ENTITY) and data.get(CONF_FIXED_PRICE) is None:
        return {"base": "no_price"}
    return {}


class DeviceCostConfigFlow(ConfigFlow, domain=DOMAIN):
    """Creates the single service entry; devices are added as subentries."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate_price(user_input)
            if not errors:
                return self.async_create_entry(title="Device Cost Tracker", data={}, options=user_input)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(_price_schema(self.hass), user_input),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return PriceOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry: ConfigEntry) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_TYPE: DeviceSubentryFlow}


class PriceOptionsFlow(OptionsFlow):
    """Change the shared electricity price."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate_price(user_input)
            if not errors:
                return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                _price_schema(self.hass), user_input if user_input is not None else self.config_entry.options
            ),
            errors=errors,
        )


# -- devices ------------------------------------------------------------------
class DeviceSubentryFlow(ConfigSubentryFlow):
    """Add one device: pick it -> it is scanned -> sensors and price.

    The cog scans the same device again and opens the last step with the current choices.
    """

    def __init__(self) -> None:
        self._device_id: str = ""
        self._scan = ScanResult()
        self._settings: dict[str, Any] = {}
        self._current: dict[str, Any] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        placeholders = {"device": "", "entities": ""}
        if user_input is not None:
            self._device_id = user_input[CONF_DEVICE_ID]
            scan = await async_scan_device(self.hass, self._device_id)
            used = self._used_elsewhere()
            free = [s for s in scan.sources if s.entity_id not in used]
            if free:
                scan.sources = free
                self._scan = scan
                return await self.async_step_settings()
            errors["base"] = "already_tracked" if scan.sources else "disabled" if scan.disabled else "not_possible"
            placeholders = {"device": self._device_name(), "entities": ", ".join(scan.disabled)}
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Required(CONF_DEVICE_ID): selector.DeviceSelector()}), user_input
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        self._current = dict(self._get_reconfigure_subentry().data)
        in_use = [(key, self._current[key]) for key in SOURCE_ORDER if self._current.get(key)]
        # The sources may have moved to another device since.
        reg_entry = er.async_get(self.hass).async_get(self._current_source())
        self._device_id = (reg_entry.device_id if reg_entry else None) or self._current.get(CONF_DEVICE_ID, "")
        self._scan = await async_scan_device(self.hass, self._device_id)
        used = self._used_elsewhere()
        self._scan.sources = [s for s in self._scan.sources if s.entity_id not in used]
        known = {s.entity_id for s in self._scan.sources}
        # What is used now stays available, even if the scan would no longer suggest it.
        self._scan.sources += [
            Source(key, entity_id, self._entity_name(entity_id), 0)
            for key, entity_id in in_use
            if entity_id not in known
        ]
        self._scan.off_entity = self._current.get(CONF_OFF_ENTITY) or self._scan.off_entity
        return await self.async_step_settings()

    async def async_step_settings(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            self._settings = {**user_input, **user_input.get(CONF_ADVANCED, {})}
            if user_input.get(CONF_PRICE_MODE, PRICE_SHARED) != PRICE_SHARED:
                return await self.async_step_price()
            return self._async_finish({})

        reconfigure = self.source == SOURCE_RECONFIGURE
        name = self._get_reconfigure_subentry().title if reconfigure else self._suggest_name()
        source = self._current_source() or self._scan.sources[0].entity_id
        current = self._current.get(CONF_SENSORS, COST_SENSORS)
        has_power = self._scan.best(CONF_POWER_ENTITY) is not None

        fields: dict[Any, Any] = {
            vol.Required(CONF_NAME, default=name): selector.TextSelector(),
            vol.Required(CONF_SOURCE, default=source): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=s.entity_id, label=self._describe(s))
                        for s in self._scan.sources
                    ],
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
        }
        if has_power and self._scan.off_entity:
            use_off = bool(self._current.get(CONF_OFF_ENTITY)) if reconfigure else True
            fields[vol.Required(CONF_USE_OFF, default=use_off)] = selector.BooleanSelector()
        fields[vol.Optional(CONF_COST_SENSORS, default=[s for s in COST_SENSORS if s in current])] = _list_selector(
            COST_SENSORS, "cost_sensors", multiple=True
        )
        if any(s.key != CONF_COST_ENTITY for s in self._scan.sources):
            fields[vol.Required(CONF_PRICE_MODE, default=self._current_price_mode())] = _list_selector(
                PRICE_MODES, "price_mode"
            )

        calculation = self._available_calculation_sensors()
        advanced: dict[Any, Any] = {
            vol.Optional(CONF_CALCULATION_SENSORS, default=[s for s in calculation if s in current]): _list_selector(
                calculation, "calculation_sensors", multiple=True
            )
        }
        if has_power:
            method = self._current.get(CONF_METHOD, METHOD_LEFT)
            advanced[vol.Required(CONF_METHOD, default=method)] = _list_selector(METHODS, "method")
        interval = self._current.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)
        advanced[vol.Required(CONF_UPDATE_INTERVAL, default=interval)] = selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=1, max=60, step=1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="min"
            )
        )
        fields[vol.Required(CONF_ADVANCED)] = section(vol.Schema(advanced), {"collapsed": True})
        off_entity = self._scan.off_entity
        return self.async_show_form(
            step_id="settings",
            data_schema=vol.Schema(fields),
            description_placeholders={
                "device": self._device_name(),
                "off_entity": self._entity_name(off_entity) if off_entity else "",
            },
        )

    async def async_step_price(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """The device's own price: a sensor or a fixed value."""
        if user_input is not None:
            return self._async_finish(user_input)
        if self._settings[CONF_PRICE_MODE] == PRICE_ENTITY:
            schema = vol.Schema({vol.Required(CONF_PRICE_ENTITY): _price_entity_selector()})
        else:
            schema = vol.Schema({vol.Required(CONF_FIXED_PRICE): _fixed_price_selector()})
        return self.async_show_form(
            step_id="price", data_schema=self.add_suggested_values_to_schema(schema, self._current)
        )

    # -- helpers ---------------------------------------------------------
    def _used_elsewhere(self) -> set[str]:
        """Entities other tracked devices already calculate from: never count twice."""
        own_id = self._get_reconfigure_subentry().subentry_id if self.source == SOURCE_RECONFIGURE else None
        return {
            subentry.data[key]
            for subentry in self._get_entry().subentries.values()
            if subentry.subentry_id != own_id
            for key in SOURCE_ORDER
            if subentry.data.get(key)
        }

    def _current_source(self) -> str:
        """The entity the cost is calculated from now ("" for a new device)."""
        order = (CONF_COST_ENTITY, CONF_ENERGY_ENTITY, CONF_POWER_ENTITY)
        return next((self._current[key] for key in order if self._current.get(key)), "")

    def _device_name(self) -> str:
        device = dr.async_get(self.hass).async_get(self._device_id)
        return (device and (device.name_by_user or device.name)) or "Device"

    def _suggest_name(self) -> str:
        """The device's name with its room, because several rooms can have a "Radiator"."""
        name, area = self._device_name(), area_name(self.hass, self._device_id)
        return name if not area or area.lower() in name.lower() else f"{area} {name}"

    def _entity_name(self, entity_id: str) -> str:
        reg_entry = er.async_get(self.hass).async_get(entity_id)
        state = self.hass.states.get(entity_id)
        own_name = (reg_entry.name or reg_entry.original_name) if reg_entry else None
        return own_name or (state.name if state else entity_id)

    def _describe(self, source: Source) -> str:
        """For example: Energy (96.19 kWh)."""
        state = self.hass.states.get(source.entity_id)
        value = read_number(state)
        if state is None or value is None:
            return source.name
        unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) or ""
        return f"{source.name} ({value:g} {unit})".replace(" )", ")")

    def _available_calculation_sensors(self) -> list[str]:
        """The steps in between that exist for what this device provides."""
        has_power = self._scan.best(CONF_POWER_ENTITY) is not None
        has_energy = has_power or self._scan.best(CONF_ENERGY_ENTITY) is not None
        return [
            key
            for key in CALCULATION_SENSORS
            if (has_power if key in POWER_SENSORS else has_energy or ACCUMULATING_SENSORS[key][0] == "cost")
        ]

    def _current_price_mode(self) -> str:
        if self._current.get(CONF_PRICE_ENTITY):
            return PRICE_ENTITY
        return PRICE_FIXED if self._current.get(CONF_FIXED_PRICE) is not None else PRICE_SHARED

    def _sources(self) -> dict[str, str]:
        """The chosen source, plus what gives the live values beside it."""
        chosen = next(s for s in self._scan.sources if s.entity_id == self._settings[CONF_SOURCE])
        sources = {chosen.key: chosen.entity_id}
        if chosen.key != CONF_POWER_ENTITY and (power := self._scan.best(CONF_POWER_ENTITY)):
            sources[CONF_POWER_ENTITY] = power
        if chosen.key == CONF_COST_ENTITY and (energy := self._scan.best(CONF_ENERGY_ENTITY)):
            sources[CONF_ENERGY_ENTITY] = energy
        return sources

    def _async_finish(self, price: dict[str, Any]) -> SubentryFlowResult:
        settings = self._settings
        data: dict[str, Any] = {
            CONF_DEVICE_ID: self._device_id,
            **self._sources(),
            **price,
            CONF_SENSORS: [*settings.get(CONF_COST_SENSORS, []), *settings.get(CONF_CALCULATION_SENSORS, [])],
            CONF_METHOD: settings.get(CONF_METHOD, METHOD_LEFT),
            CONF_UPDATE_INTERVAL: int(settings[CONF_UPDATE_INTERVAL]),
        }
        if settings.get(CONF_USE_OFF) and self._scan.off_entity:
            data[CONF_OFF_ENTITY] = self._scan.off_entity
            data[CONF_OFF_STATES] = [STATE_OFF]
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_and_abort(
                self._get_entry(), self._get_reconfigure_subentry(), title=settings[CONF_NAME], data=data
            )
        return self.async_create_entry(title=settings[CONF_NAME], data=data)
