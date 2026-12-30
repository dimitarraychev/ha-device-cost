"""The dashboard: a sidebar panel and the data behind it."""
from __future__ import annotations

from datetime import date, timedelta
import hashlib
from pathlib import Path
from typing import Any

try:
    import probatio as vol
except ImportError:  # pragma: no cover
    import voluptuous as vol

from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .const import CONF_CURRENCY, DOMAIN, HOURLY_DAYS
from .tracker import DeviceCostConfigEntry, DeviceCostTracker
from .util import area_name, period_start

PANEL_URL = "device-cost"
_JS_URL = "/device_cost_static/panel.js"
_JS_FILE = Path(__file__).parent / "frontend" / "panel.js"
_DATA_JS_HASH = f"{DOMAIN}_js_hash"
VIEWS = ["day", "week", "month", "year"]


async def async_setup_dashboard(hass: HomeAssistant) -> None:
    """Once per Home Assistant start: serve the script and answer its questions."""
    digest = await hass.async_add_executor_job(lambda: hashlib.sha256(_JS_FILE.read_bytes()).hexdigest()[:12])
    hass.data[_DATA_JS_HASH] = digest
    await hass.http.async_register_static_paths([StaticPathConfig(_JS_URL, str(_JS_FILE), True)])
    websocket_api.async_register_command(hass, _ws_costs)


async def async_show_panel(hass: HomeAssistant, entry: DeviceCostConfigEntry) -> None:
    """Add the dashboard to the sidebar for as long as the entry is loaded."""
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_URL,
        webcomponent_name="device-cost-panel",
        module_url=f"{_JS_URL}?v={hass.data[_DATA_JS_HASH]}",  # a new version gets a new address
        sidebar_title="Device Cost",
        sidebar_icon="mdi:cash-clock",
    )
    entry.async_on_unload(lambda: frontend.async_remove_panel(hass, PANEL_URL, warn_if_unknown=False))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "device_cost/costs",
        vol.Required("view"): vol.In(VIEWS),
        vol.Optional("date"): vol.All(str, date.fromisoformat),
    }
)
@callback
def _ws_costs(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    entry = next(
        (e for e in hass.config_entries.async_entries(DOMAIN) if e.state is ConfigEntryState.LOADED), None
    )
    if entry is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Device Cost Tracker is not running")
        return
    connection.send_result(msg["id"], costs(hass, entry, msg["view"], msg.get("date")))


def _days(start: date, count: int) -> list[date]:
    return [start + timedelta(days=i) for i in range(count)]


def _next_month(day: date) -> date:
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1)


def _buckets(view: str, day: date) -> tuple[date, date, list[list[date]]]:
    """First day, last day and the days in each column. The day view has hours instead."""
    if view == "day":
        return day, day, [[day]]
    if view == "week":  # the seven days up to and including `day`
        start = day - timedelta(days=6)
        return start, day, [[d] for d in _days(start, 7)]
    if view == "month":
        start = period_start("month", day)
        end = _next_month(start) - timedelta(days=1)
        return start, end, [[d] for d in _days(start, end.day)]
    months = [date(day.year, month, 1) for month in range(1, 13)]
    return months[0], date(day.year, 12, 31), [_days(m, (_next_month(m) - m).days) for m in months]


def costs(hass: HomeAssistant, entry: DeviceCostConfigEntry, view: str, day: date | None) -> dict[str, Any]:
    """Cost and energy of every device, split into the columns of one view."""
    trackers = list(entry.runtime_data.trackers.values())
    for tracker in trackers:
        tracker.refresh()
    today = dt_util.now().date()
    first = min((t.first_day for t in trackers), default=today)
    if view == "day":
        first = max(first, today - timedelta(days=HOURLY_DAYS))
    day = max(first, min(day or today, today))
    start, end, buckets = _buckets(view, day)

    def series(tracker: DeviceCostTracker, kind: str) -> list[float]:
        if view == "day":
            values = tracker.hours(day, kind)
        else:
            values = [sum(tracker.day_total(d, kind) for d in days) for days in buckets]
        return [round(v, 5) for v in values]

    def names(tracker: DeviceCostTracker) -> dict[str, str | None]:
        """Device name and room apart, also when the name starts with the room."""
        device_id = tracker.device_entry.id if tracker.device_entry else None
        area = area_name(hass, device_id, tracker.main_entity)
        name = tracker.title
        if area and name.lower().startswith(f"{area.lower()} "):
            name = name[len(area) + 1 :]
        return {"name": name, "area": area, "device_id": device_id}

    devices = [
        {
            "id": tracker.subentry_id,
            **names(tracker),
            "cost": series(tracker, "cost"),
            "energy": series(tracker, "energy"),
            "has_energy": bool(tracker.energy_entity or tracker.power_entity),
        }
        for tracker in trackers
    ]

    def total(period: str, previous: bool = False) -> float:
        values = (t.previous("cost", period) if previous else t.value("cost", period) for t in trackers)
        return round(sum(v or 0.0 for v in values), 5)

    return {
        "view": view,
        "currency": entry.options.get(CONF_CURRENCY) or hass.config.currency,
        "today": today.isoformat(),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "earlier": (start - timedelta(days=1)).isoformat() if start > first else None,
        "later": _later(view, end, today),
        "buckets": [days[0].isoformat() for days in buckets] if view != "day" else list(range(24)),
        "devices": devices,
        "summary": {
            "today": total("day"),
            "yesterday": total("day", True),
            "month": total("month"),
            "last_month": total("month", True),
        },
        "price_missing": any(t.price is None and not t.cost_entity for t in trackers),
    }


def _later(view: str, end: date, today: date) -> str | None:
    if end >= today:
        return None
    return min(today, end + timedelta(days=7 if view == "week" else 1)).isoformat()
