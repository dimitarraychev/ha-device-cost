"""Device Cost Tracker: one service entry, one config subentry per device."""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import Platform
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.event import async_track_entity_registry_updated_event
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_COST_ENTITY,
    CONF_DASHBOARD,
    CONF_ENERGY_ENTITY,
    CONF_FIXED_PRICE,
    CONF_OFF_ENTITY,
    CONF_POWER_ENTITY,
    CONF_PRICE_ENTITY,
    DOMAIN,
    STORAGE_VERSION,
    SUBENTRY_TYPE,
)
from .dashboard import async_setup_dashboard, async_show_panel
from .price import PriceSource
from .tracker import DeviceCostConfigEntry, DeviceCostData, DeviceCostTracker

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    await async_setup_dashboard(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: DeviceCostConfigEntry) -> bool:
    price = PriceSource(hass, entry.options, "price")
    await price.async_start()
    entry.async_on_unload(price.async_stop)
    if price.entity_id:
        entry.async_on_unload(_async_follow_price(hass, entry, price.entity_id))

    trackers: dict[str, DeviceCostTracker] = {}
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_TYPE:
            continue
        try:
            own_price = _own_price(hass, subentry)
            tracker = DeviceCostTracker(hass, entry, subentry, own_price or price)
        except Exception:  # noqa: BLE001 - one broken device must not stop the others
            _LOGGER.exception("Could not set up device %s", subentry.title)
            continue
        if own_price:
            await own_price.async_start()
            entry.async_on_unload(own_price.async_stop)
            tracker.price = own_price.value  # may have been restored or read just now
        await tracker.async_start()
        entry.async_on_unload(tracker.async_stop)
        entry.async_on_unload(_async_follow_sources(hass, entry, subentry, tracker))
        trackers[subentry.subentry_id] = tracker

    entry.runtime_data = DeviceCostData(price, trackers)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if entry.options.get(CONF_DASHBOARD, True):
        await async_show_panel(hass, entry)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


def _own_price(hass: HomeAssistant, subentry: ConfigSubentry) -> PriceSource | None:
    """The device's own price, or None when it uses the shared one."""
    if subentry.data.get(CONF_PRICE_ENTITY) or subentry.data.get(CONF_FIXED_PRICE) is not None:
        return PriceSource(hass, subentry.data, f"{subentry.subentry_id}.price")
    return None


def _async_follow_price(hass: HomeAssistant, entry: DeviceCostConfigEntry, entity_id: str) -> CALLBACK_TYPE:
    """Follow a rename of the shared price sensor."""

    @callback
    def updated(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        data = event.data
        if data["action"] == "update" and "entity_id" in data["changes"]:
            hass.config_entries.async_update_entry(
                entry, options={**entry.options, CONF_PRICE_ENTITY: data["entity_id"]}
            )

    return async_track_entity_registry_updated_event(hass, entity_id, updated)


def _async_follow_sources(
    hass: HomeAssistant,
    entry: DeviceCostConfigEntry,
    subentry: ConfigSubentry,
    tracker: DeviceCostTracker,
) -> CALLBACK_TYPE:
    """Follow renames, device moves and removal of ONE device's source entities.

    Core's async_handle_source_entity_changes acts on every entity of a config entry,
    which would be wrong here because many devices share one entry.
    """
    registry = er.async_get(hass)
    source = registry.async_get(tracker.main_entity)
    source_device_id = source.device_id if source else None
    sources = {
        CONF_POWER_ENTITY: tracker.power_entity,
        CONF_ENERGY_ENTITY: tracker.energy_entity,
        CONF_COST_ENTITY: tracker.cost_entity,
        CONF_OFF_ENTITY: tracker.off_entity,
        CONF_PRICE_ENTITY: subentry.data.get(CONF_PRICE_ENTITY),
    }
    sources = {key: entity_id for key, entity_id in sources.items() if entity_id}

    def own_entities() -> list[er.RegistryEntry]:
        return [
            e
            for e in er.async_entries_for_config_entry(registry, entry.entry_id)
            if e.config_subentry_id == subentry.subentry_id
        ]

    @callback
    def updated(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        nonlocal source_device_id
        data = event.data
        changes = data["changes"] if data["action"] == "update" else {}
        if "entity_id" in changes:
            renamed = {k: data["entity_id"] for k, old in sources.items() if old == data["old_entity_id"]}
            for key, new_entity_id in renamed.items():
                tracker.async_source_renamed(key, new_entity_id)
            # The update listener reloads the entry with the new id.
            current = entry.subentries[subentry.subentry_id]
            hass.config_entries.async_update_subentry(entry, current, data={**current.data, **renamed})
            return
        if data["entity_id"] != tracker.main_entity:
            return  # only the main source decides which device we belong to
        if data["action"] == "remove":
            for e in own_entities():
                registry.async_update_entity(e.entity_id, device_id=None)
        elif "device_id" in changes:
            new = registry.async_get(data["entity_id"])
            new_device_id = new.device_id if new else None
            if new_device_id != source_device_id:
                source_device_id = new_device_id
                for e in own_entities():
                    registry.async_update_entity(e.entity_id, device_id=new_device_id)
                hass.config_entries.async_schedule_reload(entry.entry_id)

    return async_track_entity_registry_updated_event(hass, list(set(sources.values())), updated)


async def _async_update_listener(hass: HomeAssistant, entry: DeviceCostConfigEntry) -> None:
    """The price or a device was added, changed or removed: forget deleted devices and reload."""
    for subentry_id, tracker in entry.runtime_data.trackers.items():
        if subentry_id not in entry.subentries:
            await tracker.async_discard()
            await Store(hass, STORAGE_VERSION, f"{DOMAIN}.{subentry_id}.price").async_remove()
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: DeviceCostConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: DeviceCostConfigEntry) -> None:
    per_device = [f"{sid}{suffix}" for sid in entry.subentries for suffix in ("", ".history", ".price")]
    for key in ("price", *per_device):
        await Store(hass, STORAGE_VERSION, f"{DOMAIN}.{key}").async_remove()
