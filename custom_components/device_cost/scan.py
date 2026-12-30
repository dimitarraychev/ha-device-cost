"""Find out from a device's own entities how its cost can be calculated."""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant, split_entity_id
from homeassistant.helpers import entity_registry as er
from homeassistant.loader import IntegrationNotFound, async_get_integration
from homeassistant.util.unit_conversion import EnergyConverter, PowerConverter

from .const import CONF_COST_ENTITY, CONF_ENERGY_ENTITY, CONF_POWER_ENTITY, DOMAIN
from .util import read_number

# Best first: a meter also counts while Home Assistant is down, and energy x price
# keeps one price for everything. A cost total of the device itself comes last.
SOURCE_ORDER = [CONF_ENERGY_ENTITY, CONF_POWER_ENTITY, CONF_COST_ENTITY]

# Words that mean "not what this device is using", in names, keys and entity ids.
_NOT_USAGE = {
    "saved", "saving", "savings", "difference", "delta", "last", "previous", "yesterday", "average", "avg",
    "min", "max", "minimum", "maximum", "peak", "limit", "rated", "nominal", "target", "forecast", "estimated",
    "remaining", "return", "returned", "export", "exported", "injected", "production", "produced", "generated",
    "solar", "pv", "battery", "discharge", "reactive", "apparent", "price", "tariff", "rate", "balance",
    "gas", "budget",
}  # fmt: skip
# Usable, but a plain running total is better.
_PARTIAL = {"today", "daily", "day", "week", "weekly", "month", "monthly", "year", "yearly", "hourly", "power"}

# Entities whose `off` tells that the device as a whole is off, in order of preference.
_OFF_DOMAINS = ["climate", "water_heater", "humidifier", "fan", "media_player"]


@dataclass(frozen=True)
class Source:
    """An entity the cost can be calculated from."""

    key: str  # which kind: one of SOURCE_ORDER
    entity_id: str
    name: str
    score: int


@dataclass
class ScanResult:
    """What a device offers."""

    sources: list[Source] = field(default_factory=list)  # best first
    disabled: list[str] = field(default_factory=list)  # would be usable, but are disabled
    off_entity: str | None = None
    entity_count: int = 0

    def best(self, key: str) -> str | None:
        return next((s.entity_id for s in self.sources if s.key == key), None)


def _words(*texts: str | None) -> set[str]:
    words: set[str] = set()
    for text in texts:
        if text:
            spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)  # camelCase keys
            words.update(w for w in re.split(r"[^a-z]+", spaced.lower()) if w)
    return words


def _kind(device_class: str | None, unit: str | None, state_class: str | None) -> str | None:
    """Which kind of source a sensor with these properties is, if any."""
    if device_class == SensorDeviceClass.POWER or (device_class is None and unit in PowerConverter.VALID_UNITS):
        return CONF_POWER_ENTITY if (unit or UnitOfPower.WATT) in PowerConverter.VALID_UNITS else None
    # A running total always has one of these; the energy of "the last cycle" does not.
    if state_class not in (SensorStateClass.TOTAL, SensorStateClass.TOTAL_INCREASING):
        return None
    if device_class == SensorDeviceClass.ENERGY or (device_class is None and unit in EnergyConverter.VALID_UNITS):
        return CONF_ENERGY_ENTITY if (unit or UnitOfEnergy.KILO_WATT_HOUR) in EnergyConverter.VALID_UNITS else None
    return CONF_COST_ENTITY if device_class == SensorDeviceClass.MONETARY else None


async def _is_helper(hass: HomeAssistant, entry: er.RegistryEntry) -> bool:
    """Helpers can be attached to a device, but are not what the device itself reports."""
    try:
        return (await async_get_integration(hass, entry.platform)).integration_type == "helper"
    except IntegrationNotFound:
        return False


async def async_scan_device(hass: HomeAssistant, device_id: str) -> ScanResult:
    """Look at everything a device exposes and rank what the cost can come from."""
    registry = er.async_get(hass)
    result = ScanResult()
    off_entities: dict[str, list[str]] = {}
    for entry in er.async_entries_for_device(registry, device_id, include_disabled_entities=True):
        if entry.platform == DOMAIN or await _is_helper(hass, entry):
            continue
        result.entity_count += 1
        domain = split_entity_id(entry.entity_id)[0]
        if domain in _OFF_DOMAINS and not entry.disabled_by:
            off_entities.setdefault(domain, []).append(entry.entity_id)
        if domain != "sensor":
            continue

        state = hass.states.get(entry.entity_id)
        attributes = state.attributes if state else {}
        state_class = attributes.get("state_class") or (entry.capabilities or {}).get("state_class")
        kind = _kind(
            attributes.get("device_class") or entry.device_class or entry.original_device_class,
            attributes.get("unit_of_measurement") or entry.unit_of_measurement,
            state_class,
        )
        # Not the entity id: it contains the device's name, such as "Solar room heater".
        words = _words(entry.original_name, entry.translation_key)
        if kind is None or words & _NOT_USAGE:
            continue
        name = entry.name or entry.original_name or (state.name if state else entry.entity_id)
        if entry.disabled_by:
            result.disabled.append(name)
            continue

        partial = _PARTIAL - {"power"} if kind == CONF_POWER_ENTITY else _PARTIAL
        score = -20 * len(words & partial) - len(words)
        score += 5 if state_class == SensorStateClass.TOTAL_INCREASING else 0
        score += 10 if read_number(state) is not None else 0  # it works right now
        score -= 5 if entry.entity_category else 0
        result.sources.append(Source(kind, entry.entity_id, name, score))

    result.sources.sort(key=lambda s: (SOURCE_ORDER.index(s.key), -s.score, s.entity_id))
    for domain in _OFF_DOMAINS:
        if len(off_entities.get(domain, [])) == 1:  # with several, none speaks for the whole device
            result.off_entity = off_entities[domain][0]
            break
    return result
