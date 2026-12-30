"""Helpers for Device Cost Tracker."""
from __future__ import annotations

from datetime import date, datetime
from math import isfinite

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter, PowerConverter

from .const import IGNORED_STATES


def read_number(state: State | None) -> float | None:
    """The numeric value of a state, or None."""
    if state is None or state.state in IGNORED_STATES:
        return None
    try:
        value = float(state.state)
    except ValueError:
        return None
    return value if isfinite(value) else None


def _read_converted(state: State | None, converter, unit: str) -> float | None:
    value = read_number(state)
    if value is None:
        return None
    source_unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) or unit
    if source_unit not in converter.VALID_UNITS:
        return None
    return converter.convert(value, source_unit, unit)


def read_watts(state: State | None) -> float | None:
    """Power in W. Without a unit, W is assumed. Small negative readings count as 0."""
    value = _read_converted(state, PowerConverter, UnitOfPower.WATT)
    return None if value is None else max(0.0, value)


def read_kwh(state: State | None) -> float | None:
    """Energy in kWh. Without a unit, kWh is assumed."""
    return _read_converted(state, EnergyConverter, UnitOfEnergy.KILO_WATT_HOUR)


def read_price(state: State | None) -> float | None:
    """Price per kWh. Understands units such as EUR/kWh and EUR/MWh."""
    value = read_number(state)
    if value is None:
        return None
    per = str(state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) or "").rpartition("/")[2].strip()
    if per in EnergyConverter.VALID_UNITS:
        # A price is "per unit", so it converts the other way round.
        return value / EnergyConverter.convert(1, per, UnitOfEnergy.KILO_WATT_HOUR)
    return value


def period_start(period: str, day: date) -> date:
    """First day of the period that contains `day`."""
    if period == "month":
        return day.replace(day=1)
    return day


def local_midnight(day: date) -> datetime:
    return dt_util.start_of_local_day(day)


def area_name(hass: HomeAssistant, device_id: str | None, entity_id: str | None = None) -> str | None:
    """The room of an entity, or else of its device, as it is set right now."""
    entity = er.async_get(hass).async_get(entity_id) if entity_id else None
    device = dr.async_get(hass).async_get(device_id) if device_id else None
    area_id = (entity and entity.area_id) or (device and device.area_id)
    area = ar.async_get(hass).async_get_area(area_id) if area_id else None
    return area.name if area else None


def remove_stale_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    subentry_id: str | None,
    platform_domain: str,
    expected: set[str | None],
) -> None:
    """Remove entities of one device (None: the totals) whose unique_id is not expected."""
    registry = er.async_get(hass)
    for reg in er.async_entries_for_config_entry(registry, entry.entry_id):
        if (
            reg.config_subentry_id == subentry_id
            and reg.domain == platform_domain
            and reg.unique_id not in expected
        ):
            registry.async_remove(reg.entity_id)
