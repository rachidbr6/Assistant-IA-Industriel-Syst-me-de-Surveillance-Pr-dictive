/* Assistant IA industriel: supervision client (no build step, no dependency). */
"use strict";

// ------------------------------------------------------------------------------------------------
// Utilities
// ------------------------------------------------------------------------------------------------
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ESC[c]);
const nf = (v, d = 1) => (v == null || Number.isNaN(+v) ? "–"
  : Number(v).toLocaleString("fr-FR", { minimumFractionDigits: d, maximumFractionDigits: d }));
const hhmm = (iso) => (iso ? iso.slice(11, 16) : "");
const dayTime = (iso) => {
  if (!iso) return "";
  const d = new Date(iso);
  return `${d.toLocaleDateString("fr-FR", { day: "numeric", month: "short" })} ${iso.slice(11, 16)}`;
};
const durationText = (h) => (h == null ? "–" : h < 1 ? `${Math.max(1, Math.round(h * 60))} min` : `${nf(h, 1)} h`);
const PRIO = { Critique: "p1", "Élevée": "p2", "Modérée": "p3" };
const PRIO_RANK = { Critique: 3, "Élevée": 2, "Modérée": 1 };
const URG_TEXT = { Critique: "Critique", "Élevée": "Élevée", "Modérée": "Modérée", Faible: "Faible" };

async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: {} };
  if (opts.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, init);
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch (_) { /* not JSON */ }
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return res.status === 204 ? null : res.json();
}

let toastTimer = null;
function toast(html) {
  const el = $("#toast");
  el.innerHTML = html;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 5000);
}

function prioBadge(priority, unacked = false) {
  const cls = PRIO[priority] || "p0";
  return `<span class="prio ${cls}${unacked ? " unacked" : ""}"><i aria-hidden="true"></i>${esc(priority)}</span>`;
}
function urgencyBadge(u) {
  return u === "Faible" ? `<span class="prio p0"><i aria-hidden="true"></i>Faible</span>` : prioBadge(URG_TEXT[u] || u);
}

// ------------------------------------------------------------------------------------------------
// Equipment pictograms (line art, gray: equipment is never coloured on a high-performance HMI)
// ------------------------------------------------------------------------------------------------
const PICT = {
  pump: `<svg viewBox="0 0 64 48" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
    <rect x="3" y="15" width="22" height="16" rx="2"/><path d="M7 15v16M11 15v16M15 15v16"/>
    <path d="M25 23h6"/><circle cx="42" cy="23" r="11"/><path d="M42 12h14v7"/><path d="M42 23l6-6"/>
    <path d="M2 40h60M10 31v9M44 34v6"/></svg>`,
  compressor: `<svg viewBox="0 0 64 48" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
    <rect x="4" y="8" width="34" height="30" rx="2"/><path d="M10 14h22M10 19h22M10 24h22"/>
    <circle cx="21" cy="31" r="3"/><rect x="44" y="12" width="14" height="26" rx="7"/><path d="M38 18h6M2 42h60"/></svg>`,
  conveyor: `<svg viewBox="0 0 64 48" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
    <circle cx="10" cy="24" r="6"/><circle cx="54" cy="24" r="6"/><path d="M10 18h44M10 30h44"/>
    <rect x="20" y="10" width="10" height="8"/><rect x="36" y="10" width="10" height="8"/>
    <path d="M14 30l-4 12M50 30l4 12M2 42h60"/></svg>`,
  fan: `<svg viewBox="0 0 64 48" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
    <circle cx="26" cy="24" r="16"/><circle cx="26" cy="24" r="3"/>
    <path d="M26 21c0-6 3-9 8-9M29 24c6 0 9 3 9 8M26 27c0 6-3 9-8 9M23 24c-6 0-9-3-9-8"/>
    <path d="M42 16h18v16H42M2 44h60"/></svg>`,
};

// ------------------------------------------------------------------------------------------------
// Application state
// ------------------------------------------------------------------------------------------------
const S = {
  plant: null,            // latest plant state (assets, alarm summary, plant time)
  catalogue: {},          // id -> static description
  info: {},               // id -> model info (sigma per sensor, faults…)
  history: {},            // id -> trend arrays, appended from the live stream
  alarmsActive: [],
  view: null,
  windowMin: 240,
  connected: false,
};
const ASSET_IDS = () => Object.keys(S.catalogue);

function tickTime(tick) {
  const t0 = new Date(S.plant.time).getTime();
  return new Date(t0 - (S.plant.tick - tick) * S.plant.tick_seconds * 1000);
}
const fmtClock = (d) => d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });

function sensorMeta(id, key) {
  const info = S.info[id];
  const cat = S.catalogue[id];
  const s = (info ? info.sensors : cat.sensors).find((x) => x.key === key);
  return s;
}
function assetAlarms(id) { return S.alarmsActive.filter((a) => a.asset_id === id && !a.cleared_at); }
function worstPriority(alarms) {
  return alarms.reduce((w, a) => (PRIO_RANK[a.priority] > (PRIO_RANK[w] || 0) ? a.priority : w), null);
}

function statusBadge(id) {
  const a = S.plant.assets[id];
  const alarms = assetAlarms(id);
  if (alarms.length) {
    const worst = worstPriority(alarms);
    const unacked = alarms.some((x) => !x.acked_at);
    const cls = PRIO[worst];
    const text = `${alarms.length > 1 ? `${alarms.length} alarmes, la plus haute` : "Alarme"} ${worst.toLowerCase()}`;
    return `<span class="prio ${cls}${unacked ? " unacked" : ""}"><i aria-hidden="true"></i>${esc(text)}</span>`;
  }
  if (a.inhibited) return `<span class="prio p0"><i aria-hidden="true"></i>Remise en service</span>`;
  if (a.status === "surveillance") return `<span class="prio p0"><i aria-hidden="true"></i>Sous surveillance</span>`;
  return `<span class="tag-status normal">En service, normal</span>`;
}

// ------------------------------------------------------------------------------------------------
// Chrome: navigation, clock, alarm banner
// ------------------------------------------------------------------------------------------------
function renderNav() {
  const route = location.hash || "#/";
  const items = [["#/", "Vue d'ensemble"], "sep",
    ...ASSET_IDS().map((id) => [`#/equipement/${id}`, id]), "sep",
    ["#/alarmes", "Alarmes"], ["#/diagnostics", "Diagnostics"], ["#/ordres", "Ordres de travail"], ["#/modele", "Modèle et performances"]];
  $("#nav").innerHTML = items.map((it) => {
    if (it === "sep") return `<span class="sep" aria-hidden="true"></span>`;
    const [href, label] = it;
    const current = href === "#/" ? route === "#/" || route === "" : route.startsWith(href);
    let mark = "";
    if (S.plant && S.plant.assets[label]) {
      const worst = worstPriority(assetAlarms(label));
      if (worst) mark = `<span class="prio ${PRIO[worst]}"><i aria-hidden="true"></i><span class="visually-hidden">${esc(worst)}</span></span>`;
    }
    if (label === "Alarmes" && S.plant) {
      const n = S.plant.alarm_summary.active;
      if (n) mark = `<span class="prio ${PRIO[worstPriority(S.alarmsActive.filter((a) => !a.cleared_at))] || "p0"}"><i aria-hidden="true"></i>${n}</span>`;
    }
    return `<a href="${href}"${current ? ' aria-current="page"' : ""}>${mark}${esc(label)}</a>`;
  }).join("");
}

function renderClock() {
  if (!S.plant) return;
  const d = new Date(S.plant.time);
  $("#clock").textContent = `${d.toLocaleDateString("fr-FR", { weekday: "short", day: "numeric", month: "short" })} ${fmtClock(d)}`;
  $("#speed").textContent = `Temps simulé ×${Math.round(S.plant.speed)}`;
}

function renderBanner() {
  const el = $("#banner");
  const list = S.alarmsActive;
  const live = list.filter((a) => !a.cleared_at);
  const unacked = list.filter((a) => !a.acked_at);
  const pick = [...unacked, ...live].sort((a, b) => (PRIO_RANK[b.priority] - PRIO_RANK[a.priority]) || (b.id - a.id))[0];
  if (!pick) {
    el.innerHTML = `<div class="msg quiet">Aucune alarme active. Les quatre équipements fonctionnent dans leur comportement normal prédit.</div>`;
    return;
  }
  el.innerHTML = `
    <div class="msg">${prioBadge(pick.priority, !pick.acked_at)}
      <b class="tag">${esc(pick.asset_id)}</b><span class="text">${esc(pick.message)}</span>
      <span class="muted num">${hhmm(pick.raised_at)}${pick.cleared_at ? ", terminée" : ""}</span></div>
    <div class="counts"><span><b>${live.length}</b> active${live.length > 1 ? "s" : ""}</span><span><b>${unacked.length}</b> non acquittée${unacked.length > 1 ? "s" : ""}</span></div>
    ${!pick.acked_at ? `<button class="btn small" data-ack="${pick.id}">Acquitter</button>` : ""}
    <a class="btn small" href="#/alarmes">Voir les alarmes</a>`;
}

async function refreshAlarms() {
  S.alarmsActive = await api("/api/alarms?active=true");
  renderBanner();
  renderNav();
}

document.addEventListener("click", async (e) => {
  const ack = e.target.closest("[data-ack]");
  if (ack) {
    await api(`/api/alarms/${ack.dataset.ack}/ack`, { method: "POST" });
    await refreshAlarms();
    S.view?.onEvent?.({ type: "ack" });
  }
});

// ------------------------------------------------------------------------------------------------
// Analog indicator (HP-HMI): scale, alarm zones, predicted normal corridor, limit ticks, pointer
// ------------------------------------------------------------------------------------------------
function gauge(id, key, value, expected, big = false) {
  const s = sensorMeta(id, key);
  const [lo, hi] = s.scale;
  const pct = (v) => Math.max(0, Math.min(100, ((v - lo) / (hi - lo)) * 100));
  const sigma = s.sigma || 0;
  const bandLo = pct(expected - 3 * sigma), bandHi = pct(expected + 3 * sigma);
  const highAlarm = s.high != null && value > s.high;
  const lowAlarm = s.low != null && value < s.low;
  const z = sigma ? (value - expected) / sigma : 0;
  const parts = [
    `<div class="g-track"></div>`,
    s.high != null ? `<div class="g-zone" style="left:${pct(s.high)}%;right:0"></div><div class="g-lim" style="left:${pct(s.high)}%"></div>` : "",
    s.low != null ? `<div class="g-zone" style="left:0;width:${pct(s.low)}%"></div><div class="g-lim" style="left:${pct(s.low)}%"></div>` : "",
    `<div class="g-band" style="left:${bandLo}%;width:${Math.max(0.6, bandHi - bandLo)}%"></div>`,
    `<div class="g-ptr" style="left:${pct(value)}%"></div>`,
  ].join("");
  const flag = highAlarm || lowAlarm ? `<span class="prio p1 alarm-flag"><i aria-hidden="true"></i><span class="visually-hidden">Seuil franchi</span></span>` : "";
  const limits = [s.low != null ? `seuil bas ${nf(s.low, s.decimals)}` : "", s.high != null ? `seuil haut ${nf(s.high, s.decimals)}` : ""].filter(Boolean).join(", ");
  return `<div class="ai-row${big ? " big" : ""}">
    <span class="lbl">${esc(s.label)}</span>
    <span class="val">${flag}${nf(value, s.decimals)} <span class="unit">${esc(s.unit)}</span></span>
    <div class="gauge" role="img" aria-label="${esc(s.label)} ${nf(value, s.decimals)} ${esc(s.unit)}, attendu ${nf(expected, s.decimals)}${limits ? `, ${limits}` : ""}">${parts}</div>
    ${big ? `<span class="sub"><span>Attendu ${nf(expected, s.decimals)} ${esc(s.unit)}</span><span class="num">${z >= 0 ? "+" : "−"}${nf(Math.abs(z), 1)} σ</span></span>` : ""}
  </div>`;
}

function meterClass(health) { return health < 35 ? "critical" : health < 60 ? "serious" : health < 85 ? "watch" : ""; }

// ------------------------------------------------------------------------------------------------
// Trend charts (small multiples sharing the time axis): measured line, predicted corridor,
// limits as reference lines, alarm markers, crosshair + tooltip, table view.
// ------------------------------------------------------------------------------------------------
function niceStep(range, count) {
  const raw = range / Math.max(1, count);
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  return (norm < 1.5 ? 1 : norm < 3 ? 2 : norm < 7 ? 5 : 10) * mag;
}

function trendSVG(cfg) {
  const { width, height, ticks, series, lower, upper, refs = [], alarms = [], decimals = 1, area = false, yMin, yMax } = cfg;
  const padL = 46, padR = 96, padT = 8, padB = 20;
  const w = Math.max(120, width - padL - padR), h = height - padT - padB;
  const n = ticks.length;
  if (!n) return { svg: `<svg width="${width}" height="${height}"></svg>`, X: () => 0, Y: () => 0, t0: 0, t1: 1, padL, w };
  let lo = yMin ?? Infinity, hi = yMax ?? -Infinity;
  if (yMin == null || yMax == null) {
    const vals = [...series, ...(lower || []), ...(upper || []), ...refs.map((r) => r.value)].filter((v) => v != null && Number.isFinite(v));
    if (yMin == null) lo = Math.min(...vals);
    if (yMax == null) hi = Math.max(...vals);
  }
  if (hi - lo < 1e-9) { hi += 1; lo -= 1; }
  const step = niceStep(hi - lo, 3);
  lo = Math.floor(lo / step) * step;
  hi = Math.ceil(hi / step) * step;
  const t0 = ticks[0], t1 = Math.max(ticks[n - 1], t0 + 1);
  const X = (t) => padL + ((t - t0) / (t1 - t0)) * w;
  const Y = (v) => padT + (1 - (v - lo) / (hi - lo)) * h;
  const out = [];
  for (let v = lo; v <= hi + step / 2; v += step) {
    out.push(`<line class="grid-line" x1="${padL}" x2="${padL + w}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}"/>`);
    out.push(`<text x="${padL - 6}" y="${(Y(v) + 4).toFixed(1)}" text-anchor="end" class="num">${nf(v, step < 1 ? (step < 0.1 ? 2 : 1) : 0)}</text>`);
  }
  // Time axis: one label per hour (or half-hour on short windows).
  const minutes = ((t1 - t0) * S.plant.tick_seconds) / 60;
  const every = minutes <= 90 ? 15 : minutes <= 300 ? 60 : 120;
  const first = tickTime(t0);
  const startMin = first.getHours() * 60 + first.getMinutes() + first.getSeconds() / 60;
  const ticksPerMin = 60 / S.plant.tick_seconds;
  for (let m = Math.ceil(startMin / every) * every; ; m += every) {
    const t = t0 + (m - startMin) * ticksPerMin;
    if (t > t1) break;
    const hh = String(Math.floor((m / 60) % 24)).padStart(2, "0"), mm = String(Math.round(m % 60)).padStart(2, "0");
    out.push(`<line class="axis" x1="${X(t).toFixed(1)}" x2="${X(t).toFixed(1)}" y1="${padT + h}" y2="${padT + h + 4}"/>`);
    out.push(`<text x="${X(t).toFixed(1)}" y="${padT + h + 15}" text-anchor="middle" class="num">${hh}:${mm}</text>`);
  }
  out.push(`<line class="axis" x1="${padL}" x2="${padL + w}" y1="${padT + h}" y2="${padT + h}"/>`);
  if (lower && upper) {
    const top = ticks.map((t, i) => `${X(t).toFixed(1)},${Y(upper[i]).toFixed(1)}`);
    const bot = ticks.map((t, i) => `${X(t).toFixed(1)},${Y(lower[i]).toFixed(1)}`).reverse();
    out.push(`<polygon class="band" points="${top.join(" ")} ${bot.join(" ")}"/>`);
  }
  for (const r of refs) {
    if (r.value < lo || r.value > hi) continue;
    out.push(`<line class="ref" x1="${padL}" x2="${padL + w}" y1="${Y(r.value).toFixed(1)}" y2="${Y(r.value).toFixed(1)}"/>`);
    out.push(`<text class="ref-label" x="${padL + w + 6}" y="${(Y(r.value) + 4).toFixed(1)}">${esc(r.label)} ${nf(r.value, decimals)}</text>`);
  }
  for (const a of alarms) {
    if (a.tick < t0 || a.tick > t1) continue;
    const x = X(a.tick).toFixed(1);
    out.push(`<line class="alarm-mark" x1="${x}" x2="${x}" y1="${padT}" y2="${padT + h}"/>`);
    out.push(alarmShape(+x, padT + 5, a.priority));
  }
  const pts = ticks.map((t, i) => `${X(t).toFixed(1)},${Y(series[i]).toFixed(1)}`);
  if (area) out.push(`<polygon class="area" points="${X(t0).toFixed(1)},${Y(Math.max(lo, 0)).toFixed(1)} ${pts.join(" ")} ${X(ticks[n - 1]).toFixed(1)},${Y(Math.max(lo, 0)).toFixed(1)}"/>`);
  out.push(`<polyline class="pv" points="${pts.join(" ")}"/>`);
  const last = n - 1;
  out.push(`<circle class="dot" cx="${X(ticks[last]).toFixed(1)}" cy="${Y(series[last]).toFixed(1)}" r="4"/>`);
  out.push(`<g class="hover" visibility="hidden"><line class="xhair" y1="${padT}" y2="${padT + h}"/><circle class="dot" r="4"/></g>`);
  out.push(`<rect class="hit" x="${padL}" y="${padT}" width="${w}" height="${h}" fill="transparent"/>`);
  return { svg: `<svg width="${width}" height="${height}" role="img">${out.join("")}</svg>`, X, Y, t0, t1, padL, w };
}

function alarmShape(x, y, priority) {
  const c = { Critique: "var(--p1)", "Élevée": "var(--p2)", "Modérée": "var(--p3)" }[priority] || "var(--ink-3)";
  if (priority === "Critique") return `<rect x="${x - 5}" y="${y - 5}" width="10" height="10" style="fill:${c}"/>`;
  if (priority === "Élevée") return `<polygon points="${x},${y - 6} ${x + 6},${y + 5} ${x - 6},${y + 5}" style="fill:${c}"/>`;
  return `<polygon points="${x},${y - 6} ${x + 6},${y} ${x},${y + 6} ${x - 6},${y}" style="fill:${c}"/>`;
}

// ------------------------------------------------------------------------------------------------
// Router
// ------------------------------------------------------------------------------------------------
const ROUTES = [
  [/^#?\/?$/, () => OverviewView()],
  [/^#\/equipement\/([A-Z]-\d{3})$/, (m) => AssetView(m[1])],
  [/^#\/alarmes$/, () => AlarmsView()],
  [/^#\/diagnostics(?:\/(\d+))?$/, (m) => DiagnosticsView(m[1] ? +m[1] : null)],
  [/^#\/ordres$/, () => WorkOrdersView()],
  [/^#\/modele$/, () => ModelView()],
];

async function route() {
  const hash = location.hash || "#/";
  S.view?.destroy?.();
  const match = ROUTES.map(([re, make]) => [hash.match(re), make]).find(([m]) => m);
  S.view = match ? match[1](match[0]) : OverviewView();
  renderNav();
  try {
    await S.view.render();
  } catch (err) {
    $("#view").innerHTML = `<div class="panel empty">Impossible d'afficher cet écran : ${esc(err.message)}</div>`;
  }
  document.title = `${S.view.title} : Assistant IA industriel`;
}
window.addEventListener("hashchange", () => { route(); $("#view").focus({ preventScroll: true }); window.scrollTo(0, 0); });

// ------------------------------------------------------------------------------------------------
// View: plant overview
// ------------------------------------------------------------------------------------------------
function OverviewView() {
  let feed = { alarms: [], diagnoses: [], orders: [] };
  const plate = (id) => {
    const c = S.catalogue[id], a = S.plant.assets[id];
    const diag = feed.diagnoses.find((d) => d.asset_id === id);
    const wo = feed.orders.find((o) => o.asset_id === id && o.status !== "Clôturé");
    const top = diag && diag.causes[0];
    const recent = diag && (assetAlarms(id).length > 0 || !!wo || a.status !== "normal");
    const idx = Math.min(a.index, 200);
    return `<a class="panel plate ${a.status === "alarme" ? "alarme" : ""}" href="#/equipement/${id}" aria-label="${esc(id)} ${esc(c.name)}">
      <div class="plate-head">
        <span class="pict">${PICT[c.kind]}</span>
        <div class="ident"><div class="tag">${esc(id)}</div><div class="name">${esc(c.name)}</div><div class="area">${esc(c.area)}</div></div>
        <div>${statusBadge(id)}</div>
      </div>
      <div class="plate-figures">
        <div class="figure"><div class="label">Indice de santé</div>
          <div class="value">${nf(a.health, 0)} <small>%</small></div>
          <div class="meter ${meterClass(a.health)}"><span style="width:${Math.max(2, a.health)}%"></span></div></div>
        <div class="figure"><div class="label">${a.rul_hours != null ? "Avant le niveau critique" : "Indice d'anomalie"}</div>
          <div class="value">${a.rul_hours != null ? `≈ ${durationText(a.rul_hours)}` : `${nf(a.index, 0)} <small>/ seuil 100</small>`}</div>
          ${a.rul_hours != null ? `<div class="small muted">confiance ${esc(a.rul_confidence)}</div>`
            : `<div class="meter ${a.index > 100 ? "critical" : ""}"><span style="width:${Math.max(2, idx / 2)}%"></span></div>`}</div>
      </div>
      <div class="indicators">${c.sensors.map((s) => gauge(id, s.key, a.values[s.key], a.expected[s.key])).join("")}</div>
      <div class="plate-foot">
        <span class="diag">${top && recent ? `Diagnostic : <b>${esc(top.label)}</b> <span class="muted">(${nf(top.confidence * 100, 0)} %)</span>`
          : `<span class="muted">Aucun diagnostic en cours</span>`}</span>
        ${wo ? `<span>${esc(wo.number)} <span class="muted">${esc(wo.status.toLowerCase())}</span></span>` : ""}
      </div></a>`;
  };
  const journal = () => {
    const ev = [];
    for (const a of feed.alarms.slice(0, 40)) {
      ev.push({ at: a.raised_at, html: `${prioBadge(a.priority, !a.acked_at)} <b>${esc(a.asset_id)}</b> ${esc(a.message)}`, sub: a.cleared_at ? `Terminée à ${hhmm(a.cleared_at)}` : "En cours", done: !!a.cleared_at });
    }
    for (const d of feed.diagnoses.slice(0, 12)) {
      ev.push({ at: d.created_at, html: `<b>${esc(d.asset_id)}</b> diagnostic : ${esc(d.causes[0] ? d.causes[0].label : "cause non caractérisée")}`, sub: `${esc(d.engine)}, urgence ${esc(d.urgency.toLowerCase())}`, done: false });
    }
    for (const o of feed.orders) {
      ev.push({ at: o.created_at, html: `<b>${esc(o.asset_id)}</b> ${esc(o.number)} créé`, sub: o.closed_at ? `Clôturé à ${hhmm(o.closed_at)}` : o.status, done: !!o.closed_at });
    }
    ev.sort((a, b) => b.at.localeCompare(a.at));
    return ev.slice(0, 14).map((e) => `<div class="item${e.done ? " done" : ""}"><time>${hhmm(e.at)}</time><div class="what">${e.html}</div><div class="sub">${e.sub}</div></div>`).join("")
      || `<div class="empty">Aucun événement sur la période.</div>`;
  };
  const kpis = () => {
    const ids = ASSET_IDS();
    const inAlarm = ids.filter((id) => assetAlarms(id).length).length;
    const open = feed.orders.filter((o) => o.status !== "Clôturé").length;
    return `<div class="kpis">
      <div><div class="label">En alarme</div><div class="value">${inAlarm} <small class="muted">/ ${ids.length}</small></div></div>
      <div><div class="label">Non acquittées</div><div class="value">${S.plant.alarm_summary.unacked}</div></div>
      <div><div class="label">OT ouverts</div><div class="value">${open}</div></div>
      <div><div class="label">Santé minimale</div><div class="value">${nf(Math.min(...ids.map((id) => S.plant.assets[id].health)), 0)} <small class="muted">%</small></div></div></div>`;
  };
  async function load() {
    const [alarms, diagnoses, orders] = await Promise.all([api("/api/alarms?limit=60"), api("/api/diagnoses?limit=20"), api("/api/work-orders")]);
    feed = { alarms, diagnoses, orders };
  }
  function draw() {
    $("#plates").innerHTML = ASSET_IDS().map(plate).join("");
    $("#kpis").innerHTML = kpis();
    $("#journal").innerHTML = journal();
  }
  return {
    title: "Vue d'ensemble",
    async render() {
      $("#view").innerHTML = `
        <div class="page-head"><div><h1>Vue d'ensemble des utilités</h1>
          <p>Chaque mesure est comparée à son comportement normal prédit par le modèle (bande bleue). Un écart apparaît bien avant le seuil d'alarme classique.</p></div></div>
        <div class="overview">
          <div class="plates" id="plates"></div>
          <aside class="panel journal"><h2>Situation <span class="hint">temps réel</span></h2><div id="kpis"></div>
            <div class="panel-title">Journal de quart</div><div id="journal"></div></aside>
        </div>`;
      await load();
      draw();
    },
    onTick() { draw(); },
    async onEvent() { await load(); draw(); },
  };
}

// ------------------------------------------------------------------------------------------------
// View: equipment detail
// ------------------------------------------------------------------------------------------------
function AssetView(id) {
  let info = null, diag = null, showTable = false, hoverT = null, hoverKey = null, resizeObs = null, lastWidth = 0;
  const c = S.catalogue[id];

  async function loadHistory() {
    const h = await api(`/api/assets/${id}/history?minutes=720`);
    S.history[id] = {
      t: h.t, values: h.values, expected: h.expected, index: h.index, health: h.health, sensors: h.sensors,
      alarms: h.alarms.map((a) => ({ tick: a.raised_tick, priority: a.priority })),
    };
  }
  function windowed() {
    const h = S.history[id];
    const n = Math.min(h.t.length, Math.round((S.windowMin * 60) / S.plant.tick_seconds));
    const from = h.t.length - n;
    return { h, from };
  }
  function trends() {
    const { h, from } = windowed();
    const width = $("#trends").clientWidth - 28;
    const ticks = h.t.slice(from);
    const alarms = h.alarms;
    const blocks = [];
    h.sensors.forEach((key, k) => {
      const s = sensorMeta(id, key);
      const vals = h.values.slice(from).map((v) => v[k]);
      const exp = h.expected.slice(from).map((v) => v[k]);
      const refs = [];
      if (s.high != null) refs.push({ value: s.high, label: "Seuil haut" });
      if (s.low != null) refs.push({ value: s.low, label: "Seuil bas" });
      const chart = trendSVG({ width, height: 118, ticks, series: vals, lower: exp.map((e) => e - 3 * s.sigma), upper: exp.map((e) => e + 3 * s.sigma), refs, alarms, decimals: s.decimals });
      const now = vals[vals.length - 1];
      blocks.push({ key, html: `<div class="trend" data-key="${key}"><div class="t-head"><b>${esc(s.label)}</b><span class="t-now">${nf(now, s.decimals)} ${esc(s.unit)}, attendu ${nf(exp[exp.length - 1], s.decimals)}</span></div>${chart.svg}<div class="tooltip" hidden></div></div>`, chart, vals, exp, s });
    });
    const idx = h.index.slice(from);
    const ci = trendSVG({ width, height: 104, ticks, series: idx, refs: [{ value: 100, label: "Seuil d'alarme" }], alarms, decimals: 0, area: true, yMin: 0 });
    blocks.push({ key: "__index", html: `<div class="trend" data-key="__index"><div class="t-head"><b>Indice d'anomalie <span class="muted" style="font-family:var(--font);font-weight:400;font-size:.85rem">filtré comme la règle d'alarme (5 relevés)</span></b><span class="t-now">${nf(idx[idx.length - 1], 0)} (seuil 100)</span></div>${ci.svg}<div class="tooltip" hidden></div></div>`, chart: ci, vals: idx, s: { label: "Indice d'anomalie", unit: "", decimals: 0 } });
    const hl = h.health.slice(from);
    const ch = trendSVG({ width, height: 104, ticks, series: hl, refs: [{ value: 25, label: "Niveau critique" }], alarms, decimals: 0, yMin: 0, yMax: 100 });
    blocks.push({ key: "__health", html: `<div class="trend" data-key="__health"><div class="t-head"><b>Indice de santé</b><span class="t-now">${nf(hl[hl.length - 1], 0)} %</span></div>${ch.svg}<div class="tooltip" hidden></div></div>`, chart: ch, vals: hl, s: { label: "Indice de santé", unit: "%", decimals: 0 } });
    $("#trends").innerHTML = blocks.map((b) => b.html).join("");
    blocks.forEach((b) => wireHover($(`.trend[data-key="${b.key}"]`), b, ticks));
    if (hoverT != null) showHover(hoverT, hoverKey);
    if (showTable) $("#trend-table").innerHTML = tableView(h, from);
    trends.blocks = blocks;
    trends.ticks = ticks;
  }
  function wireHover(el, b, ticks) {
    const svg = $("svg", el);
    const hit = $(".hit", svg);
    const move = (clientX) => {
      const r = svg.getBoundingClientRect();
      const x = clientX - r.left;
      const t = b.chart.t0 + ((x - b.chart.padL) / b.chart.w) * (b.chart.t1 - b.chart.t0);
      let best = 0;
      for (let i = 0; i < ticks.length; i++) if (Math.abs(ticks[i] - t) < Math.abs(ticks[best] - t)) best = i;
      hoverT = ticks[best];
      hoverKey = b.key;
      showHover(hoverT, b.key);
    };
    hit.addEventListener("pointermove", (e) => move(e.clientX));
    hit.addEventListener("pointerleave", () => { hoverT = null; hoverKey = null; hideHover(); });
  }
  function showHover(t, activeKey) {
    const ticks = trends.ticks;
    const i = ticks.indexOf(t);
    if (i < 0) return;
    for (const b of trends.blocks) {
      const el = $(`.trend[data-key="${b.key}"]`);
      const g = $("g.hover", el);
      const x = b.chart.X(t), y = b.chart.Y(b.vals[i]);
      g.setAttribute("visibility", "visible");
      $("line", g).setAttribute("x1", x); $("line", g).setAttribute("x2", x);
      $("circle", g).setAttribute("cx", x); $("circle", g).setAttribute("cy", y);
      const tip = $(".tooltip", el);
      if (b.key === activeKey) {
        tip.replaceChildren();
        const head = document.createElement("div"); head.className = "k"; head.textContent = fmtClock(tickTime(t));
        const row = document.createElement("div"); row.className = "row";
        const v = document.createElement("span"); v.className = "v"; v.textContent = `${nf(b.vals[i], b.s.decimals)} ${b.s.unit}`;
        const k = document.createElement("span"); k.className = "k"; k.textContent = b.exp ? "mesuré" : b.s.label.toLowerCase();
        row.append(v, k); tip.append(head, row);
        if (b.exp) {
          const sigma = b.s.sigma || 1, z = (b.vals[i] - b.exp[i]) / sigma;
          const r2 = document.createElement("div"); r2.className = "row";
          const v2 = document.createElement("span"); v2.className = "v"; v2.textContent = `${nf(b.exp[i], b.s.decimals)} ${b.s.unit}`;
          const k2 = document.createElement("span"); k2.className = "k"; k2.textContent = `attendu, écart ${z >= 0 ? "+" : "−"}${nf(Math.abs(z), 1)} σ`;
          r2.append(v2, k2); tip.append(r2);
        }
        tip.hidden = false;
        const w = el.clientWidth;
        tip.style.left = `${Math.min(w - 190, x + 30)}px`;
        tip.style.top = "26px";
      } else {
        tip.hidden = true;
      }
    }
  }
  function hideHover() {
    $$(".trend g.hover").forEach((g) => g.setAttribute("visibility", "hidden"));
    $$(".trend .tooltip").forEach((t) => { t.hidden = true; });
  }
  function tableView(h, from) {
    const step = Math.round((15 * 60) / S.plant.tick_seconds);
    const rows = [];
    for (let i = h.t.length - 1; i >= from; i -= step) rows.push(i);
    const heads = h.sensors.map((k) => { const s = sensorMeta(id, k); return `<th class="num">${esc(s.label)} (${esc(s.unit)})<br><span class="muted">mesuré / attendu</span></th>`; }).join("");
    return `<table class="grid"><thead><tr><th>Heure</th>${heads}<th class="num">Indice d'anomalie</th><th class="num">Santé (%)</th></tr></thead><tbody>${
      rows.map((i) => `<tr><td class="num">${fmtClock(tickTime(h.t[i]))}</td>${h.sensors.map((k, j) => {
        const s = sensorMeta(id, k); return `<td class="num">${nf(h.values[i][j], s.decimals)} / ${nf(h.expected[i][j], s.decimals)}</td>`;
      }).join("")}<td class="num">${nf(h.index[i], 0)}</td><td class="num">${nf(h.health[i], 0)}</td></tr>`).join("")}</tbody></table>`;
  }
  function contributions(a) {
    const keys = info.channels;
    const scale = (z) => Math.sign(z) * Math.min(1, Math.log1p(Math.abs(z)) / Math.log1p(60));
    return `<div class="contrib">${keys.map((k) => {
      const z = a.z[k] ?? 0;
      const label = k.endsWith("_fluct") ? `Fluctuation, ${sensorMeta(id, k.slice(0, -6)).label.toLowerCase()}` : sensorMeta(id, k).label;
      const v = scale(z), x0 = 60, len = Math.abs(v) * 58;
      const dz = Math.log1p(1.5) / Math.log1p(60) * 58;
      return `<span class="name" title="${esc(label)}">${esc(label)}</span>
        <svg viewBox="0 0 120 14" aria-hidden="true"><rect x="${x0 - dz}" y="2" width="${dz * 2}" height="10" fill="#dcdeda"/>
          <line x1="60" x2="60" y1="0" y2="14" stroke="#9a9e9a"/>
          ${len > 0.5 ? `<rect x="${v >= 0 ? x0 : x0 - len}" y="3" width="${len}" height="8" rx="2" fill="#2370cd"/>` : ""}</svg>
        <span class="z">${z >= 0 ? "+" : "−"}${nf(Math.abs(z), 1)}</span>`;
    }).join("")}</div>
    <p class="small muted" style="margin:8px 0 0">Écart à la valeur attendue, en σ (échelle logarithmique ; zone grise : bruit normal, ±1,5 σ).</p>`;
  }
  function side() {
    const a = S.plant.assets[id];
    const wo = a.work_order;
    const sim = a.simulation;
    const top = diag && diag.causes[0];
    const resolved = diag && !assetAlarms(id).length && a.status === "normal" && !wo;
    return `
      <section class="panel"><h2>État</h2><div class="panel-body">
        <div class="health-big"><span class="value">${nf(a.health, 0)}<small> %</small></span><span class="muted">indice de santé</span></div>
        <div class="meter ${meterClass(a.health)}" style="height:8px"><span style="width:${Math.max(2, a.health)}%"></span></div>
        <dl class="kv" style="margin-top:12px">
          <dt>Avant le niveau critique</dt><dd>${a.rul_hours != null ? `≈ ${durationText(a.rul_hours)} <span class="muted">(confiance ${esc(a.rul_confidence)})</span>` : `<span class="muted">pas de dégradation en cours</span>`}</dd>
          <dt>Indice d'anomalie</dt><dd class="num">${nf(a.index, 0)} <span class="muted">/ seuil 100</span></dd>
          <dt>État</dt><dd>${statusBadge(id)}</dd>
        </dl></div></section>
      <section class="panel"><h2>Écarts au comportement normal</h2><div class="panel-body">${contributions(a)}</div></section>
      <section class="panel"><h2>Dernier diagnostic ${diag ? `<span class="hint">${hhmm(diag.created_at)}</span>` : ""}</h2><div class="panel-body">
        ${diag ? `<div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">${resolved ? `<span class="prio p0"><i aria-hidden="true"></i>Traité</span>` : urgencyBadge(diag.urgency)}<b>${esc(top ? top.label : "Cause non caractérisée")}</b>${top ? `<span class="muted">${nf(top.confidence * 100, 0)} %</span>` : ""}</div>
          <p class="small" style="margin:8px 0">${resolved ? `Urgence ${esc(diag.urgency.toLowerCase())} au moment du diagnostic ; l'équipement est revenu à la normale.` : esc(diag.window)}</p><a class="btn small" href="#/diagnostics/${diag.id}">Ouvrir le diagnostic</a>`
          : `<p class="muted" style="margin:0">Aucun diagnostic pour cet équipement.</p>`}
      </div></section>
      ${wo ? `<section class="panel"><h2>Ordre de travail</h2><div class="panel-body"><b>${esc(wo.number)}</b> ${esc(wo.title)}<div class="small muted" style="margin-top:4px">${esc(wo.status)}, échéance ${dayTime(wo.due_at)}</div><a class="btn small" style="margin-top:8px" href="#/ordres">Voir les ordres de travail</a></div></section>` : ""}
      <section class="panel sim"><h2>Banc de simulation <span class="hint">démonstration</span></h2><div class="panel-body">
        <div class="truth">${sim ? `Défaut simulé : <b>${esc(sim.label)}</b>, sévérité ${nf(sim.severity * 100, 0)} %` : "Aucun défaut simulé : l'équipement est sain."}<br><span class="small muted">Vérité terrain de la simulation, jamais transmise au modèle.</span></div>
        <form id="inject">
          <label for="fault">Défaut à simuler</label>
          <select id="fault">${info.faults.map((f) => `<option value="${f.key}">${esc(f.label)}</option>`).join("")}</select>
          <label for="ramp">Développement jusqu'à la sévérité maximale</label>
          <select id="ramp"><option value="45">45 min de temps simulé</option><option value="90" selected>1 h 30</option><option value="180">3 h</option></select>
          <div class="row"><button class="btn" type="submit">Lancer la simulation</button>${sim ? `<button class="btn" type="button" id="repair">Remettre en état</button>` : ""}</div>
        </form></div></section>`;
  }
  function measures() {
    const a = S.plant.assets[id];
    return c.sensors.map((s) => gauge(id, s.key, a.values[s.key], a.expected[s.key], true)).join("");
  }
  function head() {
    const rated = Object.entries(info.rated).map(([k, v]) => `${esc(k)} ${esc(v)}`).join(", ");
    return `<div class="left"><span class="pict">${PICT[c.kind]}</span><div>
        <h1><span class="tag">${esc(id)}</span>${esc(c.name)}</h1>
        <div class="area">${esc(c.area)}. ${rated}</div></div></div>
      <div class="actions"><span id="status">${statusBadge(id)}</span>
        <button class="btn primary" id="diagnose">Diagnostiquer maintenant</button>
        <a class="btn" href="#/diagnostics">Historique des diagnostics</a></div>`;
  }
  function drawLive() {
    $("#measures").innerHTML = measures();
    if (!$("#side").contains(document.activeElement)) $("#side").innerHTML = side();
    $("#status").innerHTML = statusBadge(id);
    trends();
  }
  async function loadDiag() {
    const list = await api(`/api/diagnoses?asset_id=${id}&limit=1`);
    diag = list[0] || null;
  }
  return {
    title: `${id} ${c.name}`,
    async render() {
      [info] = await Promise.all([api(`/api/assets/${id}`), loadHistory(), loadDiag()]);
      S.info[id] = info;
      S.plant.assets[id] = { ...S.plant.assets[id], ...info.state };
      $("#view").innerHTML = `
        <div class="asset-head">${head()}</div>
        <div class="asset-grid">
          <section class="panel"><h2>Mesures <span class="hint">valeur, attendu, écart</span></h2><div class="panel-body" id="measures"></div></section>
          <section class="panel">
            <div class="trends-bar">
              <div class="seg" role="group" aria-label="Fenêtre de temps">${[60, 240, 480].map((m) => `<button type="button" data-win="${m}" aria-pressed="${S.windowMin === m}">${m / 60} h</button>`).join("")}</div>
              <div class="legend"><span><i class="key-line"></i>Mesure</span><span><i class="key-band"></i>Comportement normal prédit (±3 σ)</span><span><i class="key-ref"></i>Seuil d'alarme classique</span><span><i class="key-alarm"></i>Alarme</span></div>
              <button class="btn small" type="button" id="table-toggle" aria-expanded="false">Voir en tableau</button>
            </div>
            <div id="trends"></div><div id="trend-table" style="overflow:auto;max-height:420px"></div>
          </section>
          <div class="side stack" id="side"></div>
        </div>`;
      $("#side").innerHTML = side();
      $("#measures").innerHTML = measures();
      trends();
      $("#view").addEventListener("click", onClick);
      $("#view").addEventListener("submit", onSubmit);
      lastWidth = $("#trends").clientWidth;
      resizeObs = new ResizeObserver(() => {
        const w = $("#trends")?.clientWidth;
        if (w && Math.abs(w - lastWidth) > 4) { lastWidth = w; trends(); }
      });
      resizeObs.observe($("#trends"));
    },
    onTick(m) {
      const a = m.assets[id];
      const h = S.history[id];
      if (!h || !a || h.t[h.t.length - 1] === m.tick) return;
      h.t.push(m.tick);
      h.values.push(h.sensors.map((k) => a.values[k]));
      h.expected.push(h.sensors.map((k) => a.expected[k]));
      h.index.push(a.index);
      h.health.push(a.health);
      if (h.t.length > 1440) for (const k of ["t", "values", "expected", "index", "health"]) h[k].shift();
      drawLive();
    },
    async onEvent(evt) {
      if (evt.type === "alarm" && evt.alarm.asset_id === id && !evt.alarm.cleared_at) {
        S.history[id].alarms.push({ tick: evt.alarm.raised_tick, priority: evt.alarm.priority });
      }
      if (evt.type === "diagnosis" && evt.diagnosis.asset_id === id) diag = evt.diagnosis;
      const st = await api(`/api/assets/${id}`);
      S.plant.assets[id] = { ...S.plant.assets[id], ...st.state };
      drawLive();
    },
    destroy() {
      resizeObs?.disconnect();
      $("#view").removeEventListener("click", onClick);
      $("#view").removeEventListener("submit", onSubmit);
    },
  };
  async function onClick(e) {
    const win = e.target.closest("[data-win]");
    if (win) {
      S.windowMin = +win.dataset.win;
      $$("[data-win]").forEach((b) => b.setAttribute("aria-pressed", b === win));
      trends();
    }
    if (e.target.closest("#table-toggle")) {
      showTable = !showTable;
      e.target.setAttribute("aria-expanded", showTable);
      e.target.textContent = showTable ? "Masquer le tableau" : "Voir en tableau";
      $("#trend-table").innerHTML = showTable ? tableView(S.history[id], windowed().from) : "";
    }
    if (e.target.closest("#diagnose")) {
      e.target.disabled = true;
      e.target.textContent = "Diagnostic en cours…";
      try {
        const d = await api(`/api/assets/${id}/diagnose`, { method: "POST" });
        location.hash = `#/diagnostics/${d.id}`;
      } catch (err) {
        toast(`Diagnostic impossible : ${esc(err.message)}`);
        e.target.disabled = false;
        e.target.textContent = "Diagnostiquer maintenant";
      }
    }
    if (e.target.closest("#repair")) {
      await api(`/api/assets/${id}/repair`, { method: "POST" });
      toast(`${esc(id)} : défaut simulé retiré. Le retour au comportement normal prend quelques minutes (inertie thermique).`);
      const st = await api(`/api/assets/${id}`);
      S.plant.assets[id] = { ...S.plant.assets[id], ...st.state };
      $("#side").innerHTML = side();
    }
  }
  async function onSubmit(e) {
    if (e.target.id !== "inject") return;
    e.preventDefault();
    const fault = $("#fault").value, ramp = +$("#ramp").value;
    const r = await api(`/api/assets/${id}/inject`, { method: "POST", body: { fault, ramp_minutes: ramp } });
    toast(`Simulation lancée sur ${esc(id)} : ${esc(r.label.toLowerCase())}. Le modèle n'en est pas informé ; observez quand il le détecte.`);
    const st = await api(`/api/assets/${id}`);
    S.plant.assets[id] = { ...S.plant.assets[id], ...st.state };
    document.activeElement.blur();
    $("#side").innerHTML = side();
  }
}

// ------------------------------------------------------------------------------------------------
// View: alarms (ISA-18.2 states: active unacknowledged, active acknowledged, cleared unacknowledged)
// ------------------------------------------------------------------------------------------------
function AlarmsView() {
  let mode = "active";
  const state = (a) => (!a.cleared_at ? (a.acked_at ? "Active, acquittée" : "Active, non acquittée") : (a.acked_at ? "Terminée" : "Terminée, non acquittée"));
  async function draw() {
    const rows = await api(mode === "active" ? "/api/alarms?active=true" : "/api/alarms?limit=300");
    $("#alarm-table").innerHTML = rows.length ? `<table class="grid"><thead><tr>
        <th>Priorité</th><th>Début</th><th>Équipement</th><th>Origine</th><th>Message</th><th>État</th><th>Fin</th><th></th></tr></thead><tbody>
      ${rows.map((a) => `<tr><td>${prioBadge(a.priority, !a.acked_at)}</td><td class="num">${dayTime(a.raised_at)}</td>
        <td><a href="#/equipement/${esc(a.asset_id)}"><b>${esc(a.asset_id)}</b></a></td>
        <td>${a.kind === "ai" ? "Modèle de comportement" : "Seuil fixe"}</td><td>${esc(a.message)}</td>
        <td>${state(a)}</td><td class="num">${a.cleared_at ? hhmm(a.cleared_at) : ""}</td>
        <td>${!a.acked_at ? `<button class="btn small" data-ack="${a.id}">Acquitter</button>` : ""}</td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">${mode === "active" ? "Aucune alarme active ni en attente d'acquittement." : "Le journal est vide."}</div>`;
  }
  async function onClick(e) {
    const m = e.target.closest("[data-mode]");
    if (m) { mode = m.dataset.mode; $$("[data-mode]").forEach((b) => b.setAttribute("aria-pressed", b === m)); draw(); }
    if (e.target.closest("#ack-all")) { await api("/api/alarms/ack-all", { method: "POST" }); await refreshAlarms(); draw(); }
  }
  return {
    title: "Alarmes",
    async render() {
      $("#view").innerHTML = `<div class="page-head"><div><h1>Alarmes</h1>
          <p>Deux origines : le modèle de comportement normal (détection précoce) et les seuils fixes des capteurs. Une alarme reste listée tant qu'elle n'est ni terminée ni acquittée.</p></div>
          <div style="display:flex;gap:10px"><div class="seg" role="group" aria-label="Filtre"><button type="button" data-mode="active" aria-pressed="true">À traiter</button><button type="button" data-mode="all" aria-pressed="false">Journal complet</button></div>
          <button class="btn" id="ack-all">Tout acquitter</button></div></div>
        <section class="panel" id="alarm-table"></section>`;
      $("#view").addEventListener("click", onClick);
      await draw();
    },
    onEvent() { draw(); },
    destroy() { $("#view").removeEventListener("click", onClick); },
  };
}

// ------------------------------------------------------------------------------------------------
// View: diagnostics
// ------------------------------------------------------------------------------------------------
function DiagnosticsView(selected) {
  let list = [];
  function detail(d) {
    if (!d) return `<div class="empty">Aucun diagnostic. Ils sont produits automatiquement à chaque alarme du modèle, ou à la demande depuis la page d'un équipement.</div>`;
    const c = S.catalogue[d.asset_id];
    return `<div class="diag-detail">
      <h2>${esc(d.state)}</h2>
      <div class="meta">${urgencyBadge(d.urgency)}<span><b>${esc(d.window)}</b></span></div>
      <div class="meta" style="margin-top:6px"><span>${esc(c.name)}, ${esc(c.area.charAt(0).toLowerCase() + c.area.slice(1))}</span>
        <span>${dayTime(d.created_at)}, ${d.trigger === "alarme" ? "déclenché par une alarme" : d.trigger === "suivi" ? "mise à jour 10 min après l'alarme" : "à la demande"}</span><span>${esc(d.engine)}</span></div>
      ${d.fallback ? `<div class="callout">${esc(d.fallback)}</div>` : ""}
      <p class="summary">${esc(d.summary)}</p>
      <div class="diag-cols"><div>
        <h3>Causes probables</h3>
        ${d.causes.length ? d.causes.map((x) => `<div class="cause"><span class="name">${esc(x.label)}</span><span class="pct">${nf(x.confidence * 100, 0)} %</span>
          <span class="bar"><span style="width:${Math.max(1, x.confidence * 100)}%"></span></span>${x.description ? `<span class="desc">${esc(x.description)}</span>` : ""}</div>`).join("")
          : `<p class="muted">L'écart ne correspond à aucune signature connue de cet équipement.</p>`}
        <h3>Indices relevés</h3><ul class="plain">${d.evidence.map((e) => `<li>${esc(e)}</li>`).join("")}</ul>
      </div><div>
        <h3>Actions recommandées</h3><ol class="actions">${d.actions.map((a) => `<li>${esc(a)}</li>`).join("")}</ol>
        <h3>Préparation de l'intervention</h3>
        <dl class="kv"><dt>Pièces</dt><dd>${d.parts.length ? d.parts.map(esc).join(", ") : "aucune identifiée"}</dd>
          <dt>Durée estimée</dt><dd>${nf(d.duration_h, 1)} h</dd><dt>Intervenants</dt><dd>${esc(d.skill)}</dd>
          <dt>Indice de santé</dt><dd>${nf(d.health, 0)} %</dd></dl>
        <div style="margin-top:16px;display:flex;gap:8px;flex-wrap:wrap"><button class="btn primary" data-wo="${d.id}">Créer l'ordre de travail</button>
          <a class="btn" href="#/equipement/${esc(d.asset_id)}">Voir ${esc(d.asset_id)}</a></div>
      </div></div></div>`;
  }
  async function draw() {
    list = await api("/api/diagnoses?limit=60");
    const cur = list.find((d) => d.id === selected) || list[0];
    $("#diag-list").innerHTML = list.map((d) => `<a href="#/diagnostics/${d.id}"${cur && d.id === cur.id ? ' aria-current="true"' : ""}>
      <div class="l1"><span class="num">${dayTime(d.created_at)}</span>${urgencyBadge(d.urgency)}</div>
      <div class="l2"><b>${esc(d.asset_id)}</b> ${esc(d.causes[0] ? d.causes[0].label : "Cause non caractérisée")}</div></a>`).join("") || `<div class="empty">Aucun diagnostic.</div>`;
    $("#diag-detail").innerHTML = detail(cur);
  }
  async function onClick(e) {
    const b = e.target.closest("[data-wo]");
    if (!b) return;
    b.disabled = true;
    const wo = await api("/api/work-orders", { method: "POST", body: { diagnosis_id: +b.dataset.wo } });
    toast(`Ordre de travail <b>${esc(wo.number)}</b> ${wo.diagnosis_id === +b.dataset.wo ? "créé" : "déjà ouvert pour cet équipement"}. <a href="#/ordres">Voir les ordres de travail</a>`);
  }
  return {
    title: "Diagnostics",
    async render() {
      $("#view").innerHTML = `<div class="page-head"><div><h1>Diagnostics</h1>
          <p>Le moteur expert compare le motif des écarts aux signatures de défaillance de chaque équipement. Avec une clé Groq, un agent LLM rédige le diagnostic à partir du même contexte.</p></div></div>
        <div class="diag-layout"><nav class="panel diag-list" id="diag-list" aria-label="Diagnostics"></nav><section class="panel" id="diag-detail"></section></div>`;
      $("#view").addEventListener("click", onClick);
      await draw();
    },
    async onEvent(evt) { if (evt.type === "diagnosis") await draw(); },
    destroy() { $("#view").removeEventListener("click", onClick); },
  };
}

// ------------------------------------------------------------------------------------------------
// View: work orders
// ------------------------------------------------------------------------------------------------
function WorkOrdersView() {
  const COLS = ["À planifier", "Planifié", "En cours", "Clôturé"];
  const NEXT = { "À planifier": ["Planifié", "Planifier"], "Planifié": ["En cours", "Démarrer l'intervention"], "En cours": ["Clôturé", "Clôturer l'intervention"] };
  async function draw() {
    const orders = await api("/api/work-orders");
    $("#board").innerHTML = COLS.map((col) => {
      const items = orders.filter((o) => o.status === col);
      return `<section class="panel"><div class="col-head"><span>${col}</span><span class="muted">${items.length}</span></div><div class="cards">${
        items.map((o) => `<article class="wo">
          <div class="l1"><span>${esc(o.number)}</span>${urgencyBadge(o.priority)}</div>
          <div class="title">${esc(o.title)}</div>
          <div class="facts">${col === "Clôturé" ? `Clôturé le ${dayTime(o.closed_at)}` : `Échéance ${dayTime(o.due_at)}`}<br>${nf(o.duration_h, 1)} h, ${esc(o.skill)}</div>
          <details><summary>Actions et pièces</summary><ol class="actions">${o.actions.map((a) => `<li>${esc(a)}</li>`).join("")}</ol>
            ${o.parts.length ? `<p class="small muted">Pièces : ${o.parts.map(esc).join(", ")}</p>` : ""}</details>
          ${NEXT[col] ? `<div class="row"><button class="btn small${col === "En cours" ? " primary" : ""}" data-status="${NEXT[col][0]}" data-id="${o.id}">${NEXT[col][1]}</button></div>` : ""}
        </article>`).join("") || `<div class="empty small">Aucun ordre.</div>`}</div></section>`;
    }).join("");
  }
  async function onClick(e) {
    const b = e.target.closest("[data-status]");
    if (!b) return;
    b.disabled = true;
    const wo = await api(`/api/work-orders/${b.dataset.id}`, { method: "PATCH", body: { status: b.dataset.status } });
    if (wo.status === "Clôturé") toast(`${esc(wo.number)} clôturé : ${esc(wo.asset_id)} est remis en service, ses alarmes sont inhibées 45 min le temps qu'il se stabilise.`);
    await refreshAlarms();
    draw();
  }
  return {
    title: "Ordres de travail",
    async render() {
      $("#view").innerHTML = `<div class="page-head"><div><h1>Ordres de travail</h1>
          <p>Créés depuis un diagnostic : actions, pièces, durée et intervenants sont repris automatiquement. Clôturer l'intervention répare l'équipement simulé.</p></div></div>
        <div class="board" id="board"></div>`;
      $("#view").addEventListener("click", onClick);
      await draw();
    },
    onEvent() { draw(); },
    destroy() { $("#view").removeEventListener("click", onClick); },
  };
}

// ------------------------------------------------------------------------------------------------
// View: model & benchmark
// ------------------------------------------------------------------------------------------------
function ModelView() {
  let data = null, settings = null;
  const pct = (v) => `${nf(v * 100, 1)} %`;
  function bench() {
    const b = data.benchmark;
    if (!b) return `<div class="panel empty">Aucun rapport de banc d'essai. Lancez <code>python scripts/benchmark.py</code>.</div>`;
    const o = b.overall;
    const days = Math.round(1 / Math.max(o.false_alarms_per_machine_day, 1e-9));
    const rows = Object.entries(b.machines).flatMap(([id, m]) => m.faults.map((f, i) => `<tr>
      ${i === 0 ? `<td rowspan="${m.faults.length}"><b>${esc(id)}</b><br><span class="muted small">${esc(m.name)}</span></td>` : ""}
      <td>${esc(f.label)}</td><td class="num">${f.detected}/${f.scenarios}</td><td class="num">${nf(f.median_delay_min, 0)} min</td>
      <td class="num">${nf(f.median_severity * 100, 0)} %</td><td class="num">${f.median_lead_min != null ? `${nf(f.median_lead_min, 0)} min` : "–"}</td>
      <td class="num">${pct(f.diagnosis_at_alarm)}</td><td class="num">${pct(f.diagnosis_10min_later)}</td></tr>`)).join("");
    return `<div class="tiles">
        <div class="panel tile"><div class="label">Défauts détectés</div><div class="value">${nf(o.detection_rate * 100, 1)} %</div><div class="note">${o.scenarios} scénarios simulés</div></div>
        <div class="panel tile"><div class="label">Avance sur l'alarme de seuil</div><div class="value">${nf(o.median_lead_min, 0)} min</div><div class="note">médiane, temps simulé</div></div>
        <div class="panel tile"><div class="label">Diagnostic correct</div><div class="value">${nf(o.diagnosis_at_alarm * 100, 0)} %</div><div class="note">dès l'alarme, ${nf(o.diagnosis_10min_later * 100, 0)} % dix minutes après</div></div>
        <div class="panel tile"><div class="label">Fausses alarmes</div><div class="value">1 / ${days} j</div><div class="note">par équipement, en marche normale</div></div>
      </div>
      <section class="panel" style="margin-top:14px"><h2>Détail par équipement et par défaut <span class="hint">${b.protocol.scenarios_per_fault} scénarios par défaut, graines non utilisées pour le réglage</span></h2>
        <div style="overflow:auto"><table class="grid"><thead><tr><th>Équipement</th><th>Défaut</th><th class="num">Détectés</th><th class="num">Délai médian</th>
          <th class="num">Sévérité à la détection</th><th class="num">Avance sur le seuil</th><th class="num">Diagnostic à l'alarme</th><th class="num">Diagnostic à +10 min</th></tr></thead>
          <tbody>${rows}</tbody></table></div></section>`;
  }
  function models() {
    return Object.entries(data.machines).map(([id, m]) => `<section class="panel"><h2>${esc(id)} <span class="hint">${esc(m.name)}</span></h2><div class="panel-body">
      <dl class="kv"><dt>Apprentissage</dt><dd>${m.training.ticks.toLocaleString("fr-FR")} relevés sains (${nf((m.training.ticks * 30) / 3600, 0)} h)</dd>
      <dt>Variables du modèle</dt><dd>${m.training.features} (écarts instantanés et lissés, fluctuations)</dd>
      <dt>Seuil d'alarme</dt><dd>calé pour ${nf(m.training.far_target * 100, 1)} % de relevés sains au-dessus</dd></dl>
      <table class="grid" style="margin-top:10px"><thead><tr><th>Valeur attendue de</th><th class="num">R² sur données saines</th></tr></thead><tbody>
      ${Object.entries(m.training.r2).map(([k, v], i) => `<tr><td>${esc(m.sensors[i])}</td><td class="num">${nf(v, 3)}</td></tr>`).join("")}</tbody></table>
      <p class="small muted" style="margin:8px 0 0">Un R² proche de 0 signifie une grandeur indépendante de la charge (consigne fixe, vibration) : l'attendu est alors sa moyenne.</p></div></section>`).join("");
  }
  function settingsForm() {
    return `<form class="settings-form" id="settings">
      <label for="auto">Défauts aléatoires</label><label class="switch"><input type="checkbox" id="auto" ${settings.auto_faults ? "checked" : ""}> Injecter de temps en temps un défaut sur un équipement sain</label>
      <label for="tps">Vitesse de simulation</label><select id="tps">${[0.5, 1, 2, 4].map((v) => `<option value="${v}" ${settings.ticks_per_second === v ? "selected" : ""}>×${v * 30} (${v} relevé${v > 1 ? "s" : ""} par seconde)</option>`).join("")}</select>
      <span>Agent LLM</span><span>${settings.llm_available ? `Clé Groq détectée : diagnostics à la demande par ${esc(settings.llm_model)}` : "Pas de clé GROQ_API_KEY : le moteur expert hors ligne produit tous les diagnostics."}</span>
      <span>Démarrage</span><span>${nf(settings.training_seconds, 1)} s pour entraîner ou recharger les quatre modèles</span></form>`;
  }
  async function onChange(e) {
    if (!e.target.closest("#settings")) return;
    settings = await api("/api/settings", { method: "PUT", body: { auto_faults: $("#auto").checked, ticks_per_second: +$("#tps").value } });
    toast("Réglages appliqués.");
  }
  return {
    title: "Modèle et performances",
    async render() {
      [data, settings] = await Promise.all([api("/api/model"), api("/api/settings")]);
      $("#view").innerHTML = `<div class="page-head"><div><h1>Modèle et performances</h1>
          <p>Comment l'assistant décide, et ce qu'il vaut, mesuré sur des pannes simulées qu'il n'a jamais vues.</p></div></div>
        <div class="steps">
          <section class="panel step panel-body"><h3>1. Prédire le normal</h3><p>Pour chaque capteur, une régression apprise sur la marche saine donne la valeur attendue au point de fonctionnement (charge et inertie thermique). L'écart est exprimé en σ.</p></section>
          <section class="panel step panel-body"><h3>2. Détecter l'anomalie</h3><p>Une Isolation Forest note le motif des écarts et des fluctuations. L'alarme exige 5 relevés consécutifs au-dessus du seuil, puis une hystérésis pour la retomber (ISA-18.2).</p></section>
          <section class="panel step panel-body"><h3>3. Diagnostiquer et agir</h3><p>Le motif est comparé aux signatures de défaillance (type AMDEC) : causes classées, indices, actions, pièces et durée, repris dans l'ordre de travail.</p></section>
        </div>
        <h2 style="font-family:var(--cond);font-weight:600;font-size:1.35rem;margin:26px 0 10px">Banc d'essai</h2>${bench()}
        <h2 style="font-family:var(--cond);font-weight:600;font-size:1.35rem;margin:26px 0 10px">Modèles par équipement</h2>
        <div class="plates">${models()}</div>
        <h2 style="font-family:var(--cond);font-weight:600;font-size:1.35rem;margin:26px 0 10px">Réglages de la démonstration</h2>
        <section class="panel panel-body">${settingsForm()}</section>`;
      $("#view").addEventListener("change", onChange);
    },
    destroy() { $("#view").removeEventListener("change", onChange); },
  };
}

// ------------------------------------------------------------------------------------------------
// Live stream
// ------------------------------------------------------------------------------------------------
function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { S.connected = true; $("#link").classList.remove("off"); $("#link").title = "Flux temps réel connecté"; };
  ws.onclose = () => {
    S.connected = false;
    $("#link").classList.add("off");
    $("#link").title = "Flux temps réel interrompu, reconnexion…";
    setTimeout(connect, 2000);
  };
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.type === "tick") {
      for (const [id, a] of Object.entries(m.assets)) S.plant.assets[id] = { ...S.plant.assets[id], ...a };
      Object.assign(S.plant, { tick: m.tick, time: m.time, speed: m.speed, tick_seconds: m.tick_seconds, alarm_summary: m.alarm_summary });
      renderClock();
      S.view?.onTick?.(m);
    } else {
      refreshAlarms();
      S.view?.onEvent?.(m);
    }
  };
}

async function boot() {
  const plant = await api("/api/plant");
  S.plant = plant;
  for (const c of plant.catalogue) S.catalogue[c.id] = c;
  const infos = await Promise.all(plant.catalogue.map((c) => api(`/api/assets/${c.id}`)));
  for (const i of infos) S.info[i.id] = i;
  renderClock();
  await refreshAlarms();
  await route();
  connect();
}
boot().catch((err) => {
  $("#view").innerHTML = `<div class="panel empty">Le serveur ne répond pas (${esc(err.message)}). Vérifiez que l'application est lancée.</div>`;
});
