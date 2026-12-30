"""The electricity price: shared by all devices, or a device's own."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store

from .const import CONF_FIXED_PRICE, CONF_PRICE_ENTITY, DOMAIN, STORAGE_VERSION
from .util import read_price


class PriceSource:
    """Price per kWh from a sensor, or a fixed price.

    While the sensor is unavailable the last known price stays in use (also across
    restarts). The fixed price is used when there is no sensor, or no reading yet.
    """

    def __init__(self, hass: HomeAssistant, settings: Mapping[str, Any], store_key: str) -> None:
        self.hass = hass
        self.entity_id: str | None = settings.get(CONF_PRICE_ENTITY) or None
        fixed = settings.get(CONF_FIXED_PRICE)
        self._fixed: float | None = float(fixed) if fixed is not None else None
        self.value: float | None = self._fixed
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{store_key}")
        self._listeners: list[Callable[[], None]] = []
        self._unsub: Callable[[], None] | None = None

    async def async_start(self) -> None:
        if self.entity_id is None:
            return
        data = await self._store.async_load()
        if data and data.get("entity_id") == self.entity_id and data.get("price") is not None:
            self.value = float(data["price"])
        self._update(read_price(self.hass.states.get(self.entity_id)))
        self._unsub = async_track_state_change_event(self.hass, [self.entity_id], self._async_state_event)

    @callback
    def async_stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    @callback
    def _async_state_event(self, event: Event[EventStateChangedData]) -> None:
        self._update(read_price(event.data["new_state"]))

    @callback
    def _update(self, price: float | None) -> None:
        if price is None or price == self.value:
            return
        self.value = price
        self._store.async_delay_save(lambda: {"entity_id": self.entity_id, "price": self.value}, 1)
        for cb in list(self._listeners):
            cb()

    @callback
    def async_add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(cb)

        @callback
        def remove() -> None:
            self._listeners.remove(cb)

        return remove
