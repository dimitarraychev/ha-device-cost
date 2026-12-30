"""Behavioural tests for Device Cost Tracker (run against real Home Assistant)."""
from datetime import date, timedelta
import json
from pathlib import Path

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from homeassistant.config_entries import ConfigEntryState, ConfigSubentryData
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE, EVENT_HOMEASSISTANT_STOP
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

import custom_components.device_cost as integration
from custom_components.device_cost.dashboard import costs
from custom_components.device_cost.scan import async_scan_device
from custom_components.device_cost.const import (
    ACCUMULATING_SENSORS,
    CALCULATION_SENSORS,
    COST_SENSORS,
    DOMAIN,
    POWER_SENSORS,
)

POWER = "sensor.device_power"
METER = "sensor.device_energy"
COST = "sensor.device_total_cost"
CLIMATE = "climate.device"
PRICE = "sensor.electricity_price"
START = "2026-10-27 12:00:00+00:00"  # Tuesday 05:00 US/Pacific: no midnight crossing
TYPE = "device"
ALL = [*POWER_SENSORS, *ACCUMULATING_SENSORS]
AC = {"power_entity": POWER, "off_entity": CLIMATE, "off_states": ["off"]}
PLUG = {"power_entity": POWER, "energy_entity": METER}


def sub(sid="ac", title="AC", **data) -> ConfigSubentryData:
    data = {"sensors": ALL, "method": "left", "update_interval": 5, **(data or {"power_entity": POWER})}
    if not {"power_entity", "energy_entity", "cost_entity"} & set(data):
        data["power_entity"] = POWER
    return ConfigSubentryData(data=data, subentry_type=TYPE, title=title, unique_id=None, subentry_id=sid)


def make_entry(*subs, **options) -> MockConfigEntry:
    options = {"price_entity": PRICE, "currency": "EUR", **options}
    return MockConfigEntry(domain=DOMAIN, title="t", data={}, options=options, subentries_data=list(subs) or [sub()])


def power(hass, value, unit="W", entity_id=POWER):
    hass.states.async_set(entity_id, value, {"unit_of_measurement": unit, "device_class": "power"})


def meter(hass, value, unit="kWh", entity_id=METER):
    hass.states.async_set(entity_id, value, {"unit_of_measurement": unit, "device_class": "energy"})


def price(hass, value, unit="EUR/kWh"):
    hass.states.async_set(PRICE, value, {"unit_of_measurement": unit})


def cost(hass, value):
    hass.states.async_set(COST, value, {"unit_of_measurement": "EUR", "device_class": "monetary"})


async def add_device(hass, entry, *steps):
    """Run the add flow; returns every result."""
    flows = hass.config_entries.subentries
    results = [await flows.async_init((entry.entry_id, TYPE), context={"source": "user"})]
    for step in steps:
        results.append(await flows.async_configure(results[0]["flow_id"], step))
    return results


def fields(result) -> dict:
    """The fields of a form by name, with those of the advanced section."""
    found = {str(k): (k, v) for k, v in result["data_schema"].schema.items()}
    if "advanced" in found:
        found |= {str(k): (k, v) for k, v in found["advanced"][1].schema.schema.items()}
    return found


def default(result, field):
    return fields(result)[field][0].default()


def offered(result, field="calculation_sensors") -> list[str]:
    options = fields(result)[field][1].config["options"]
    return [o["value"] if isinstance(o, dict) else o for o in options]


# What a sensor of each kind looks like: device class, unit, state class, value
KINDS = {
    "power": ("power", "W", "measurement", 24),
    "energy": ("energy", "kWh", "total_increasing", 96.19),
    "energy_total": ("energy", "kWh", "total", 21.14),
    "energy_once": ("energy", "kWh", None, 0.69),
    "cost": ("monetary", "EUR", "total", 1.47),
    "cost_once": ("monetary", "EUR", None, 0.11),
    "temperature": ("temperature", "°C", "measurement", 4),
    "reactive": ("reactive_power", "var", "measurement", 1),
    "climate": (None, None, None, "cool"),
}


def add_device_entities(hass, name, entities, platform="test") -> str:
    """A device of another integration with (entity name, kind[, disabled]) entities."""
    slug = name.lower().replace(" ", "_")
    cfg = MockConfigEntry(domain=platform, entry_id=f"cfg_{slug}")
    cfg.add_to_hass(hass)
    dev = dr.async_get(hass).async_get_or_create(
        config_entry_id=cfg.entry_id, identifiers={("test", slug)}, name=name
    )
    for ent_name, kind, *disabled in entities:
        device_class, unit, state_class, value = KINDS[kind]
        object_id = f"{slug}_{ent_name.lower().replace(' ', '_')}"
        reg = er.async_get(hass).async_get_or_create(
            "climate" if kind == "climate" else "sensor", platform, object_id, config_entry=cfg, device_id=dev.id,
            suggested_object_id=object_id, original_name=ent_name, original_device_class=device_class,
            unit_of_measurement=unit, capabilities={"state_class": state_class} if state_class else None,
            disabled_by=er.RegistryEntryDisabler.INTEGRATION if disabled else None,
        )
        if not disabled:
            attributes = {"device_class": device_class, "unit_of_measurement": unit, "state_class": state_class}
            hass.states.async_set(reg.entity_id, value, {k: v for k, v in attributes.items() if v})
    return dev.id


def eid(hass, key, sid="ac"):
    ent = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{sid}_{key}")
    assert ent, f"no entity for {sid}_{key}"
    return ent


def val(hass, key, sid="ac") -> float:
    return float(hass.states.get(eid(hass, key, sid)).state)


def total(hass, entry, key):
    ent = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_total_{key}")
    return hass.states.get(ent) if ent else None


def own(hass, entry, sid="ac"):
    reg = er.async_get(hass)
    return [e for e in er.async_entries_for_config_entry(reg, entry.entry_id) if e.config_subentry_id == sid]


async def tick(hass, freezer, **delta):
    """Advance in one-minute steps, like a real clock."""
    for _ in range(int(timedelta(**delta).total_seconds() // 60)):
        freezer.tick(60)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


async def setup(hass, entry):
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def restart(hass, entry, during=lambda: None):
    assert await hass.config_entries.async_unload(entry.entry_id)
    during()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def add_source(hass, name, entity_id, uid):
    """Register a sensor on another integration's device, keeping its state."""
    old = hass.states.get(entity_id)
    if old:
        hass.states.async_remove(entity_id)
    cfg = MockConfigEntry(domain="test", entry_id=f"cfg_{uid}")
    cfg.add_to_hass(hass)
    dev = dr.async_get(hass).async_get_or_create(
        config_entry_id=cfg.entry_id, identifiers={("test", uid)}, name=name
    )
    er.async_get(hass).async_get_or_create(
        "sensor", "test", f"{uid}_x", config_entry=cfg, device_id=dev.id,
        suggested_object_id=entity_id.split(".")[1],
    )
    if old:
        hass.states.async_set(entity_id, old.state, old.attributes)
    return dev


@pytest.fixture(autouse=True)
async def base(hass, hass_storage, freezer):
    freezer.move_to(START)
    price(hass, 0.2)
    power(hass, 0)
    hass.states.async_set(CLIMATE, "cool", {"hvac_modes": ["off", "cool", "heat"]})


# --- same numbers as the helpers it replaces ---------------------------------
@pytest.fixture
def expected_lingering_timers(request) -> bool:
    """Core's own integral helper leaves its sub-interval timer behind."""
    return "core_helpers" in request.node.name


@pytest.mark.parametrize("method", ["left", "trapezoidal", "right"])
async def test_matches_core_helpers(hass, freezer, method):
    """Template + integral + utility meter helpers, next to us, on the same readings."""
    eff = f"{{% if is_state('{CLIMATE}','off') %}}0{{% else %}}{{{{ states('{POWER}')|float(0) }}}}{{% endif %}}"
    rate = f"{{{{ (states('sensor.old_power')|float(0)/1000*states('{PRICE}')|float(0))|round(5) }}}}"
    helpers = {
        "template": [{"sensor": [
            {"name": "old power", "state": eff, "unit_of_measurement": "W", "device_class": "power",
             "state_class": "measurement"},
            {"name": "old rate", "state": rate, "unit_of_measurement": "EUR/h", "state_class": "measurement"},
        ]}],
        "sensor": [
            {"platform": "integration", "source": src, "name": name, "method": method, "round": 5,
             "max_sub_interval": {"minutes": 5}, "unit_time": "h", **extra}
            for src, name, extra in (
                ("sensor.old_power", "old energy", {"unit_prefix": "k"}), ("sensor.old_rate", "old cost", {}),
            )
        ],
    }
    assert await async_setup_component(hass, "template", helpers)
    assert await async_setup_component(hass, "sensor", helpers)
    await hass.async_block_till_done()
    assert await async_setup_component(hass, "utility_meter", {"utility_meter": {
        "old_today": {"source": "sensor.old_cost", "cycle": "daily"},
        "old_month": {"source": "sensor.old_cost", "cycle": "monthly"},
    }})
    await setup(hass, make_entry(sub(**AC, method=method)))

    readings = [(500, "cool"), (1200, "cool"), (900, "off"), (900, "cool"), (0, "cool"), (650, "heat"), (300, "off")]
    for i, (watts, mode) in enumerate(readings * 6):
        power(hass, watts)
        await hass.async_block_till_done()
        hass.states.async_set(CLIMATE, mode)
        await hass.async_block_till_done()
        await tick(hass, freezer, minutes=7 + i % 9)
        assert val(hass, "power_effective") == float(hass.states.get("sensor.old_power").state)
        assert val(hass, "cost_rate") == float(hass.states.get("sensor.old_rate").state)
    await tick(hass, freezer, minutes=10)

    # Left is exact. For the others the helpers average across an off/on switch, we do not.
    rel = 0.005 if method == "left" else 0.15
    old = lambda e: float(hass.states.get(e).state)
    assert val(hass, "energy_total") > 1
    assert val(hass, "energy_total") == pytest.approx(old("sensor.old_energy"), rel=rel)
    assert val(hass, "cost_total") == pytest.approx(old("sensor.old_cost"), rel=rel)
    assert val(hass, "cost_day") == pytest.approx(old("sensor.old_today"), rel=rel)
    assert val(hass, "cost_month") == pytest.approx(old("sensor.old_month"), rel=rel)


# --- power based ---------------------------------------------------------------
async def test_constant_power_and_price_change(hass, freezer):
    await setup(hass, make_entry())
    power(hass, 1000)
    await tick(hass, freezer, hours=1)
    price(hass, 0.4)
    await tick(hass, freezer, hours=1)
    assert val(hass, "energy_total") == pytest.approx(2, abs=0.001)
    assert val(hass, "cost_total") == pytest.approx(0.2 + 0.4, abs=0.001)
    assert val(hass, "cost_rate") == 0.4


async def test_off_state_counts_as_zero(hass, freezer):
    await setup(hass, make_entry(sub(**AC)))
    power(hass, 1000)
    await tick(hass, freezer, hours=1)
    hass.states.async_set(CLIMATE, "off")  # the power sensor keeps reporting 1000 W
    await tick(hass, freezer, hours=1)
    assert val(hass, "power_effective") == 0
    assert val(hass, "cost_rate") == 0
    hass.states.async_set(CLIMATE, "unavailable")  # says nothing about on/off
    await tick(hass, freezer, hours=1)
    assert val(hass, "energy_total") == pytest.approx(1, abs=0.001)


async def test_unavailable_power_adds_nothing(hass, freezer):
    await setup(hass, make_entry())
    power(hass, 1000)
    await tick(hass, freezer, hours=1)
    power(hass, "unavailable")
    await tick(hass, freezer, hours=3)
    assert hass.states.get(eid(hass, "power_effective")).state == "unknown"
    power(hass, 1000)
    await tick(hass, freezer, hours=1)
    assert val(hass, "energy_total") == pytest.approx(2, abs=0.001)


async def test_units_are_converted(hass, freezer):
    price(hass, 200, "EUR/MWh")
    power(hass, 2, "kW")
    await setup(hass, make_entry())
    assert val(hass, "power_effective") == 2000
    assert val(hass, "cost_rate") == pytest.approx(0.4)


# --- price ------------------------------------------------------------------------
async def test_last_price_survives_unavailable_and_restart(hass, freezer):
    entry = make_entry(fixed_price=9)
    await setup(hass, entry)
    price(hass, "unavailable")
    power(hass, 1000)
    await tick(hass, freezer, hours=1)
    await restart(hass, entry)
    assert val(hass, "cost_total") == pytest.approx(0.2, abs=0.001)
    assert val(hass, "cost_rate") == 0.2


async def test_fixed_price_only(hass, freezer):
    entry = MockConfigEntry(domain=DOMAIN, options={"fixed_price": 0.3, "currency": "EUR"}, subentries_data=[sub()])
    await setup(hass, entry)
    power(hass, 1000)
    await hass.async_block_till_done()
    assert val(hass, "cost_rate") == 0.3


# --- meter based ------------------------------------------------------------------
async def test_meter_is_used_instead_of_power(hass, freezer):
    meter(hass, 50)
    power(hass, 1500)
    await setup(hass, make_entry(sub(**PLUG)))
    assert val(hass, "energy_total") == 0  # the first reading is the starting point
    await tick(hass, freezer, hours=1)
    assert val(hass, "energy_total") == 0  # power is not integrated on top
    meter(hass, 51.4)
    await tick(hass, freezer, minutes=5)
    assert val(hass, "energy_total") == pytest.approx(1.4)
    assert val(hass, "cost_day") == pytest.approx(0.28)
    assert val(hass, "cost_rate") == pytest.approx(0.3)


async def test_meter_reset_glitch_and_dip(hass, freezer):
    meter(hass, 100)
    await setup(hass, make_entry(sub(energy_entity=METER)))

    async def read(value):
        meter(hass, value)
        await tick(hass, freezer, minutes=5)
        return val(hass, "energy_total")

    assert await read(101) == pytest.approx(1)
    assert await read("unavailable") == pytest.approx(1)
    assert await read(0) == pytest.approx(1)  # false zero after a reboot ...
    assert await read(102) == pytest.approx(2)  # ... must not add 102 kWh
    assert await read(101.9) == pytest.approx(2)  # small dip
    assert await read(102.5) == pytest.approx(2.5)
    assert await read(0) == pytest.approx(2.5)  # real reset
    assert await read(0.5) == pytest.approx(3)
    assert await read(1.5) == pytest.approx(4)


async def test_meter_usage_while_home_assistant_was_down(hass, freezer):
    meter(hass, 10)
    entry = make_entry(sub(energy_entity=METER))
    await setup(hass, entry)
    await restart(hass, entry, lambda: meter(hass, 12))
    assert val(hass, "energy_total") == pytest.approx(2)


async def test_meter_only_has_no_power_sensors(hass):
    meter(hass, 10)
    entry = make_entry(sub(energy_entity=METER))
    await setup(hass, entry)
    assert {e.unique_id.removeprefix("ac_") for e in own(hass, entry)} == set(ACCUMULATING_SENSORS)


# --- a device that reports its own cost ------------------------------------------------
async def test_own_cost_total_replaces_price(hass, freezer):
    meter(hass, 10.0)
    cost(hass, 1.0)
    power(hass, 2000)
    await setup(hass, make_entry(sub(power_entity=POWER, energy_entity=METER, cost_entity=COST)))
    await tick(hass, freezer, hours=1)
    assert val(hass, "cost_day") == 0
    assert val(hass, "cost_rate") == 0.4  # live, from power and price
    meter(hass, 10.7)  # both totals move at the end of a cycle
    cost(hass, 1.11)
    await tick(hass, freezer, minutes=5)
    assert val(hass, "energy_day") == pytest.approx(0.7)
    assert val(hass, "cost_day") == pytest.approx(0.11)  # not 0.7 x price on top
    assert val(hass, "cost_month") == pytest.approx(0.11)


async def test_cost_only_device_survives_restart(hass, freezer):
    cost(hass, 1.0)
    entry = make_entry(sub(cost_entity=COST, sensors=["cost_day"]))
    await setup(hass, entry)
    await restart(hass, entry, lambda: cost(hass, "unavailable"))
    cost(hass, 1.25)
    await tick(hass, freezer, minutes=5)
    assert val(hass, "cost_day") == pytest.approx(0.25)


# --- price per device --------------------------------------------------------------------
async def test_own_price_per_device(hass, hass_storage, freezer):
    hass.states.async_set("input_number.night", 0.1)
    power(hass, 1000)
    entry = make_entry(
        sub("ac"), sub("fixed", "Fixed", fixed_price=0.5), sub("ent", "Ent", price_entity="input_number.night")
    )
    await setup(hass, entry)
    await tick(hass, freezer, hours=1)
    price(hass, 0.4)  # shared: only the first device follows
    hass.states.async_set("input_number.night", 0.3)
    await tick(hass, freezer, hours=1)
    assert val(hass, "cost_total") == pytest.approx(0.6, abs=0.001)
    assert val(hass, "cost_total", "fixed") == pytest.approx(1.0, abs=0.001)
    assert val(hass, "cost_total", "ent") == pytest.approx(0.4, abs=0.001)
    await restart(hass, entry, lambda: hass.states.async_set("input_number.night", "unavailable"))
    assert val(hass, "cost_rate", "ent") == 0.3  # last known
    hass.config_entries.async_remove_subentry(entry, "ent")
    await hass.async_block_till_done()
    assert not [k for k in hass_storage if k.startswith(f"{DOMAIN}.ent")]


# --- totals of all devices --------------------------------------------------------------
async def test_totals_add_up_all_devices(hass, freezer):
    freezer.move_to("2026-11-01 05:00:00+00:00")  # Saturday 31 Oct, 22:00 US/Pacific
    meter(hass, 10)
    cost(hass, 1.0)
    power(hass, 1000)
    entry = make_entry(
        sub("ac", sensors=["cost_day"]),
        sub("plug", "Plug", energy_entity=METER, sensors=[]),  # no sensors of its own, still counted
        sub("own", "Own", cost_entity=COST, sensors=[], update_interval=60),
    )
    await setup(hass, entry)
    assert float(total(hass, entry, "cost_day").state) == 0
    await tick(hass, freezer, hours=1)
    meter(hass, 11)
    cost(hass, 1.5)
    await tick(hass, freezer, minutes=5)
    expected = 0.2 * 65 / 60 + 0.2 + 0.5
    state = total(hass, entry, "cost_day")
    assert float(state.state) == pytest.approx(expected, abs=0.001)
    assert float(total(hass, entry, "cost_month").state) == pytest.approx(expected, abs=0.001)
    assert state.attributes["unit_of_measurement"] == "EUR"
    assert state.attributes["device_class"] == "monetary"
    assert state.attributes["state_class"] == "total"

    await tick(hass, freezer, minutes=55)  # exactly midnight, and a new month
    for key in ("cost_day", "cost_month"):
        state = total(hass, entry, key)
        assert float(state.state) == pytest.approx(0, abs=0.001)
        assert state.attributes["last_reset"] == "2026-11-01T00:00:00-07:00"
        assert state.attributes["last_period"] == pytest.approx(0.4 + 0.2 + 0.5, abs=0.001)


async def test_totals_can_be_turned_off(hass):
    entry = make_entry(total_sensors=["cost_month"])
    await setup(hass, entry)
    assert total(hass, entry, "cost_month")
    assert total(hass, entry, "cost_day") is None
    hass.config_entries.async_update_entry(entry, options={**entry.options, "total_sensors": ["cost_day"]})
    await hass.async_block_till_done()
    assert total(hass, entry, "cost_month") is None
    assert total(hass, entry, "cost_day")


async def test_own_sensors_can_be_renamed_in_place(hass, freezer, caplog):
    entry = make_entry()
    await setup(hass, entry)
    reg = er.async_get(hass)
    for old, new in ((eid(hass, "cost_day"), "sensor.a"), (total(hass, entry, "cost_day").entity_id, "sensor.b")):
        reg.async_update_entity(old, new_entity_id=new)
    await hass.async_block_till_done()
    power(hass, 1000)
    await tick(hass, freezer, hours=1)
    assert float(hass.states.get("sensor.a").state) == pytest.approx(0.2, abs=0.001)
    assert float(hass.states.get("sensor.b").state) == pytest.approx(0.2, abs=0.001)


# --- periods, restart ---------------------------------------------------------------
async def test_periods_roll_over(hass, freezer):
    freezer.move_to("2026-11-01 06:30:00+00:00")  # Saturday 31 Oct, 23:30 US/Pacific
    await setup(hass, make_entry())
    power(hass, 1000)
    await tick(hass, freezer, hours=1)  # Sunday 1 Nov, 00:30
    assert val(hass, "energy_day") == pytest.approx(0.5, abs=0.001)
    assert val(hass, "energy_month") == pytest.approx(0.5, abs=0.001)
    assert val(hass, "energy_total") == pytest.approx(1, abs=0.001)
    state = hass.states.get(eid(hass, "energy_day"))
    assert state.attributes["last_period"] == pytest.approx(0.5, abs=0.001)
    assert state.attributes["last_reset"] == "2026-11-01T00:00:00-07:00"


async def test_restart_keeps_totals(hass, freezer):
    entry = make_entry()
    await setup(hass, entry)
    power(hass, 1000)
    await tick(hass, freezer, minutes=33)  # not a multiple of the update interval
    await restart(hass, entry, lambda: freezer.tick(3600))  # down for an hour: not invented
    assert val(hass, "energy_total") == pytest.approx(0.55, abs=0.001)
    assert val(hass, "cost_month") == pytest.approx(0.11, abs=0.001)


async def test_period_resets_if_midnight_passed_while_down(hass, freezer):
    entry = make_entry()
    await setup(hass, entry)
    power(hass, 1000)
    await tick(hass, freezer, hours=1)
    await restart(hass, entry, lambda: freezer.tick(86400))
    assert val(hass, "energy_day") == 0
    assert hass.states.get(eid(hass, "energy_day")).attributes["last_period"] == pytest.approx(1, abs=0.001)
    assert val(hass, "energy_month") == pytest.approx(1, abs=0.001)


async def test_saved_when_home_assistant_stops(hass, hass_storage, freezer):
    await setup(hass, make_entry())
    await tick(hass, freezer, minutes=5)
    power(hass, 1000)
    await hass.async_block_till_done()
    freezer.tick(180)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    assert hass_storage[f"{DOMAIN}.ac"]["data"]["totals"]["energy"] == pytest.approx(0.05, abs=0.001)


# --- entities, devices & registry ------------------------------------------------------
async def test_names_ids_and_device(hass):
    dev = add_source(hass, "Air Conditioner", POWER, "ac")
    entry = make_entry(sub(**AC))
    await setup(hass, entry)
    assert all(e.device_id == dev.id for e in own(hass, entry))
    state = hass.states.get("sensor.air_conditioner_cost_today")
    assert state.attributes["friendly_name"] == "Air Conditioner Cost today"
    assert state.attributes["unit_of_measurement"] == "EUR"
    assert state.attributes["device_class"] == "monetary"
    # Our only own device is the service that holds the totals.
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert [d.entry_type for d in devices] == [dr.DeviceEntryType.SERVICE]


async def test_source_without_device(hass):
    await setup(hass, make_entry(sub(title="Fridge", power_entity=POWER)))
    assert hass.states.get("sensor.fridge_cost_today").attributes["friendly_name"] == "Fridge Cost today"


async def test_renames_are_followed_without_losing_the_meter(hass, freezer):
    add_source(hass, "Radiator", METER, "rad")
    add_source(hass, "Price", PRICE, "price")
    meter(hass, 10)
    entry = make_entry(sub(energy_entity=METER))
    await setup(hass, entry)
    reg = er.async_get(hass)
    reg.async_update_entity(METER, new_entity_id="sensor.new_meter")
    await hass.async_block_till_done()
    assert entry.subentries["ac"].data["energy_entity"] == "sensor.new_meter"
    meter(hass, 11, entity_id="sensor.new_meter")
    await tick(hass, freezer, minutes=5)
    assert val(hass, "energy_total") == pytest.approx(1)

    reg.async_update_entity(PRICE, new_entity_id="sensor.new_price")
    await hass.async_block_till_done()
    assert entry.options["price_entity"] == "sensor.new_price"
    assert entry.state is ConfigEntryState.LOADED


async def test_removing_device_deletes_entities_and_stored_data(hass, hass_storage):
    meter(hass, 1)
    entry = make_entry(sub(), sub("rad", "Radiator", energy_entity=METER))
    await setup(hass, entry)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.ac" in hass_storage
    hass.config_entries.async_remove_subentry(entry, "ac")
    await hass.async_block_till_done()
    assert own(hass, entry, "ac") == []
    assert own(hass, entry, "rad")
    assert f"{DOMAIN}.ac" not in hass_storage


# --- flows --------------------------------------------------------------------------------
async def test_main_and_options_flow(hass):
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": "user"})
    result = await flow.async_configure(result["flow_id"], {"currency": "EUR"})
    assert result["errors"] == {"base": "no_price"}
    result = await flow.async_configure(result["flow_id"], {"currency": "EUR", "price_entity": PRICE})
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    entry = result["result"]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"currency": "EUR", "fixed_price": 0.15}
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert dict(entry.options) == {"currency": "EUR", "fixed_price": 0.15, "total_sensors": COST_SENSORS, "dashboard": True}
    assert entry.state is ConfigEntryState.LOADED
    again = await flow.async_init(DOMAIN, context={"source": "user"})
    assert again["reason"] == "single_instance_allowed"


# --- scanning a device --------------------------------------------------------------------
FRIDGE = [
    ("Energy", "energy"), ("Energy difference", "energy_total"), ("Energy saved", "energy"), ("Power", "power"),
    ("Power energy", "energy_total"), ("Fridge temperature", "temperature"),
]  # fmt: skip
WASHER = [
    ("Current Power", "power"), ("Energy Total", "energy"), ("Total Cost", "cost"),
    ("Last Cycle Energy", "energy_once"), ("Last Cycle Cost", "cost_once"),
]  # fmt: skip


@pytest.mark.parametrize(
    ("entities", "expected"),
    [
        (FRIDGE, ["energy", "power_energy", "power"]),
        (WASHER, ["energy_total", "current_power", "total_cost"]),
        ([("Total Power", "power"), ("Main", "climate")], ["total_power"]),
        ([("Power", "power"), ("Reactive power", "reactive"), ("Max power", "power")], ["power"]),
        ([("Energy today", "energy"), ("Energy", "energy_total")], ["energy", "energy_today"]),
        ([("Temperature", "temperature"), ("Last Cycle Cost", "cost_once")], []),
        ([("Total Cost", "cost")], ["total_cost"]),
    ],
)
async def test_scan_finds_the_right_source(hass, entities, expected):
    result = await async_scan_device(hass, add_device_entities(hass, "Thing", entities))
    assert [s.entity_id.removeprefix("sensor.thing_") for s in result.sources] == expected
    assert result.off_entity == ("climate.thing_main" if ("Main", "climate") in entities else None)


async def test_scan_ignores_helpers_on_the_device(hass):
    """An integral helper attached to the device is not something the device reports."""
    dev_id = add_device_entities(hass, "AC", [("Total Power", "power")])
    er.async_get(hass).async_get_or_create(
        "sensor", "integration", "helper", device_id=dev_id, original_name="Energy",
        original_device_class="energy", capabilities={"state_class": "total"}, unit_of_measurement="kWh",
    )
    assert [s.name for s in (await async_scan_device(hass, dev_id)).sources] == ["Total Power"]


# --- adding a device ------------------------------------------------------------------------
SETTINGS = {"name": "Thing", "advanced": {"update_interval": 5}}


async def test_add_device_with_defaults(hass, freezer):
    dev_id = add_device_entities(hass, "Heater", [("Power", "power"), ("Main", "climate")])
    entry = MockConfigEntry(domain=DOMAIN, options={"price_entity": PRICE, "currency": "EUR"})
    await setup(hass, entry)
    results = await add_device(hass, entry, {"device_id": dev_id}, {"advanced": {}})
    form = results[1]
    assert form["step_id"] == "settings"
    assert default(form, "name") == "Heater"
    assert offered(form, "source") == ["sensor.heater_power"]
    assert fields(form)["source"][1].config["options"][0]["label"] == "Power (24 W)"
    assert form["description_placeholders"]["off_entity"] == "Main"
    assert results[2]["type"] == "create_entry"
    await hass.async_block_till_done()

    sid, device = next(iter(entry.subentries.items()))
    assert device.title == "Heater"
    assert device.data["off_entity"] == "climate.heater_main"
    assert {e.unique_id for e in own(hass, entry, sid)} == {f"{sid}_cost_day", f"{sid}_cost_month"}
    assert {e.device_id for e in own(hass, entry, sid)} == {dev_id}
    power(hass, 1000, entity_id="sensor.heater_power")
    await tick(hass, freezer, hours=1)
    assert val(hass, "cost_month", sid) == pytest.approx(0.2, abs=0.001)
    hass.states.async_set("climate.heater_main", "off")
    await tick(hass, freezer, hours=1)
    assert val(hass, "cost_month", sid) == pytest.approx(0.2, abs=0.001)


@pytest.mark.parametrize(
    ("entities", "error", "named"),
    [
        ([("Temperature", "temperature"), ("Last Cycle Cost", "cost_once")], "not_possible", ""),
        ([("Temperature", "temperature"), ("Energy", "energy", True)], "disabled", "Energy"),
    ],
)
async def test_says_why_a_device_cannot_be_used(hass, entities, error, named):
    entry = make_entry()
    await setup(hass, entry)
    bad = add_device_entities(hass, "Thing", entities)
    good = add_device_entities(hass, "Plug", [("Energy", "energy")])
    _, refused, accepted = await add_device(hass, entry, {"device_id": bad}, {"device_id": good})
    assert refused["errors"] == {"base": error}
    assert refused["description_placeholders"] == {"device": "Thing", "entities": named}
    assert accepted["step_id"] == "settings"  # another device can be picked right away


async def test_device_is_not_counted_twice(hass):
    dev_id = add_device_entities(hass, "Plug", [("Energy", "energy")])
    entry = make_entry()
    await setup(hass, entry)
    await add_device(hass, entry, {"device_id": dev_id}, {"advanced": {}})
    await hass.async_block_till_done()
    results = await add_device(hass, entry, {"device_id": dev_id})
    assert results[-1]["errors"] == {"base": "already_tracked"}


@pytest.mark.parametrize(
    ("chosen", "expected"),
    [
        ("energy_total", {"energy_entity": "energy_total", "power_entity": "current_power"}),
        ("current_power", {"power_entity": "current_power"}),
        ("total_cost", {"cost_entity": "total_cost", "energy_entity": "energy_total", "power_entity": "current_power"}),
    ],
)
async def test_another_source_can_be_chosen(hass, chosen, expected):
    dev_id = add_device_entities(hass, "W", WASHER)
    entry = make_entry()
    await setup(hass, entry)
    await add_device(hass, entry, {"device_id": dev_id}, {**SETTINGS, "source": f"sensor.w_{chosen}"})
    await hass.async_block_till_done()
    data = next(s.data for s in entry.subentries.values() if s.title == "Thing")
    assert {k: v.removeprefix("sensor.w_") for k, v in data.items() if k.endswith("_entity")} == expected


@pytest.mark.parametrize(
    ("entities", "calculation", "asks"),
    [
        ([("Power", "power")], CALCULATION_SENSORS, {"price_mode", "method"}),
        ([("Energy", "energy")], [k for k in CALCULATION_SENSORS if k not in POWER_SENSORS], {"price_mode"}),
        ([("Total Cost", "cost")], ["cost_total"], set()),
        ([("Power", "power"), ("Main", "climate")], CALCULATION_SENSORS, {"price_mode", "method", "use_off"}),
    ],
)
async def test_asks_only_what_applies(hass, entities, calculation, asks):
    entry = make_entry()
    await setup(hass, entry)
    form = (await add_device(hass, entry, {"device_id": add_device_entities(hass, "Thing", entities)}))[-1]
    assert offered(form) == calculation
    assert default(form, "calculation_sensors") == []
    assert offered(form, "cost_sensors") == default(form, "cost_sensors") == COST_SENSORS
    assert set(fields(form)) & {"price_mode", "method", "use_off"} == asks


@pytest.mark.parametrize(("mode", "value"), [("entity", {"price_entity": PRICE}), ("fixed", {"fixed_price": 0.5})])
async def test_own_price_flow_and_back_to_shared(hass, mode, value):
    dev_id = add_device_entities(hass, "Plug", [("Energy", "energy")])
    entry = MockConfigEntry(domain=DOMAIN, options={"fixed_price": 9, "currency": "EUR"})
    await setup(hass, entry)
    results = await add_device(hass, entry, {"device_id": dev_id}, {**SETTINGS, "price_mode": mode}, value)
    assert results[-2]["step_id"] == "price"
    assert list(fields(results[-2])) == list(value)
    assert results[-1]["type"] == "create_entry"
    await hass.async_block_till_done()
    sid, device = next(iter(entry.subentries.items()))
    assert device.data.items() >= value.items()

    flows = hass.config_entries.subentries
    result = await flows.async_init((entry.entry_id, TYPE), context={"source": "reconfigure", "subentry_id": sid})
    assert default(result, "price_mode") == mode
    result = await flows.async_configure(result["flow_id"], {**SETTINGS, "price_mode": "shared"})
    assert result["reason"] == "reconfigure_successful"
    assert not {"price_entity", "fixed_price"} & set(entry.subentries[sid].data)
    await hass.async_block_till_done()


async def test_every_form_field_has_a_label(hass):
    strings = json.loads(Path(integration.__file__).with_name("strings.json").read_text())
    step, choices = strings["config_subentries"]["device"]["step"]["settings"], strings["selector"]
    assert set(choices["cost_sensors"]["options"]) == set(COST_SENSORS)
    assert set(choices["calculation_sensors"]["options"]) == set(CALCULATION_SENSORS)
    entry = make_entry()
    await setup(hass, entry)
    dev_id = add_device_entities(hass, "Thing", [("Power", "power"), ("Main", "climate")])
    form = (await add_device(hass, entry, {"device_id": dev_id}))[-1]
    assert set(fields(form)) - {"advanced"} == set(step["data"]) | set(step["sections"]["advanced"]["data"])


# --- dashboard --------------------------------------------------------------------------------
async def test_dashboard_command(hass, hass_ws_client):
    entry = make_entry()
    await setup(hass, entry)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "device_cost/costs", "view": "month", "date": "2026-10-01"})
    response = await client.receive_json()
    assert response["success"]
    assert [d["name"] for d in response["result"]["devices"]] == ["AC"]
    await client.send_json_auto_id({"type": "device_cost/costs", "view": "month", "date": "nonsense"})
    assert (await client.receive_json())["error"]["code"] == "invalid_format"
    await hass.config_entries.async_unload(entry.entry_id)
    await client.send_json_auto_id({"type": "device_cost/costs", "view": "month"})
    assert (await client.receive_json())["error"]["code"] == "not_found"


async def test_dashboard_numbers(hass, freezer):
    def ask(view, day=None):
        return costs(hass, entry, view, date.fromisoformat(day) if day else None)

    entry = make_entry(sub("a", "A", power_entity=POWER, sensors=[]), sub("b", "B", energy_entity=METER, sensors=[]))
    freezer.move_to("2026-11-01 05:30:00+00:00")  # Saturday 31 Oct, 22:30 US/Pacific
    meter(hass, 5)
    power(hass, 1000)
    await setup(hass, entry)
    await tick(hass, freezer, hours=1)
    meter(hass, 7)
    await tick(hass, freezer, hours=1)  # Sunday 1 Nov, 00:30

    today = ask("day")
    assert today["start"] == today["today"] == "2026-11-01"
    assert today["later"] is None
    a, b = today["devices"]
    assert (a["name"], b["name"]) == ("A", "B")
    assert a["cost"][0] == pytest.approx(0.1, abs=0.001)
    assert sum(a["cost"][1:]) == sum(b["cost"]) == 0

    yesterday = ask("day", today["earlier"])
    a, b = yesterday["devices"]
    assert a["cost"][22] == pytest.approx(0.1, abs=0.001)
    assert a["cost"][23] == pytest.approx(0.2, abs=0.001)
    assert b["energy"][23] == pytest.approx(2)
    assert (yesterday["earlier"], yesterday["later"]) == (None, "2026-11-01")

    week = ask("week")
    assert week["buckets"][-2:] == ["2026-10-31", "2026-11-01"]
    assert week["devices"][0]["cost"][-2:] == pytest.approx([0.3, 0.1], abs=0.001)

    month = ask("month", "2026-10-15")
    assert len(month["buckets"]) == 31
    assert month["devices"][1]["cost"][-1] == pytest.approx(0.4)
    assert month["later"] == "2026-11-01"

    year = ask("year")
    assert year["devices"][0]["cost"][9:11] == pytest.approx([0.3, 0.1], abs=0.001)
    assert year["summary"]["today"] == year["summary"]["month"] == pytest.approx(0.1, abs=0.001)
    assert year["summary"]["yesterday"] == year["summary"]["last_month"] == pytest.approx(0.7, abs=0.001)

    await restart(hass, entry)
    assert ask("day", "2026-10-31") == yesterday
    assert ask("day")["devices"][0]["cost"][0] == pytest.approx(0.1, abs=0.001)


async def test_dashboard_follows_the_option(hass, hass_client):
    entry = make_entry()
    await setup(hass, entry)
    panel = hass.data["frontend_panels"]["device-cost"]
    url = panel.config["_panel_custom"]["module_url"]
    response = await (await hass_client()).get(url)
    assert response.status == 200
    assert "device-cost-panel" in await response.text()
    hass.config_entries.async_update_entry(entry, options={**entry.options, "dashboard": False})
    await hass.async_block_till_done()
    assert "device-cost" not in hass.data["frontend_panels"]


async def test_same_name_in_different_rooms(hass):
    entry = MockConfigEntry(domain=DOMAIN, options={"price_entity": PRICE, "currency": "EUR"})
    await setup(hass, entry)
    ids = {}
    for room in ("Bedroom", "Kitchen", "Hall"):
        ids[room] = add_device_entities(hass, f"{room} plug", [("Energy", "energy")])
        registry = dr.async_get(hass)
        registry.async_update_device(
            ids[room], name_by_user="Radiator", area_id=ar.async_get(hass).async_create(room).id
        )
        form, _ = (await add_device(hass, entry, {"device_id": ids[room]}, {"advanced": {}}))[1:]
        assert default(form, "name") == f"{room} Radiator"
        await hass.async_block_till_done()

    def shown():
        return [(d["area"], d["name"]) for d in costs(hass, entry, "month", None)["devices"]]

    assert shown() == [("Bedroom", "Radiator"), ("Kitchen", "Radiator"), ("Hall", "Radiator")]
    # Devices added before the name had a room in it, and a device that moves
    hass.config_entries.async_update_subentry(entry, list(entry.subentries.values())[0], title="Radiator")
    await hass.async_block_till_done()
    dr.async_get(hass).async_update_device(ids["Bedroom"], area_id=ar.async_get(hass).async_create("Office").id)
    assert shown()[0] == ("Office", "Radiator")


async def test_old_history_is_dropped(hass, hass_storage):
    old, recent = "2020-01-01", "2026-10-20"
    hours = {"cost": [1.0] * 24, "energy": [1.0] * 24}
    day = {"cost": 24.0, "energy": 24.0}
    hass_storage[f"{DOMAIN}.ac.history"] = {
        "version": 1, "minor_version": 1, "key": f"{DOMAIN}.ac.history",
        "data": {"days": {old: day, recent: day}, "hours": {old: hours, recent: hours}},
    }
    entry = make_entry()
    await setup(hass, entry)
    tracker = entry.runtime_data.trackers["ac"]
    tracker._roll(dt_util.now().date() + timedelta(days=1))
    assert set(tracker._past_days) == {recent, "2026-10-27"}
    assert set(tracker._past_hours) == {recent, "2026-10-27"}


async def test_reconfigure_keeps_totals_and_changes_sensors(hass, freezer):
    add_source(hass, "AC", POWER, "ac")
    entry = make_entry(sub(**AC, sensors=["cost_total"]))
    await setup(hass, entry)
    power(hass, 1000)
    await tick(hass, freezer, hours=1)
    flows = hass.config_entries.subentries
    result = await flows.async_init(
        (entry.entry_id, TYPE), context={"source": "reconfigure", "subentry_id": "ac"}
    )
    assert result["step_id"] == "settings"
    assert default(result, "source") == POWER
    assert default(result, "use_off") is True
    assert default(result, "calculation_sensors") == ["cost_total"]
    result = await flows.async_configure(
        result["flow_id"],
        {"name": "New", "use_off": False, "cost_sensors": ["cost_day"],
         "advanced": {"calculation_sensors": [], "update_interval": 1}},
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.subentries["ac"].title == "New"
    assert "off_entity" not in entry.subentries["ac"].data
    assert {e.unique_id for e in own(hass, entry)} == {"ac_cost_day"}
    assert val(hass, "cost_day") == pytest.approx(0.2, abs=0.001)  # was counted all along
