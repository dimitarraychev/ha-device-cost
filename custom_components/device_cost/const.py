"""Constants for Device Cost Tracker."""
from __future__ import annotations

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN

DOMAIN = "device_cost"
SUBENTRY_TYPE = "device"

# Service entry options (shared by all devices)
CONF_PRICE_ENTITY = "price_entity"
CONF_FIXED_PRICE = "fixed_price"
CONF_CURRENCY = "currency"
CONF_TOTAL_SENSORS = "total_sensors"
CONF_DASHBOARD = "dashboard"

# Device (subentry) data
CONF_POWER_ENTITY = "power_entity"
CONF_ENERGY_ENTITY = "energy_entity"
CONF_COST_ENTITY = "cost_entity"
CONF_OFF_ENTITY = "off_entity"
CONF_OFF_STATES = "off_states"
CONF_DEVICE_ID = "device_id"
CONF_SENSORS = "sensors"
CONF_COST_SENSORS = "cost_sensors"  # form fields, stored together as CONF_SENSORS
CONF_CALCULATION_SENSORS = "calculation_sensors"
CONF_METHOD = "method"
CONF_UPDATE_INTERVAL = "update_interval"  # minutes
CONF_PRICE_MODE = "price_mode"
# Form fields only
CONF_SOURCE = "source"
CONF_USE_OFF = "use_off"
CONF_ADVANCED = "advanced"

PRICE_SHARED = "shared"
PRICE_ENTITY = "entity"
PRICE_FIXED = "fixed"
PRICE_MODES = [PRICE_SHARED, PRICE_ENTITY, PRICE_FIXED]

METHOD_LEFT = "left"
METHOD_TRAPEZOIDAL = "trapezoidal"
METHOD_RIGHT = "right"
METHODS = [METHOD_LEFT, METHOD_TRAPEZOIDAL, METHOD_RIGHT]

DEFAULT_UPDATE_INTERVAL = 5
STORAGE_VERSION = 1

PERIOD_TOTAL = "total"
PERIODS = ["day", "month"]
HOURLY_DAYS = 31  # how long the dashboard can show a day by the hour ...
DAILY_DAYS = 1100  # ... and earlier costs by the day

SENSOR_POWER = "power_effective"
SENSOR_COST_RATE = "cost_rate"
# These need live power readings; a meter alone cannot provide them.
POWER_SENSORS = [SENSOR_POWER, SENSOR_COST_RATE]
# Accumulating sensors: key -> (what is counted, period, entity name)
ACCUMULATING_SENSORS: dict[str, tuple[str, str, str]] = {
    "cost_day": ("cost", "day", "Cost today"),
    "cost_month": ("cost", "month", "Cost monthly"),
    "energy_day": ("energy", "day", "Energy today"),
    "energy_month": ("energy", "month", "Energy monthly"),
    "energy_total": ("energy", PERIOD_TOTAL, "Energy total"),
    "cost_total": ("cost", PERIOD_TOTAL, "Cost total"),
}
# What it is all about, for each device and for all devices together ...
COST_SENSORS = ["cost_day", "cost_month"]
# ... and the steps in between, only created when asked for.
CALCULATION_SENSORS = [*POWER_SENSORS, *(key for key in ACCUMULATING_SENSORS if key not in COST_SENSORS)]

# These are never treated as a reading or as an on/off state.
IGNORED_STATES = frozenset({STATE_UNKNOWN, STATE_UNAVAILABLE})
