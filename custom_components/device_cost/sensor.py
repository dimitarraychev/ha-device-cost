"""Sensors for Device Cost Tracker."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_change, async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import (
    ACCUMULATING_SENSORS,
    CONF_CURRENCY,
    CONF_TOTAL_SENSORS,
    COST_SENSORS,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    PERIOD_TOTAL,
    SENSOR_COST_RATE,
    SENSOR_POWER,
)
from .tracker import DeviceCostConfigEntry, DeviceCostTracker
from .util import local_midnight, period_start, remove_stale_entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DeviceCostConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    chosen = entry.options.get(CONF_TOTAL_SENSORS, COST_SENSORS)
    totals = [TotalCostSensor(hass, entry, key) for key in COST_SENSORS if key in chosen]
    remove_stale_entities(hass, entry, None, "sensor", {e.unique_id for e in totals})
    async_add_entities(totals)

    for subentry_id, tracker in entry.runtime_data.trackers.items():
        entities: list[_BaseSensor] = []
        if tracker.power_entity and SENSOR_POWER in tracker.sensors:
            entities.append(EffectivePowerSensor(tracker))
        if tracker.power_entity and SENSOR_COST_RATE in tracker.sensors:
            entities.append(CostRateSensor(tracker))
        entities += [AccumulatingSensor(tracker, key) for key in ACCUMULATING_SENSORS if key in tracker.sensors]

        remove_stale_entities(hass, entry, subentry_id, "sensor", {e.unique_id for e in entities})
        async_add_entities(entities, config_subentry_id=subentry_id)


class _BaseSensor(SensorEntity):
    _attr_should_poll = False
    _live = False

    def __init__(self, tracker: DeviceCostTracker, key: str, name: str) -> None:
        self._tracker = tracker
        self._attr_unique_id = f"{tracker.subentry_id}_{key}"
        # Link to the source entity's device (no device_info: we must not join its device).
        self.device_entry = tracker.device_entry
        # With a device HA prefixes the device name; without one we add the title ourselves.
        self._attr_has_entity_name = tracker.device_entry is not None
        self._attr_name = name if tracker.device_entry else f"{tracker.title} {name}"

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._tracker.async_add_listener(self.async_write_ha_state, live=self._live))

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Nothing depends on our entity_id, so it can change in place."""
        super().async_entity_id_changed(old_entity_id)


class EffectivePowerSensor(_BaseSensor):
    """Power that is counted: 0 while the device is in an 'off' state."""

    _live = True
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_suggested_display_precision = 1

    def __init__(self, tracker: DeviceCostTracker) -> None:
        super().__init__(tracker, SENSOR_POWER, "Power effective")

    @property
    def native_value(self) -> float | None:
        watts = self._tracker.watts
        return None if watts is None else round(watts, 2)


class CostRateSensor(_BaseSensor):
    """What the device costs per hour at its current power."""

    _live = True
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 4
    _attr_icon = "mdi:cash-clock"

    def __init__(self, tracker: DeviceCostTracker) -> None:
        super().__init__(tracker, SENSOR_COST_RATE, "Cost rate")
        self._attr_native_unit_of_measurement = f"{tracker.currency}/h"

    @property
    def native_value(self) -> float | None:
        rate = self._tracker.cost_rate
        return None if rate is None else round(rate, 5)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"price_per_kwh": self._tracker.price}


class AccumulatingSensor(_BaseSensor):
    """Energy or cost: in total, or since the start of the day/month."""

    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, tracker: DeviceCostTracker, key: str) -> None:
        self._kind, self._period, name = ACCUMULATING_SENSORS[key]
        super().__init__(tracker, key, name)
        if self._kind == "energy":
            self._attr_device_class = SensorDeviceClass.ENERGY
            self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
            self._attr_suggested_display_precision = 3
        else:
            self._attr_device_class = SensorDeviceClass.MONETARY
            self._attr_native_unit_of_measurement = tracker.currency
            self._attr_suggested_display_precision = 2

    @property
    def native_value(self) -> float:
        return round(self._tracker.value(self._kind, self._period), 4)

    @property
    def last_reset(self) -> datetime | None:
        return None if self._period == PERIOD_TOTAL else self._tracker.last_reset(self._period)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self._period == PERIOD_TOTAL:
            return None
        previous = self._tracker.previous(self._kind, self._period)
        return {"last_period": None if previous is None else round(previous, 4)}


class TotalCostSensor(SensorEntity):
    """Cost of all devices together, today or this month."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2

    def __init__(self, hass: HomeAssistant, entry: DeviceCostConfigEntry, key: str) -> None:
        self._trackers = list(entry.runtime_data.trackers.values())
        self._kind, self._period, name = ACCUMULATING_SENSORS[key]
        self._attr_name = f"Total {name.lower()}"
        self._attr_unique_id = f"{entry.entry_id}_total_{key}"
        self._attr_native_unit_of_measurement = entry.options.get(CONF_CURRENCY) or hass.config.currency
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)}, name=entry.title, entry_type=DeviceEntryType.SERVICE
        )

    @callback
    def _async_update(self) -> None:
        # All devices up to the same moment, so none still shows yesterday after midnight.
        for tracker in self._trackers:
            tracker.refresh()
        previous = [p for t in self._trackers if (p := t.previous(self._kind, self._period)) is not None]
        self._attr_native_value = round(sum(t.value(self._kind, self._period) for t in self._trackers), 4)
        self._attr_last_reset = local_midnight(period_start(self._period, dt_util.now().date()))
        self._attr_extra_state_attributes = {
            "devices": len(self._trackers),
            "last_period": round(sum(previous), 4) if previous else None,
        }

    @callback
    def _async_tick(self, _now: datetime) -> None:
        self._async_update()
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        self._async_update()
        interval = min((t.interval for t in self._trackers), default=timedelta(minutes=DEFAULT_UPDATE_INTERVAL))
        self.async_on_remove(async_track_time_interval(self.hass, self._async_tick, interval))
        self.async_on_remove(async_track_time_change(self.hass, self._async_tick, hour=0, minute=0, second=0))

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Nothing depends on our entity_id, so it can change in place."""
        super().async_entity_id_changed(old_entity_id)
