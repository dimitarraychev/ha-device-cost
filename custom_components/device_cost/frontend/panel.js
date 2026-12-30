/* Device Cost Tracker dashboard. No build step and no external libraries. */

// Categorical colors in a fixed, colorblind-checked order; a device keeps its color.
const COLORS = {
  light: ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"],
  dark: ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"],
};
const OTHER = { light: "#8a8a8a", dark: "#8f8f8f" };
const VIEWS = [["day", "Day"], ["week", "7 days"], ["month", "Month"], ["year", "Year"]];
const REFRESH_MS = 60000;
const PLOT_HEIGHT = 240;
const INTEGRATION_URL = "/config/integrations/integration/device_cost";

const esc = (text) =>
  String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const sum = (values) => values.reduce((a, b) => a + b, 0);
const localDate = (iso) => {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d);
};

const STYLE = `
:host { display: block; min-height: 100vh; background: var(--primary-background-color);
  color: var(--primary-text-color); font-family: var(--ha-font-family-body, Roboto, sans-serif);
  -webkit-font-smoothing: antialiased; }
header { position: sticky; top: 0; z-index: 3; display: flex; align-items: center; gap: 8px; box-sizing: border-box;
  height: var(--header-height, 56px); padding: 0 12px; background: var(--app-header-background-color, var(--primary-color));
  color: var(--app-header-text-color, #fff); border-bottom: var(--app-header-border-bottom, none); }
h1 { flex: 1; margin: 0 4px; font-size: 20px; font-weight: 400; }
main { display: grid; gap: 12px; max-width: 1100px; margin: 0 auto; padding: 12px; }
button, .button { font: inherit; color: inherit; background: none; border: 0; cursor: pointer; }
button:focus-visible, a:focus-visible, .band:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
.icon { display: inline-flex; align-items: center; justify-content: center; width: 40px; height: 40px; border-radius: 50%; }
.icon:disabled { opacity: .3; cursor: default; }
.icon svg { width: 24px; height: 24px; fill: currentColor; }
.card { position: relative; box-sizing: border-box; min-width: 0; padding: 16px;
  background: var(--ha-card-background, var(--card-background-color, #fff));
  -webkit-backdrop-filter: var(--ha-card-backdrop-filter, none); backdrop-filter: var(--ha-card-backdrop-filter, none);
  border: var(--ha-card-border-width, 1px) solid var(--ha-card-border-color, var(--divider-color, #e0e0e0));
  border-radius: var(--ha-card-border-radius, 12px); box-shadow: var(--ha-card-box-shadow, none); }
.muted { color: var(--secondary-text-color); }
.tiles { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.tile .value { margin: 4px 0; font-size: 32px; font-weight: 600; line-height: 1.2; }
.tile, .legend, table { font-size: 14px; }
.controls { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.views { display: flex; padding: 3px; border-radius: 999px; background: var(--secondary-background-color); }
.views button { padding: 7px 14px; border-radius: 999px; font-size: 14px; }
.views button[aria-pressed="true"] { background: var(--primary-color); color: var(--text-primary-color, #fff); }
.pager { display: flex; align-items: center; }
.pager span { min-width: 130px; text-align: center; font-size: 14px; font-weight: 500; }
h2 { margin: 0; font-size: 16px; font-weight: 500; }
.head { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; margin-bottom: 8px; }
.head b { font-size: 20px; font-weight: 600; }
.legend { display: flex; flex-wrap: wrap; gap: 4px 16px; margin: 0 0 12px; padding: 0; list-style: none; }
.dot { display: inline-block; flex: none; width: 10px; height: 10px; margin-right: 6px; border-radius: 50%; }
.plot { position: relative; height: ${PLOT_HEIGHT}px; }
.plot svg { display: block; overflow: visible; }
.grid { stroke: var(--divider-color, #e0e0e0); stroke-width: 1; }
text { fill: var(--secondary-text-color); font-size: 12px; font-family: inherit; }
.band { fill: transparent; outline-offset: -2px; }
.band.open { cursor: pointer; }
.band:hover, .band:focus-visible, .band.on { fill: var(--primary-text-color); fill-opacity: .06; }
.tip { position: absolute; top: 0; z-index: 2; box-sizing: border-box; min-width: 170px; max-width: 240px; padding: 10px 12px;
  pointer-events: none; font-size: 13px; line-height: 1.6; border-radius: 8px; color: var(--primary-text-color);
  background: var(--tip-surface); box-shadow: 0 2px 12px rgba(0, 0, 0, .35); }
.tip div { display: flex; align-items: center; }
.tip div span:last-child { margin-left: auto; padding-left: 12px; font-variant-numeric: tabular-nums; }
.tip .name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.share { display: grid; grid-template-columns: 220px 1fr; align-items: center; gap: 24px; }
.donut { position: relative; width: 200px; height: 200px; margin: 0 auto; }
.donut .center { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center;
  pointer-events: none; text-align: center; font-size: 13px; }
.donut .center b { font-size: 22px; font-weight: 600; }
.donut .center span { max-width: 110px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.slice { transition: opacity .15s; }
.donut:hover .slice:not(:hover) { opacity: .45; }
table { width: 100%; border-collapse: collapse; }
th { font-weight: 400; color: var(--secondary-text-color); text-align: right; }
th, td { padding: 9px 0 9px 12px; border-bottom: 1px solid var(--divider-color, #e0e0e0); }
td { text-align: right; font-variant-numeric: tabular-nums; }
tr:last-child td { border-bottom: 0; }
th:first-child, td:first-child { padding-left: 0; text-align: left; }
td:first-child { overflow-wrap: anywhere; }
.who { display: flex; align-items: center; }
.detail { font-size: 12px; }
td a { color: inherit; text-decoration: none; }
td a:hover { text-decoration: underline; }
.empty { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 12px;
  min-height: 160px; text-align: center; }
.plot.empty { min-height: 0; }
.cta { padding: 10px 20px; border-radius: 999px; background: var(--primary-color); color: var(--text-primary-color, #fff);
  text-decoration: none; }
.note { border-left: 4px solid var(--warning-color, #ffa600); }
@media (max-width: 640px) {
  main { gap: 8px; padding: 8px; }
  .tiles { gap: 8px; }
  .tile .value { font-size: 26px; }
  .controls { justify-content: center; }
  .share { grid-template-columns: 1fr; }
}
@media (prefers-reduced-motion: reduce) { .slice { transition: none; } }
`;

const ICONS = {
  menu: "M3,6H21V8H3V6M3,11H21V13H3V11M3,16H21V18H3V16Z",
  prev: "M15.41,16.58L10.83,12L15.41,7.41L14,6L8,12L14,18L15.41,16.58Z",
  next: "M8.59,16.58L13.17,12L8.59,7.41L10,6L16,12L10,18L8.59,16.58Z",
  cog: "M12,15.5A3.5,3.5 0 0,1 8.5,12A3.5,3.5 0 0,1 12,8.5A3.5,3.5 0 0,1 15.5,12A3.5,3.5 0 0,1 12,15.5M19.43,12.97C19.47,12.65 19.5,12.33 19.5,12C19.5,11.67 19.47,11.34 19.43,11L21.54,9.37C21.73,9.22 21.78,8.95 21.66,8.73L19.66,5.27C19.54,5.05 19.27,4.96 19.05,5.05L16.56,6.05C16.04,5.66 15.5,5.32 14.87,5.07L14.5,2.42C14.46,2.18 14.25,2 14,2H10C9.75,2 9.54,2.18 9.5,2.42L9.13,5.07C8.5,5.32 7.96,5.66 7.44,6.05L4.95,5.05C4.73,4.96 4.46,5.05 4.34,5.27L2.34,8.73C2.21,8.95 2.27,9.22 2.46,9.37L4.57,11C4.53,11.34 4.5,11.67 4.5,12C4.5,12.33 4.53,12.65 4.57,12.97L2.46,14.63C2.27,14.78 2.21,15.05 2.34,15.27L4.34,18.73C4.46,18.95 4.73,19.03 4.95,18.95L7.44,17.94C7.96,18.34 8.5,18.68 9.13,18.93L9.5,21.58C9.54,21.82 9.75,22 10,22H14C14.25,22 14.46,21.82 14.5,21.58L14.87,18.93C15.5,18.67 16.04,18.34 16.56,17.94L19.05,18.95C19.27,19.03 19.54,18.95 19.66,18.73L21.66,15.27C21.78,15.05 21.73,14.78 21.54,14.63L19.43,12.97Z",
};
const iconButton = (id, icon, label, extra = "") =>
  `<button class="icon" id="${id}" aria-label="${label}" title="${label}" ${extra}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="${ICONS[icon]}"/></svg></button>`;

class DeviceCostPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._view = "month";
    this._byRoom = false;
    this._date = null; // null: the period that contains today
    this._data = null;
    this._error = false;
    this._request = 0;
    this._onVisible = () => !document.hidden && this._load();
  }

  set hass(hass) {
    const first = !this._hass;
    const look = JSON.stringify([hass.themes?.darkMode, hass.themes?.theme, hass.locale]);
    this._hass = hass;
    if (first && this.isConnected) this._load();
    if (look !== this._look) {
      this._look = look;
      this._render();
    }
  }

  set narrow(narrow) {
    if (narrow === this._narrow) return;
    this._narrow = narrow;
    this._render();
  }

  connectedCallback() {
    this._timer = setInterval(() => {
      const reading = this.shadowRoot.querySelector(".tip, .donut:hover"); // do not pull it away
      if (!document.hidden && !reading) this._load();
    }, REFRESH_MS);
    document.addEventListener("visibilitychange", this._onVisible);
    this._resize = new ResizeObserver(() => this._drawColumns());
    this._resize.observe(this);
    if (this._hass) this._load();
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    document.removeEventListener("visibilitychange", this._onVisible);
    this._resize.disconnect();
  }

  // -- data ---------------------------------------------------------------
  async _load() {
    const request = ++this._request;
    const message = { type: "device_cost/costs", view: this._view };
    if (this._date) message.date = this._date;
    try {
      const data = await this._hass.callWS(message);
      if (request !== this._request) return; // a newer one is on its way
      this._data = data;
      this._error = false;
    } catch (err) {
      if (request !== this._request) return;
      this._error = true;
      setTimeout(() => this.isConnected && this._error && this._load(), 5000);
    }
    this._render();
  }

  _show(view, date) {
    this._view = view;
    this._date = date;
    this._load();
  }

  /** One row per room, with the devices in it added up. */
  _rooms() {
    const rooms = new Map();
    for (const d of this._data.devices) {
      const name = d.area || "No room";
      const room = rooms.get(name);
      if (!room) {
        rooms.set(name, { name, label: name, cost: d.cost, energy: d.energy, has_energy: d.has_energy, members: [d.name] });
        continue;
      }
      room.cost = room.cost.map((v, i) => v + d.cost[i]);
      room.energy = room.energy.map((v, i) => v + d.energy[i]);
      room.has_energy ||= d.has_energy;
      room.members.push(d.name);
    }
    return [...rooms.values()].map((room) => ({ ...room, detail: room.members.join(", ") }));
  }

  /** What is compared: devices or rooms. Everything past the last color is drawn as one "Other". */
  _series() {
    const mode = this._hass.themes?.darkMode ? "dark" : "light";
    const count = {};
    const key = (name) => name.trim().toLowerCase(); // "Air conditioner" and "Air Conditioner" look the same
    for (const d of this._data.devices) count[key(d.name)] = (count[key(d.name)] || 0) + 1;
    const rows = this._byRoom
      ? this._rooms()
      : this._data.devices.map((d) => ({
          ...d,
          label: d.area && count[key(d.name)] > 1 ? `${d.area} ${d.name}` : d.name, // where there is no room for a second line
          detail: d.area,
        }));
    const devices = rows.map((d, i) => ({ ...d, color: COLORS[mode][i] || OTHER[mode], total: sum(d.cost) }));
    const drawn = devices.slice(0, COLORS[mode].length);
    const rest = devices.slice(COLORS[mode].length);
    if (rest.length) {
      const cost = rest[0].cost.map((_, i) => sum(rest.map((d) => d.cost[i])));
      drawn.push({ name: "Other", label: `Other (${rest.length})`, color: OTHER[mode], cost, total: sum(cost) });
    }
    return { devices, drawn };
  }

  // -- text ---------------------------------------------------------------
  get _language() {
    return this._hass.locale?.language || "en";
  }

  _number(value, options) {
    const separators = { comma_decimal: "en-US", decimal_comma: "de", space_comma: "fr", quote_decimal: "de-CH" };
    const language = separators[this._hass.locale?.number_format] || this._language;
    return new Intl.NumberFormat(language, options).format(value);
  }

  _money(value, digits = 2) {
    const small = digits === 2 && value > 0 && value < 0.005;
    const options = { minimumFractionDigits: digits, maximumFractionDigits: digits };
    const shown = small ? 0.01 : value;
    let text;
    try {
      text = this._number(shown, { style: "currency", currency: this._data.currency, ...options });
    } catch (err) {
      text = `${this._number(shown, options)} ${this._data.currency}`; // not a currency code
    }
    return small ? `<${text}` : text;
  }

  _energy(kwh) {
    const small = kwh > 0 && kwh < 0.005;
    return `${small ? "&lt;" : ""}${this._number(small ? 0.01 : kwh, { maximumFractionDigits: 2 })} kWh`;
  }

  _day(iso, options) {
    return new Intl.DateTimeFormat(this._language, options).format(localDate(iso));
  }

  _hour(hour) {
    const format = this._hass.locale?.time_format;
    const options = { hour: "2-digit", minute: "2-digit" };
    if (format === "12" || format === "24") options.hourCycle = format === "12" ? "h12" : "h23";
    return new Intl.DateTimeFormat(this._language, options).format(new Date(2000, 0, 1, hour));
  }

  _periodName() {
    const { view, start, end, today } = this._data;
    if (view === "day") return start === today ? "Today" : this._day(start, { weekday: "short", day: "numeric", month: "short" });
    if (view === "month") return this._day(start, { month: "long", year: "numeric" });
    if (view === "year") return this._day(start, { year: "numeric" });
    const short = { day: "numeric", month: "short" };
    return `${this._day(start, short)} – ${this._day(end, short)}`;
  }

  _bucketName(i, long) {
    const bucket = this._data.buckets[i];
    if (this._data.view === "day") return long ? `${this._hour(bucket)} – ${this._hour((bucket + 1) % 24)}` : this._hour(bucket);
    if (this._data.view === "year") return this._day(bucket, long ? { month: "long", year: "numeric" } : { month: "short" });
    if (long) return this._day(bucket, { weekday: "long", day: "numeric", month: "long" });
    return this._day(bucket, this._data.view === "week" ? { weekday: "short", day: "numeric" } : { day: "numeric" });
  }

  // -- page ----------------------------------------------------------------
  _render() {
    if (!this._hass) return;
    const focused = this.shadowRoot.activeElement?.id;
    const admin = this._hass.user?.is_admin;
    const dark = this._hass.themes?.darkMode;
    this.shadowRoot.innerHTML = `
      <style>${STYLE} :host { --tip-surface: ${dark ? "#2b2b2b" : "#ffffff"}; color-scheme: ${dark ? "dark" : "light"}; }</style>
      <header>
        ${this._narrow ? iconButton("menu", "menu", "Open the menu") : ""}
        <h1>Device Cost</h1>
        ${admin ? iconButton("settings", "cog", "Devices and settings") : ""}
      </header>
      <main>${this._content(admin)}</main>`;
    this._listen();
    this._drawColumns();
    if (focused) this.shadowRoot.getElementById(focused)?.focus();
  }

  _content(admin) {
    if (!this._data)
      return `<div class="card empty muted" role="status">${this._error ? "The costs are not available right now. Trying again …" : "Loading …"}</div>`;
    const { summary, devices, price_missing: priceMissing } = this._data;
    if (!devices.length)
      return `<div class="card empty"><h2>No devices yet</h2>
        <div class="muted">Add a device to see what it costs.</div>
        ${admin ? `<a class="cta" href="${INTEGRATION_URL}">Add a device</a>` : ""}</div>`;
    const tile = (label, value, before, beforeLabel) => `<div class="card tile">
        <div class="muted">${label}</div><div class="value">${esc(this._money(value))}</div>
        <div class="muted">${beforeLabel} ${esc(this._money(before))}</div></div>`;
    const { drawn, devices: all } = this._series();
    const total = sum(all.map((d) => d.total));
    const columns = { day: "Cost per hour", week: "Cost per day", month: "Cost per day", year: "Cost per month" };
    return `
      ${this._error ? '<div class="card note" role="status">Not updated: Home Assistant did not answer. Trying again …</div>' : ""}
      ${priceMissing ? '<div class="card note">There is no electricity price yet, so some costs are not counted. Check the price sensor in the settings.</div>' : ""}
      <div class="tiles">
        ${tile("Today", summary.today, summary.yesterday, "Yesterday")}
        ${tile("This month", summary.month, summary.last_month, "Last month")}
      </div>
      <div class="controls">
        <div class="views" role="group" aria-label="Period">
          ${VIEWS.map(([key, label]) => `<button id="view-${key}" data-view="${key}" aria-pressed="${key === this._view}">${label}</button>`).join("")}
        </div>
        ${all.some((d) => d.area) || this._byRoom ? `<div class="views" role="group" aria-label="Compare">
          <button id="by-device" data-rooms="" aria-pressed="${!this._byRoom}">Devices</button>
          <button id="by-room" data-rooms="1" aria-pressed="${this._byRoom}">Rooms</button>
        </div>` : ""}
        <div class="pager">
          ${iconButton("earlier", "prev", "Earlier", this._data.earlier ? "" : "disabled")}
          <span aria-live="polite">${esc(this._periodName())}</span>
          ${iconButton("later", "next", "Later", this._data.later ? "" : "disabled")}
        </div>
      </div>
      <section class="card">
        <div class="head"><h2>${columns[this._data.view]}</h2><b>${esc(this._money(total))}</b></div>
        ${drawn.length > 1 ? `<ul class="legend">${drawn.map((d) => `<li><i class="dot" style="background:${d.color}"></i>${esc(d.label)}</li>`).join("")}</ul>` : ""}
        <div class="plot" id="plot"></div>
      </section>
      <section class="card">
        <div class="head"><h2>${this._byRoom ? "Cost by room" : "Cost by device"}</h2></div>
        <div class="${total > 0 && drawn.length > 1 ? "share" : ""}">
          ${total > 0 && drawn.length > 1 ? this._donut(drawn, total) : ""}
          ${this._table(all, total, admin)}
        </div>
      </section>`;
  }

  _donut(drawn, total) {
    const parts = drawn.filter((d) => d.total > 0);
    const whole = sum(parts.map((d) => d.total));
    const [size, outer, inner] = [200, 98, 62];
    const point = (r, a) => `${size / 2 + r * Math.sin(a)},${size / 2 - r * Math.cos(a)}`;
    let angle = 0;
    const slices = parts.map((d) => {
      const sweep = (d.total / whole) * 2 * Math.PI;
      const [from, to] = [angle, angle + Math.min(sweep, 2 * Math.PI - 0.0001)];
      angle += sweep;
      // The same 2px gap at both edges, but never so wide that a small share disappears.
      const gap = (r) => (parts.length > 1 ? Math.min(1 / r, sweep / 4) : 0);
      const large = to - from > Math.PI ? 1 : 0;
      const path = `M${point(outer, from + gap(outer))}A${outer},${outer} 0 ${large} 1 ${point(outer, to - gap(outer))}L${point(inner, to - gap(inner))}A${inner},${inner} 0 ${large} 0 ${point(inner, from + gap(inner))}Z`;
      return `<path class="slice" d="${path}" fill="${d.color}" data-name="${esc(d.label)}" data-cost="${esc(this._money(d.total))}" data-share="${esc(this._percent(d.total / total))}"/>`;
    });
    const label = parts.map((d) => `${d.label} ${this._percent(d.total / total)}`).join(", ");
    return `<div class="donut"><svg viewBox="0 0 ${size} ${size}" width="${size}" height="${size}" role="img" aria-label="${esc(`Share of the cost: ${label}`)}">${slices.join("")}</svg>
      <div class="center" id="center">${this._center("Total", this._money(total))}</div></div>`;
  }

  _center(name, value, share = "") {
    return `<span class="muted">${esc(name)}</span><b>${esc(value)}</b>${share ? `<span class="muted">${esc(share)}</span>` : ""}`;
  }

  _percent(share) {
    if (share > 0 && share < 0.01) return `<${this._number(0.01, { style: "percent" })}`;
    return this._number(share, { style: "percent" });
  }

  _table(devices, total, admin) {
    const rows = [...devices].sort((a, b) => b.total - a.total).map((d) => {
      const name = d.device_id && admin ? `<a href="/config/devices/device/${esc(d.device_id)}">${esc(d.name)}</a>` : esc(d.name);
      const energy = d.has_energy ? this._energy(sum(d.energy)) : "–";
      return `<tr><td><div class="who"><i class="dot" style="background:${d.color}"></i><div>${name}${d.detail ? `<div class="muted detail">${esc(d.detail)}</div>` : ""}</div></div></td><td>${energy}</td>
        <td>${total > 0 ? esc(this._percent(d.total / total)) : "–"}</td><td>${esc(this._money(d.total))}</td></tr>`;
    });
    return `<table><thead><tr><th scope="col">${this._byRoom ? "Room" : "Device"}</th><th scope="col">Energy</th><th scope="col">Share</th><th scope="col">Cost</th></tr></thead>
      <tbody>${rows.join("")}</tbody></table>`;
  }

  // -- column chart ----------------------------------------------------------
  _drawColumns() {
    const plot = this.shadowRoot.getElementById("plot");
    if (!plot || !plot.clientWidth) return;
    const { drawn } = this._series();
    const count = this._data.buckets.length;
    const totals = this._data.buckets.map((_, i) => sum(drawn.map((d) => Math.max(0, d.cost[i]))));
    const highest = Math.max(...totals);
    plot.classList.toggle("empty", !highest);
    if (!highest) {
      plot.innerHTML = '<span class="muted">Nothing counted in this period yet.</span>';
      return;
    }

    // Clean steps: 1, 2 or 5 times a power of ten, about four of them.
    const scale = Math.max(highest, 0.01); // no axis in fractions of a cent
    const raw = scale / 4;
    const power = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 5, 10].find((s) => s * power >= raw) * power;
    const steps = Math.ceil(scale / step - 1e-9);
    const digits = step >= 1 ? 0 : Math.max(2, Math.ceil(-Math.log10(step) - 1e-9));
    const tickText = (i) => this._money(i * step, digits);
    const width = plot.clientWidth;
    const left = Math.max(...[0, steps].map((i) => tickText(i).length)) * 7 + 8;
    const [top, bottom] = [8, PLOT_HEIGHT - 24];
    const y = (value) => bottom - (value / (step * steps)) * (bottom - top);
    const slot = (width - left) / count;
    const bar = Math.min(24, Math.max(3, slot * 0.7));

    const grid = Array.from({ length: steps + 1 }, (_, i) =>
      `<line class="grid" x1="${left}" x2="${width}" y1="${y(i * step)}" y2="${y(i * step)}"/>
       <text x="${left - 8}" y="${y(i * step) + 4}" text-anchor="end">${esc(tickText(i))}</text>`);

    const widest = Math.max(...this._data.buckets.map((_, i) => this._bucketName(i).length)) * 7 + 10;
    const every = [1, 2, 3, 4, 6, 7, 12].find((n) => n * slot >= widest) || count;
    const columns = this._data.buckets.map((_, i) => {
      const middle = left + slot * (i + 0.5);
      const x = middle - bar / 2;
      const parts = drawn.filter((d) => d.cost[i] > 0);
      let base = 0;
      const segments = parts.map((d, n) => {
        const low = y(base) - (n ? 2 : 0); // a gap instead of a border
        base += d.cost[i];
        const high = Math.min(y(base), low - 0.5);
        const last = n === parts.length - 1;
        const r = last ? Math.min(4, bar / 2, low - high) : 0;
        return `<path fill="${d.color}" d="M${x},${low}V${high + r}Q${x},${high} ${x + r},${high}H${x + bar - r}Q${x + bar},${high} ${x + bar},${high + r}V${low}Z"/>`;
      });
      const label = i % every ? "" : `<text x="${middle}" y="${PLOT_HEIGHT - 6}" text-anchor="middle">${esc(this._bucketName(i))}</text>`;
      return segments.join("") + label;
    });
    const canOpen = (i) => this._opens(i) && totals[i] > 0;
    const bands = totals.map((value, i) =>
      `<rect class="band ${canOpen(i) ? "open" : ""}" data-i="${i}" x="${left + slot * i}" y="${top}" width="${slot}" height="${bottom - top}" rx="4"
        tabindex="${value > 0 ? 0 : -1}" role="${canOpen(i) ? "button" : "img"}" aria-label="${esc(`${this._bucketName(i, true)}: ${this._money(value)}`)}"/>`);

    plot.innerHTML = `<svg width="${width}" height="${PLOT_HEIGHT}">${grid.join("")}${columns.join("")}${bands.join("")}</svg>`;
    plot.querySelectorAll(".band").forEach((band) => {
      const i = Number(band.dataset.i);
      const show = () => this._tip(plot, drawn, i, totals[i], left + slot * (i + 0.5), width);
      band.addEventListener("pointerenter", show);
      band.addEventListener("focus", show);
      band.addEventListener("pointerleave", (ev) => ev.pointerType === "mouse" && this._hideTip(plot));
      band.addEventListener("blur", () => this._hideTip(plot));
      band.addEventListener("pointerdown", (ev) => {
        // Touch: the first tap shows the values, the second one opens.
        this._armed = ev.pointerType === "mouse" || this._tapped === i;
        this._tapped = i;
        show();
      });
      band.addEventListener("click", () => this._armed && canOpen(i) && this._open(i));
      band.addEventListener("keydown", (ev) => (ev.key === "Enter" || ev.key === " ") && canOpen(i) && (ev.preventDefault(), this._open(i)));
    });
  }

  /** Whether a column leads to a more detailed view. Hours are kept for a month. */
  _opens(i) {
    if (this._data.view === "year") return true;
    if (this._data.view === "day") return false;
    return localDate(this._data.today) - localDate(this._data.buckets[i]) < 31 * 86400000;
  }

  _open(i) {
    this._tapped = null;
    this._show(this._data.view === "year" ? "month" : "day", this._data.buckets[i]);
  }

  _tip(plot, drawn, i, total, x, width) {
    this._hideTip(plot);
    const rows = drawn.filter((d) => d.cost[i] > 0).sort((a, b) => b.cost[i] - a.cost[i]);
    if (!rows.length) return;
    const tip = document.createElement("div");
    tip.className = "tip";
    tip.innerHTML = `<div class="muted">${esc(this._bucketName(i, true))}</div>
      ${rows.map((d) => `<div><i class="dot" style="background:${d.color}"></i><span class="name">${esc(d.label)}</span><span>${esc(this._money(d.cost[i]))}</span></div>`).join("")}
      ${rows.length > 1 ? `<div><b>Total</b><span><b>${esc(this._money(total))}</b></span></div>` : ""}`;
    plot.append(tip);
    const beside = x + 16 + tip.offsetWidth <= width ? x + 16 : x - 16 - tip.offsetWidth;
    tip.style.left = `${Math.max(0, beside)}px`;
    plot.querySelector(`.band[data-i="${i}"]`)?.classList.add("on");
  }

  _hideTip(plot) {
    plot.querySelector(".tip")?.remove();
    plot.querySelectorAll(".band.on").forEach((band) => band.classList.remove("on"));
  }

  // -- events ------------------------------------------------------------------
  _listen() {
    const on = (id, handler) => this.shadowRoot.getElementById(id)?.addEventListener("click", handler);
    on("menu", () => this.dispatchEvent(new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true })));
    on("settings", () => this._navigate(INTEGRATION_URL));
    on("earlier", () => this._show(this._view, this._data.earlier));
    on("later", () => this._show(this._view, this._data.later));
    this.shadowRoot.querySelectorAll("[data-view]").forEach((button) =>
      button.addEventListener("click", () => this._show(button.dataset.view, null)));
    this.shadowRoot.querySelectorAll("a[href^='/']").forEach((link) =>
      link.addEventListener("click", (ev) => {
        if (ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
        ev.preventDefault();
        this._navigate(link.getAttribute("href"));
      }));
    this.shadowRoot.querySelectorAll("[data-rooms]").forEach((button) =>
      button.addEventListener("click", () => {
        this._byRoom = Boolean(button.dataset.rooms);
        this._render();
      }));
    const center = this.shadowRoot.getElementById("center");
    const whole = center?.innerHTML;
    this.shadowRoot.querySelectorAll(".slice").forEach((slice) => {
      const { name, cost, share } = slice.dataset;
      slice.addEventListener("pointerenter", () => (center.innerHTML = this._center(name, cost, share)));
      slice.addEventListener("pointerleave", () => (center.innerHTML = whole));
    });
  }

  _navigate(path) {
    history.pushState(null, "", path);
    window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
  }
}

if (!customElements.get("device-cost-panel")) customElements.define("device-cost-panel", DeviceCostPanel);
