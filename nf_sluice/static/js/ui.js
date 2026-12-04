// Shared helpers: safe HTML templating, API calls, formatting, and small UI primitives
// (toasts, dialogs, drawers, menus, status glyphs).
import { icon } from "./icons.js";
export { icon };

const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
export const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ESC[c]);

class Raw { constructor(s) { this.s = s; } toString() { return this.s; } }
export const raw = (s) => new Raw(String(s));
export const ic = (name, opts) => raw(icon(name, opts));

export function html(strings, ...values) {
  let out = "";
  strings.forEach((s, i) => {
    out += s;
    if (i < values.length) out += flatten(values[i]);
  });
  return new Raw(out);
}
function flatten(v) {
  if (v instanceof Raw) return v.s;
  if (Array.isArray(v)) return v.map(flatten).join("");
  if (v === false || v === null || v === undefined) return "";
  return esc(v);
}

export async function api(path, { method = "GET", body } = {}) {
  const res = await fetch(path, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { message: text }; }
  if (res.status === 401 && data && data.message === "Please sign in") {
    // OpenID Connect session missing or expired: sign in again, then come back here
    location.href = `/auth/login?next=${encodeURIComponent("/" + location.hash)}`;
    return new Promise(() => {});
  }
  if (!res.ok) {
    const err = new Error((data && data.message) || `${res.status} ${res.statusText}`);
    err.errors = data && data.errors;
    err.report = data && data.report;
    err.status = res.status;
    throw err;
  }
  return data;
}

// ---- formatting ------------------------------------------------------------
export function duration(ms) {
  if (ms == null || isNaN(ms)) return "—";
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${String(s % 60).padStart(2, "0")}s`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h}h ${String(m % 60).padStart(2, "0")}m`;
  return `${Math.floor(h / 24)}d ${h % 24}h`;
}
export function ago(ts) {
  if (!ts) return "—";
  const d = Date.now() / 1000 - ts;
  if (d < 45) return "just now";
  if (d < 3600) return `${Math.round(d / 60)} min ago`;
  if (d < 86400) return `${Math.round(d / 3600)} h ago`;
  if (d < 86400 * 7) return `${Math.round(d / 86400)} d ago`;
  return new Date(ts * 1000).toLocaleDateString();
}
export function clock(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000), now = new Date();
  if (d.toDateString() === now.toDateString()) return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (now - d < 6 * 864e5) return d.toLocaleDateString([], { weekday: "short" }) + " " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return d.toLocaleDateString([], { day: "numeric", month: "short" });
}
export function until(ts) {
  if (!ts) return "—";
  const d = ts - Date.now() / 1000;
  if (d <= 0) return "due now";
  return "in " + duration(d * 1000).replace(/ \d+s$/, "");
}
export const when = (ts) => (ts ? new Date(ts * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "—");
export function bytes(n) {
  if (n == null) return "—";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(n >= 10 || i === 0 ? 0 : 1)} ${u[i]}`;
}
// Set at start-up from /api/me: whether dollar estimates are shown (off on HPC by default)
export const features = { costs: true };
export const money = (v) => (v == null ? "—" : v > 0 && v < 0.01 ? "< $0.01" : `$${v.toFixed(2)}`);
export function runDuration(run) {
  const start = run.started_at || run.submitted_at;
  if (!start) return null;
  return ((run.completed_at || Date.now() / 1000) - start) * 1000;
}
export const shortProcess = (p) => (p || "").split(":").pop();
export const initials = (email) => (email || "?").split("@")[0].split(/[._-]/).map((p) => p[0]).join("").slice(0, 2).toUpperCase();
export const plural = (n, one, many) => `${n} ${n === 1 ? one : many || one + "s"}`;

export const STATUS_LABEL = { queued: "Queued", starting: "Starting", running: "Running", succeeded: "Succeeded", failed: "Failed", cancelled: "Cancelled" };
export const TASK_CLASS = { SUBMITTED: "t-queued", RUNNING: "t-running", COMPLETED: "t-done", CACHED: "t-cached", FAILED: "t-failed", ABORTED: "t-aborted" };

// Round status glyph used everywhere a run appears.
export function glyph(status, { size = 18 } = {}) {
  const r = size / 2 - 1.5, c = size / 2;
  const svg = (inner) => raw(`<svg class="glyph g-${status}" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" aria-label="${STATUS_LABEL[status] || status}" role="img">${inner}</svg>`);
  const k = size / 18;
  if (status === "running" || status === "starting")
    return svg(`<circle cx="${c}" cy="${c}" r="${r}" fill="none" stroke="currentColor" stroke-opacity=".22" stroke-width="2"/><path class="spin" d="M${c} ${c - r} A${r} ${r} 0 0 1 ${c + r} ${c}" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>`);
  if (status === "succeeded")
    return svg(`<circle cx="${c}" cy="${c}" r="${r + 1}" fill="currentColor"/><path d="M${5.2 * k} ${9.3 * k}l${2.4 * k} ${2.4 * k} ${5 * k}-${5.2 * k}" fill="none" stroke="#fff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>`);
  if (status === "failed")
    return svg(`<circle cx="${c}" cy="${c}" r="${r + 1}" fill="currentColor"/><path d="M${6.3 * k} ${6.3 * k}l${5.4 * k} ${5.4 * k}M${11.7 * k} ${6.3 * k}l-${5.4 * k} ${5.4 * k}" stroke="#fff" stroke-width="1.8" stroke-linecap="round"/>`);
  if (status === "cancelled")
    return svg(`<circle cx="${c}" cy="${c}" r="${r}" fill="none" stroke="currentColor" stroke-width="2"/><path d="M${6 * k} ${c}h${6 * k}" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>`);
  return svg(`<circle cx="${c}" cy="${c}" r="${r}" fill="none" stroke="currentColor" stroke-width="2" stroke-dasharray="2.6 2.6"/>`);
}
export const statusText = (s) => html`<span class="status-text s-${s}">${STATUS_LABEL[s] || s}</span>`;

// "Gel lane" progress: each task a band coloured by status.
export function lane(counts, { big = false } = {}) {
  const order = ["COMPLETED", "CACHED", "RUNNING", "SUBMITTED", "FAILED", "ABORTED"];
  const present = order.filter((k) => counts?.[k]);
  if (!present.length) return html`<div class="lane ${big ? "big" : ""} empty"></div>`;
  return html`<div class="lane ${big ? "big" : ""}" role="img" aria-label="${present.map((k) => `${counts[k]} ${k.toLowerCase()}`).join(", ")}">${present.map((k) =>
    html`<span class="${TASK_CLASS[k]}" style="flex-grow:${counts[k]}"></span>`)}</div>`;
}

export function originLabel(origin) {
  if (!origin || origin === "manual") return "Launched by hand";
  if (origin === "resume") return "Resumed";
  if (origin === "relaunch") return "Run again";
  if (origin === "cli") return "Command line";
  if (origin === "spot-fallback") return "Retried on standard VMs";
  const [kind, ...rest] = origin.split(":");
  if (kind === "schedule") return `Schedule: ${rest.join(":")}`;
  if (kind === "trigger") return `New data: ${rest.join(":")}`;
  return origin;
}

const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
export function humanCron(expr) {
  const f = (expr || "").trim().split(/\s+/);
  if (f.length !== 5) return expr;
  const [mi, h, dom, mon, dow] = f;
  const t = /^\d+$/.test(mi) && /^\d+$/.test(h) ? `${h.padStart(2, "0")}:${mi.padStart(2, "0")}` : null;
  if (t && dom === "*" && mon === "*") {
    if (dow === "*") return `Every day at ${t}`;
    if (dow === "1-5") return `Weekdays at ${t}`;
    if (/^\d$/.test(dow)) return `Every ${DAYS[+dow % 7]} at ${t}`;
  }
  if (mi === "0" && /^\*\/\d+$/.test(h) && dom === "*" && dow === "*") return `Every ${h.slice(2)} hours`;
  if (/^\*\/\d+$/.test(mi) && h === "*") return `Every ${mi.slice(2)} minutes`;
  if (t && /^\d+$/.test(dom) && mon === "*" && dow === "*") return `Monthly on day ${dom} at ${t}`;
  return expr;
}

// ---- DOM helpers & primitives -------------------------------------------------
export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

export function toast(message, kind = "info", action) {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.innerHTML = `<span>${esc(message)}</span>`;
  if (action) {
    const b = document.createElement("button");
    b.textContent = action.label;
    b.onclick = () => { action.run(); el.remove(); };
    el.append(b);
  }
  document.getElementById("toasts").append(el);
  setTimeout(() => el.classList.add("out"), action ? 6000 : 3600);
  setTimeout(() => el.remove(), action ? 6500 : 4100);
}

export function copy(text, what = "Copied") {
  navigator.clipboard?.writeText(text).then(() => toast(what));
}

let layer = 0;
function overlay(cls, content, { onClose, label } = {}) {
  const wrap = document.createElement("div");
  wrap.className = `overlay ${cls.split(" ")[0]}-overlay`;
  wrap.style.zIndex = 40 + ++layer;
  wrap.innerHTML = `<div class="${cls}" role="dialog" aria-modal="true" ${label ? `aria-label="${esc(label)}"` : ""}></div>`;
  const box = wrap.firstElementChild;
  box.innerHTML = String(content);
  const prev = document.activeElement;
  const close = () => {
    if (!wrap.isConnected) return;
    wrap.classList.add("closing");
    setTimeout(() => wrap.remove(), 160);
    layer--;
    document.removeEventListener("keydown", onKey, true);
    prev && prev.focus && prev.focus();
    onClose && onClose();
  };
  const onKey = (e) => {
    if (e.key === "Escape" && Number(wrap.style.zIndex) === 40 + layer) { e.stopPropagation(); close(); }
  };
  wrap.addEventListener("mousedown", (e) => { if (e.target === wrap) close(); });
  document.addEventListener("keydown", onKey, true);
  box.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", close));
  document.body.append(wrap);
  requestAnimationFrame(() => {
    const first = box.querySelector("[autofocus], input:not([type=checkbox]), select, textarea") || box.querySelector("button");
    first && first.focus();
  });
  return { box, close };
}
export const modal = (content, opts = {}) => overlay(opts.wide ? "dialog wide" : "dialog", content, opts);
export const drawer = (content, opts = {}) => overlay("drawer", content, opts);

// Pop-up menu anchored to a button. items: [{label, icon, run, danger, hidden, divider}]
export function menu(anchor, items) {
  document.querySelectorAll(".menu").forEach((m) => m.remove());
  const m = document.createElement("div");
  m.className = "menu";
  m.setAttribute("role", "menu");
  items.filter((i) => !i.hidden).forEach((it) => {
    if (it.divider) { m.insertAdjacentHTML("beforeend", `<hr>`); return; }
    const b = document.createElement("button");
    b.setAttribute("role", "menuitem");
    b.className = it.danger ? "danger" : "";
    b.innerHTML = `${it.icon ? icon(it.icon, { size: 16 }) : ""}<span>${esc(it.label)}</span>${it.hint ? `<kbd>${esc(it.hint)}</kbd>` : ""}`;
    b.onclick = () => { m.remove(); it.run(); };
    m.append(b);
  });
  document.body.append(m);
  const r = anchor.getBoundingClientRect();
  const w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = Math.max(8, Math.min(r.right - w, window.innerWidth - w - 8)) + "px";
  m.style.top = (r.bottom + h + 8 > window.innerHeight ? r.top - h - 6 : r.bottom + 6) + "px";
  m.querySelector("button")?.focus();
  const close = (e) => { if (!m.contains(e.target) && e.target !== anchor) { m.remove(); off(); } };
  const key = (e) => {
    const btns = [...m.querySelectorAll("button")];
    const i = btns.indexOf(document.activeElement);
    if (e.key === "Escape") { m.remove(); off(); anchor.focus(); }
    if (e.key === "ArrowDown") { e.preventDefault(); btns[(i + 1) % btns.length].focus(); }
    if (e.key === "ArrowUp") { e.preventDefault(); btns[(i - 1 + btns.length) % btns.length].focus(); }
  };
  const off = () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", key); };
  setTimeout(() => { document.addEventListener("mousedown", close); document.addEventListener("keydown", key); });
}

export function confirmDialog({ title, body, confirm = "Confirm", danger = false }) {
  return new Promise((resolve) => {
    let ok = false;
    const m = modal(html`<h2>${title}</h2><p class="muted">${body}</p>
      <div class="dialog-foot"><button data-close>Cancel</button><button class="${danger ? "btn-danger" : "primary"}" id="cf-ok">${confirm}</button></div>`,
    { onClose: () => resolve(ok) });
    m.box.querySelector("#cf-ok").onclick = () => { ok = true; m.close(); };
  });
}

export function promptDialog({ title, label, value = "", confirm = "Save", hint = "" }) {
  return new Promise((resolve) => {
    let out = null;
    const m = modal(html`<h2>${title}</h2><form id="pd"><div class="field"><label for="pd-v">${label}</label><input id="pd-v" value="${value}" autofocus>${hint ? html`<span class="hint">${hint}</span>` : ""}</div>
      <div class="dialog-foot"><button type="button" data-close>Cancel</button><button class="primary">${confirm}</button></div></form>`, { onClose: () => resolve(out) });
    m.box.querySelector("#pd").onsubmit = (e) => { e.preventDefault(); out = m.box.querySelector("#pd-v").value.trim(); m.close(); };
  });
}

// Small segmented "tabs" helper: buttons[data-tab] inside root.
export function tabs(root, current, onChange) {
  $$("[data-tab]", root).forEach((b) => {
    b.setAttribute("aria-selected", b.dataset.tab === current);
    b.onclick = () => { $$("[data-tab]", root).forEach((x) => x.setAttribute("aria-selected", x === b)); onChange(b.dataset.tab); };
  });
}
