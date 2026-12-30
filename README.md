# Device Cost Tracker

A Home Assistant custom integration that shows what each device **costs today and this month**, and what all of them cost together. Pick a device; its entities are scanned and the cost is calculated from the best one. A dashboard is included. No helpers or dashboard cards needed.

![Dashboard with sample data](docs/dashboard.png)

Requires Home Assistant **2026.12+**. Tested against 2026.12.4.

## Install
1. In the Marketplace (HACS), add this repository as a custom repository, category **Integration**, and download it.
2. Settings → Devices & Services → **Add integration** → **Device Cost Tracker**. If it is not listed, restart Home Assistant first.
3. Choose the **shared price**: a price sensor, a fixed price, or both (the fixed price is then used until the sensor has a value).

Change the price, currency, total sensors or dashboard later with the cog of the service itself.

## Add a device
Click **Add device** and pick the device. Its own entities are scanned for something to calculate the cost from, best first:

| Found | Cost | Good to know |
|---|---|---|
| Energy total (kWh) | energy × price | Also counts what was used while Home Assistant was down |
| Power (W) | power over time × price | Does not count while Home Assistant is down |
| Cost total (money) | the cost total itself | Your price is not used |

Sensors that are not the device's use are skipped, such as energy saved, returned or produced, the last cycle, limits, and helpers attached to the device. If nothing is left, you are told why. A suitable sensor that is disabled is named, so you can enable it.

If the device can be used, the best source is preselected and you can submit right away, or change:
- **Calculate the cost from**: any other source that was found.
- **Count power as 0 W while … is off**: offered when the device has power and, for example, a climate entity. For devices that keep reporting power when off. Turn it off to include standby use.
- **Cost sensors**: *Cost today* and *Cost monthly*, both on by default.
- **Electricity price**: shared, an own price sensor or an own fixed price.
- **Advanced**: calculation sensors, calculation method and update interval.

The cog next to a device changes any of this later. What was counted so far is kept.

**Totals that only move now and then:** some devices add to their energy total only when a cycle ends. The cost then jumps at that moment. If you want it to rise while the device runs, choose its power instead.

Only entities that belong to a device can be used.

## Dashboard
**Device Cost** in the sidebar shows today and this month, a chart by hour, day or month, and what each device costs and uses. Switch between **Devices** and **Rooms** to compare whole rooms; rooms are the areas set in Home Assistant. Click a column to look closer (on a phone, tap twice).

It keeps its own history, so it works with every sensor turned off and does not depend on the recorder: by the hour for 31 days, by the day for 3 years. Hide it with the cog of the service.

## Entities
**All devices together** (on the *Device Cost Tracker* service):

| Entity | Meaning |
|---|---|
| Total cost today | Cost of all devices since midnight |
| Total cost monthly | Cost of all devices since the 1st |

**Each device** (shown on the device that owns the source entity; without one, names start with the name you chose):

| Entity | Created | Meaning |
|---|---|---|
| Cost today, Cost monthly | By default | Since midnight / since the 1st |
| Power effective | If ticked | Power that counts, 0 W while off. Needs power. |
| Cost rate | If ticked | Cost per hour right now. Needs power. |
| Energy today, monthly, total | If ticked | Energy in kWh. Needs power or an energy total. |
| Cost total | If ticked | Cost since the device was added |

Today and monthly sensors have a `last_period` attribute with the previous day or month.

## Rules
- Counting starts when you add a device; earlier usage is not included.
- Every device counts towards the totals, also with all its own sensors turned off. Removing a device deletes its history and takes its cost out of the current totals.
- Everything is counted in the background, so a sensor you turn on later shows the right value straight away.
- `unknown` / `unavailable` power adds nothing. An unavailable on/off entity keeps its last known state.
- While a price sensor is unavailable, the last known price is used, also after a restart. A new price applies from that moment.
- Price units such as EUR/kWh and EUR/MWh are understood. Without a unit, per kWh is assumed.
- Power only: usage while Home Assistant is down is not counted. With an energy or cost total it is, on the day it comes back.
- An energy or cost total that resets to 0, or briefly reports 0, never adds or removes anything.
- Renaming source entities or price sensors is followed automatically.

## Database load
Cost and energy sensors update once per update interval (default 5 min), and only when the value changed. Power effective and cost rate, if created, update with every power reading.
