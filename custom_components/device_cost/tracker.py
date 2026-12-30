"""Core logic: turn a device's readings into energy and cost."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device import async_entity_id_to_device
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_COST_ENTITY,
    CONF_CURRENCY,
    CONF_ENERGY_ENTITY,
    CONF_METHOD,
    CONF_OFF_ENTITY,
    CONF_OFF_STATES,
    CONF_POWER_ENTITY,
    CONF_SENSORS,
    CONF_UPDATE_INTERVAL,
    COST_SENSORS,
    DAILY_DAYS,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    HOURLY_DAYS,
    IGNORED_STATES,
    METHOD_LEFT,
    METHOD_RIGHT,
    METHOD_TRAPEZOIDAL,
    PERIOD_TOTAL,
    PERIODS,
    STORAGE_VERSION,
)
from .price import PriceSource
from .util import local_midnight, period_start, read_kwh, read_number, read_watts

KINDS = ("energy", "cost")
# A meter may dip slightly (rounding, corrections). Only a bigger drop is a reset.
METER_RESET_RATIO = 0.9


class Meter:
    """How far a running total (kWh or money) has advanced.

    A reset never adds or removes anything.
    """

    def __init__(self) -> None:
        self.reading: float | None = None
        self.before_drop: float | None = None

    def advance(self, reading: float | None) -> float:
        """Take a new reading and return how much was added since the last one."""
        if reading is None:
            return 0.0
        if self.reading is None:
            self.reading = reading  # first reading: the starting point
            return 0.0
        if reading < self.reading:
            if reading < self.reading * METER_RESET_RATIO:
                self.before_drop = max(self.reading, self.before_drop or 0.0)
                self.reading = reading
            return 0.0
        if reading == self.reading:
            return 0.0
        start = self.reading
        if self.before_drop is not None:
            # Back at the old level at once: the drop was a false reading, not a reset.
            if reading >= self.before_drop:
                start = self.before_drop
            self.before_drop = None
        self.reading = reading
        return reading - start


class DeviceCostTracker:
    """Accumulates energy (kWh) and cost for one device.

    Energy comes from the device's energy meter if it has one, otherwise it is
    integrated from power. Cost comes from the device's own cost total if it has one,
    otherwise it is energy x price. Everything is always counted, so enabling a sensor later
    shows the right value straight away, and the dashboard needs no sensors at all.
    """

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, subentry: ConfigSubentry, price: PriceSource
    ) -> None:
        self.hass = hass
        self.price_source = price
        self.currency: str = entry.options.get(CONF_CURRENCY) or hass.config.currency
        opts = subentry.data
        self.subentry_id: str = subentry.subentry_id
        self.title: str = subentry.title
        registry = er.async_get(hass)

        def resolve(key: str) -> str | None:
            return er.async_validate_entity_id(registry, opts[key]) if opts.get(key) else None

        self.power_entity = resolve(CONF_POWER_ENTITY)
        self.energy_entity = resolve(CONF_ENERGY_ENTITY)
        self.cost_entity = resolve(CONF_COST_ENTITY)
        self.off_entity = resolve(CONF_OFF_ENTITY)
        self.main_entity: str = self.cost_entity or self.energy_entity or self.power_entity or ""
        if not self.main_entity:
            raise ValueError("A power, energy or cost sensor is required")
        self.off_states: list[str] = list(opts.get(CONF_OFF_STATES, []))
        self.sensors: list[str] = list(opts.get(CONF_SENSORS, COST_SENSORS))
        self.method: str = opts.get(CONF_METHOD, METHOD_LEFT)
        self.interval = timedelta(minutes=int(opts.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)))
        # Entities link to the source device; we never add our config entry to it.
        self.device_entry = async_entity_id_to_device(hass, self.main_entity)

        self.price: float | None = price.value
        self._raw_watts: float | None = None
        self._is_off = False
        self._last: datetime | None = None  # up to when power has been integrated
        self._energy_meter = Meter()
        self._cost_meter = Meter()

        self._totals: dict[str, float] = dict.fromkeys(KINDS, 0.0)
        self._starts: dict[str, date] = {}
        self._periods: dict[str, dict[str, float]] = {p: dict.fromkeys(KINDS, 0.0) for p in PERIODS}
        self._previous: dict[str, dict[str, float]] = {}
        self._hours: dict[str, list[float]] = {k: [0.0] * 24 for k in KINDS}  # of today
        # Finished days, for the dashboard. Written once a day, so in a file of its own.
        self._past_days: dict[str, dict[str, float]] = {}
        self._past_hours: dict[str, dict[str, list[float]]] = {}
        self._history_store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{subentry.subentry_id}.history"
        )

        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{subentry.subentry_id}")
        self._live_listeners: list[Callable[[], None]] = []
        self._total_listeners: list[Callable[[], None]] = []
        self._unsubs: list[Callable[[], None]] = []
        self._discarded = False

    # -- lifecycle -----------------------------------------------------
    async def async_start(self) -> None:
        now = dt_util.utcnow()
        history = await self._history_store.async_load() or {}
        self._past_days = history.get("days", {})
        self._past_hours = history.get("hours", {})
        data = await self._store.async_load()
        if data:
            self._restore(data)
        self._roll(dt_util.as_local(now).date())

        if self.off_entity:
            self._update_off(self.hass.states.get(self.off_entity))
        if self.power_entity:
            self._raw_watts = read_watts(self.hass.states.get(self.power_entity))
        self._last = now
        if self.energy_entity:
            self._apply_energy_meter(self.hass.states.get(self.energy_entity))
        if self.cost_entity:
            self._apply_cost_meter(self.hass.states.get(self.cost_entity))

        handlers = (
            (self.power_entity, self._async_power_event),
            (self.energy_entity, self._async_energy_event),
            (self.cost_entity, self._async_cost_event),
            (self.off_entity, self._async_off_event),
        )
        self._unsubs += [
            async_track_state_change_event(self.hass, [entity_id], handler)
            for entity_id, handler in handlers
            if entity_id
        ]
        self._unsubs += [
            self.price_source.async_add_listener(self._async_price_changed),
            async_track_time_interval(self.hass, self._async_tick, self.interval),
            async_track_time_change(self.hass, self._async_tick, hour=0, minute=0, second=0),
        ]
        stop_unsub = self.hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self._async_hass_stop)
        self._unsubs.append(stop_unsub)
        self._schedule_save()

    async def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if not self._discarded:
            await self._store.async_save(self._data())
            await self._history_store.async_save(self._history_data())

    async def async_discard(self) -> None:
        """The device was deleted: forget its stored data."""
        self._discarded = True
        await self._store.async_remove()
        await self._history_store.async_remove()

    # -- power -> energy -------------------------------------------------
    @property
    def watts(self) -> float | None:
        """Power that counts: 0 while the device is off, None while unknown."""
        if self._is_off:
            return 0.0
        return self._raw_watts

    def _integrate(self, now: datetime, new_watts: float | None = None) -> None:
        """Add the energy used since the last call.

        `new_watts` is the reading that has just arrived, for the methods that use it.
        """
        last, self._last = self._last, now
        watts = self.watts
        if self.energy_entity or watts is None or last is None or now <= last:
            return  # a meter counts the energy, or there was no reading to count with
        if new_watts is not None:
            if self.method == METHOD_TRAPEZOIDAL:
                watts = (watts + new_watts) / 2
            elif self.method == METHOD_RIGHT:
                watts = new_watts
        # Split at every local hour, so each hour and each day gets its own share.
        while last < now:
            local = dt_util.as_local(last)
            into_hour = timedelta(minutes=local.minute, seconds=local.second, microseconds=local.microsecond)
            until = min(now, last + timedelta(hours=1) - into_hour)
            self._roll(local.date())
            self._add_energy(watts / 1000 * (until - last).total_seconds() / 3600, local.hour)
            last = until

    # -- meters ------------------------------------------------------------
    def _apply_energy_meter(self, state: State | None) -> None:
        if kwh := self._energy_meter.advance(read_kwh(state)):
            now = dt_util.now()
            self._roll(now.date())
            self._add_energy(kwh, now.hour)

    def _apply_cost_meter(self, state: State | None) -> None:
        if cost := self._cost_meter.advance(read_number(state)):
            now = dt_util.now()
            self._roll(now.date())
            self._add("cost", cost, now.hour)

    # -- totals ------------------------------------------------------------
    def _add_energy(self, kwh: float, hour: int) -> None:
        self._add("energy", kwh, hour)
        if not self.cost_entity:
            self._add("cost", kwh * (self.price or 0.0), hour)

    def _add(self, kind: str, amount: float, hour: int) -> None:
        self._totals[kind] += amount
        self._hours[kind][hour] += amount
        for period in PERIODS:
            self._periods[period][kind] += amount

    def _roll(self, today: date) -> None:
        """Start a new day/month when `today` is in a new one."""
        for period in PERIODS:
            start = period_start(period, today)
            old = self._starts.get(period)
            if old is not None and start <= old:
                continue
            if period == "day" and old is not None:
                self._archive(old)
            if old is not None:
                follows = period_start(period, start - timedelta(days=1)) == old
                self._previous[period] = self._periods[period] if follows else dict.fromkeys(KINDS, 0.0)
            self._periods[period] = dict.fromkeys(KINDS, 0.0)
            self._starts[period] = start

    # -- history -------------------------------------------------------------
    def _archive(self, day: date) -> None:
        """Today is over: move it to the finished days."""
        key = day.isoformat()
        self._past_days[key] = dict(self._periods["day"])
        self._past_hours[key] = self._hours
        self._hours = {k: [0.0] * 24 for k in KINDS}
        for past, keep in ((self._past_days, DAILY_DAYS), (self._past_hours, HOURLY_DAYS)):
            oldest = (day - timedelta(days=keep)).isoformat()
            for old in [d for d in past if d < oldest]:
                del past[old]
        if not self._discarded:
            self._history_store.async_delay_save(self._history_data, 1)

    def _history_data(self) -> dict[str, Any]:
        def rounded(values: list[float]) -> list[float]:
            return [round(v, 6) for v in values]

        return {
            "days": {d: {k: round(v, 6) for k, v in kinds.items()} for d, kinds in self._past_days.items()},
            "hours": {d: {k: rounded(v) for k, v in kinds.items()} for d, kinds in self._past_hours.items()},
        }

    @property
    def first_day(self) -> date:
        """The first day with anything counted."""
        return min((date.fromisoformat(d) for d in self._past_days), default=self._starts["day"])

    def day_total(self, day: date, kind: str) -> float:
        if day == self._starts["day"]:
            return self._periods["day"][kind]
        return self._past_days.get(day.isoformat(), {}).get(kind, 0.0)

    def hours(self, day: date, kind: str) -> list[float]:
        if day == self._starts["day"]:
            return list(self._hours[kind])
        return list(self._past_hours.get(day.isoformat(), {}).get(kind) or [0.0] * 24)

    # -- values --------------------------------------------------------------
    def value(self, kind: str, period: str) -> float:
        return self._totals[kind] if period == PERIOD_TOTAL else self._periods[period][kind]

    def previous(self, kind: str, period: str) -> float | None:
        return self._previous[period][kind] if period in self._previous else None

    def last_reset(self, period: str) -> datetime:
        return local_midnight(self._starts[period])

    @property
    def cost_rate(self) -> float | None:
        """Cost per hour at the current power."""
        if self.watts is None or self.price is None:
            return None
        return self.watts / 1000 * self.price

    # -- events --------------------------------------------------------------
    @callback
    def _async_power_event(self, event: Event[EventStateChangedData]) -> None:
        new = read_watts(event.data["new_state"])
        self._integrate(dt_util.utcnow(), None if self._is_off else new)
        self._raw_watts = new
        self._notify(self._live_listeners)

    @callback
    def _async_energy_event(self, event: Event[EventStateChangedData]) -> None:
        self._apply_energy_meter(event.data["new_state"])

    @callback
    def _async_cost_event(self, event: Event[EventStateChangedData]) -> None:
        self._apply_cost_meter(event.data["new_state"])

    def _update_off(self, state: State | None) -> None:
        # unknown/unavailable say nothing about on or off: keep what we knew.
        if state is not None and state.state not in IGNORED_STATES:
            self._is_off = state.state in self.off_states

    @callback
    def _async_off_event(self, event: Event[EventStateChangedData]) -> None:
        self._integrate(dt_util.utcnow())
        self._update_off(event.data["new_state"])
        self._notify(self._live_listeners)

    @callback
    def _async_price_changed(self) -> None:
        self._integrate(dt_util.utcnow())  # up to now at the old price
        self.price = self.price_source.value
        self._notify(self._live_listeners)

    @callback
    def _async_tick(self, _now: datetime) -> None:
        self.refresh()
        self._notify(self._total_listeners)
        self._schedule_save()

    @callback
    def _async_hass_stop(self, _event: Event) -> None:
        self._schedule_save()  # flushed by Home Assistant's final write

    def refresh(self) -> None:
        """Bring all totals up to this moment."""
        now = dt_util.utcnow()
        self._integrate(now)
        self._roll(dt_util.as_local(now).date())

    # -- persistence & listeners ----------------------------------------
    def _data(self) -> dict[str, Any]:
        self.refresh()
        return {
            "totals": self._totals,
            "starts": {p: d.isoformat() for p, d in self._starts.items()},
            "periods": self._periods,
            "previous": self._previous,
            "hours": self._hours,
            "is_off": self._is_off,
            "off_entity": self.off_entity,
            "meter": self._energy_meter.reading,
            "meter_before_drop": self._energy_meter.before_drop,
            "energy_entity": self.energy_entity,
            "cost_meter": self._cost_meter.reading,
            "cost_meter_before_drop": self._cost_meter.before_drop,
            "cost_entity": self.cost_entity,
        }

    def _restore(self, data: dict[str, Any]) -> None:
        def amounts(values: dict[str, Any]) -> dict[str, float]:
            return {k: float(values.get(k, 0.0)) for k in KINDS}

        self._totals = amounts(data.get("totals") or {})
        self._starts = {p: date.fromisoformat(d) for p, d in (data.get("starts") or {}).items() if p in PERIODS}
        for period, values in (data.get("periods") or {}).items():
            if period in PERIODS:
                self._periods[period] = amounts(values)
        self._previous = {p: amounts(v) for p, v in (data.get("previous") or {}).items() if p in PERIODS}
        for kind, values in (data.get("hours") or {}).items():
            if kind in KINDS and len(values) == 24:
                self._hours[kind] = [float(v) for v in values]
        if self.off_entity and data.get("off_entity") == self.off_entity:
            self._is_off = bool(data.get("is_off"))
        # Another meter has its own count, so its first reading is a new starting point.
        if self.energy_entity and data.get("energy_entity") == self.energy_entity:
            self._energy_meter.reading = data.get("meter")
            self._energy_meter.before_drop = data.get("meter_before_drop")
        if self.cost_entity and data.get("cost_entity") == self.cost_entity:
            self._cost_meter.reading = data.get("cost_meter")
            self._cost_meter.before_drop = data.get("cost_meter_before_drop")

    @callback
    def async_source_renamed(self, key: str, new_entity_id: str) -> None:
        """Same entity under a new id: keep its meter reading and on/off state."""
        if key == CONF_ENERGY_ENTITY:
            self.energy_entity = new_entity_id
        elif key == CONF_COST_ENTITY:
            self.cost_entity = new_entity_id
        elif key == CONF_OFF_ENTITY:
            self.off_entity = new_entity_id

    def _schedule_save(self) -> None:
        if not self._discarded:
            self._store.async_delay_save(self._data, 1)

    @callback
    def async_add_listener(self, cb: Callable[[], None], *, live: bool) -> Callable[[], None]:
        """Live sensors update on every reading, totals once per update interval."""
        listeners = self._live_listeners if live else self._total_listeners
        listeners.append(cb)

        @callback
        def remove() -> None:
            listeners.remove(cb)

        return remove

    @callback
    def _notify(self, listeners: list[Callable[[], None]]) -> None:
        for cb in list(listeners):
            cb()


@dataclass
class DeviceCostData:
    """Runtime data of the service entry."""

    price: PriceSource
    trackers: dict[str, DeviceCostTracker]


type DeviceCostConfigEntry = ConfigEntry[DeviceCostData]
