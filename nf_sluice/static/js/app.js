// App shell: navigation, routing, command palette and keyboard shortcuts.
import { api, esc, $, $$, icon, initials, menu, toast, features } from "./ui.js";
import { openPalette } from "./palette.js";
import * as runs from "./views/runs.js";
import * as composer from "./views/composer.js";
import * as pipelines from "./views/pipelines.js";
import * as automations from "./views/automations.js";
import * as settings from "./views/settings.js";
import * as compare from "./views/compare.js";

export const session = { me: null, pipelines: [] };

const routes = [
  [/^\/?$/, null, "runs", () => "/runs"],
  [/^\/runs(?:\/([\w-]+))?$/, runs, "runs"],
  [/^\/new(?:\/([\w-]+))?$/, composer, "new"],
  [/^\/launch\/([\w-]+)$/, null, "new", (m, q) => `/new/${m[1]}${q ? "?" + q : ""}`],
  [/^\/pipelines(?:\/([\w-]+))?(?:\/(\w+))?$/, pipelines, "pipelines"],
  [/^\/automations\/?$/, automations, "automations"],
  [/^\/settings(?:\/(\w+))?$/, settings, "settings"],
  [/^\/compare\/([\w-]+)\/([\w-]+)$/, compare, "runs"],
];

let current = null, currentView = null;

async function route() {
  const hash = location.hash.slice(1) || "/";
  const [path, query] = hash.split("?");
  const params = Object.fromEntries(new URLSearchParams(query || ""));
  const main = $("#main");
  // leaving a page closes its dialogs, drawers and menus
  $$(".overlay").forEach((o) => o.dispatchEvent(new MouseEvent("mousedown", { bubbles: true })));
  $$(".menu, .tip").forEach((m) => (m.hidden = true));
  for (const [re, view, nav, redirect] of routes) {
    const m = path.match(re);
    if (!m) continue;
    if (redirect) { location.replace("#" + redirect(m, query)); return; }
    $$("[data-nav]").forEach((a) => a.toggleAttribute("aria-current", a.dataset.nav === nav));
    // views can update in place when only the argument changes (e.g. selecting another run)
    if (current && currentView === view && current.update) {
      const handled = await current.update({ args: m.slice(1), params });
      if (handled !== false) return;
    }
    if (current && current.unmount) current.unmount();
    current = null;
    currentView = view;
    main.innerHTML = `<div class="loading"><span class="dots"><i></i><i></i><i></i></span></div>`;
    try {
      current = (await view.mount(main, { args: m.slice(1), params })) || null;
    } catch (err) {
      console.error(err);
      main.innerHTML = `<div class="page"><div class="notice error">${icon("alert")}<div><b>This page couldn't load.</b><p>${esc(err.message)}</p></div></div></div>`;
    }
    return;
  }
  main.innerHTML = `<div class="page empty-page"><h1>Nothing here</h1><p class="muted">There's no page at <code>${esc(path)}</code>.</p><a class="btn" href="#/runs">Go to runs</a></div>`;
}

export async function refreshPipelines() {
  session.pipelines = await api("/api/pipelines");
  const recent = [...session.pipelines].sort((a, b) => (b.last_run?.created_at || 0) - (a.last_run?.created_at || 0)).slice(0, 5);
  $("#side-pipelines").innerHTML = recent.length ? `<h3>Quick launch</h3>` + recent.map((p) =>
    `<a href="#/new/${p.id}" class="quick" title="New run of ${esc(p.name)}">${icon("play", { size: 14 })}<span>${esc(p.name)}</span></a>`).join("") : "";
  return session.pipelines;
}

function shell() {
  const { me } = session;
  const mac = /Mac|iPhone|iPad/.test(navigator.platform);
  $("#side-new").innerHTML = `${icon("plus")}<span>New run</span><kbd>N</kbd>`;
  $("#open-palette").innerHTML = `${icon("search", { size: 16 })}<span>Search or jump to…</span><kbd>${mac ? "⌘" : "Ctrl"} K</kbd>`;
  const label = { runs: ["runs", "Runs"], pipelines: ["pipeline", "Pipelines"], automations: ["automation", "Automations"], settings: ["settings", "Settings"] };
  $$(".side .nav a").forEach((a) => { const [i, l] = label[a.dataset.nav]; a.innerHTML = `${icon(i)}<span>${l}</span>`; });
  $("#tabbar").innerHTML = [["runs", "runs", "Runs"], ["pipelines", "pipeline", "Pipelines"], ["new", "plus", "New"], ["automations", "automation", "Automate"], ["settings", "settings", "Settings"]]
    .map(([n, i, l]) => `<a href="#/${n}" data-nav="${n}" class="${n === "new" ? "op-only" : ""}">${icon(i, { size: 22 })}<span>${l}</span></a>`).join("");
  $("#me").innerHTML = `<span class="avatar">${esc(initials(me.email))}</span><span class="who"><b>${esc(me.email === "local@localhost" ? "You (local)" : me.email)}</b><small>${esc(me.role)}</small></span>`;
  $("#me").onclick = (e) => menu(e.currentTarget, [
    { label: me.config.mode === "cloud" ? "Hosted on Cloud Run" : "Running locally", icon: "server", run: () => (location.hash = "#/settings/system") },
    { label: "Keyboard shortcuts", icon: "terminal", run: shortcutsHelp, hint: "?" },
    { label: `Theme: ${{ system: "System", light: "Light", dark: "Dark" }[theme()]}`, icon: "sparkle", run: cycleTheme },
    { label: "API docs", icon: "external", run: () => window.open("/docs", "_blank") },
    ...(me.config.auth === "oidc" ? [{ label: "Sign out", icon: "left", run: () => (location.href = "/auth/logout") }] : []),
  ]);
  $("#open-palette").onclick = () => openPalette();
  document.body.classList.toggle("is-admin", me.role === "admin");
  document.body.classList.toggle("can-operate", me.role !== "viewer");
}

// Theme: system (follows the OS), light or dark. index.html applies it before first paint.
const theme = () => localStorage.getItem("sluice-theme") || "system";
function applyTheme() {
  const t = theme();
  const dark = t === "dark" || (t === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  window.dispatchEvent(new Event("sluice-theme"));
}
function cycleTheme() {
  const next = { system: "light", light: "dark", dark: "system" }[theme()];
  localStorage.setItem("sluice-theme", next);
  applyTheme();
  toast(`Theme: ${{ system: "follows your system", light: "light", dark: "dark" }[next]}`);
  shell();
}
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", applyTheme);

function shortcutsHelp() {
  import("./ui.js").then(({ modal }) => modal(`<h2>Keyboard shortcuts</h2><dl class="keys">
    <dt><kbd>⌘/Ctrl</kbd> <kbd>K</kbd></dt><dd>Search runs, pipelines and actions</dd>
    <dt><kbd>N</kbd></dt><dd>New run</dd><dt><kbd>J</kbd> / <kbd>K</kbd></dt><dd>Next / previous run in the list</dd>
    <dt><kbd>G</kbd> then <kbd>R</kbd>, <kbd>P</kbd>, <kbd>A</kbd>, <kbd>S</kbd></dt><dd>Go to runs, pipelines, automations, settings</dd>
    <dt><kbd>Esc</kbd></dt><dd>Close panels and dialogs</dd></dl><div class="dialog-foot"><button data-close class="primary">Done</button></div>`));
}

let gPending = 0;
function keys(e) {
  const typing = e.target.closest("input, textarea, select, [contenteditable]");
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openPalette(); return; }
  if (typing || e.metaKey || e.ctrlKey || e.altKey || document.querySelector(".overlay")) return;
  const k = e.key.toLowerCase();
  if (Date.now() - gPending < 900) {
    const to = { r: "/runs", p: "/pipelines", a: "/automations", s: "/settings" }[k];
    gPending = 0;
    if (to) { location.hash = "#" + to; e.preventDefault(); }
    return;
  }
  if (k === "g") { gPending = Date.now(); return; }
  if (k === "n" && session.me.role !== "viewer") { location.hash = "#/new"; e.preventDefault(); }
  if (k === "?" || (e.shiftKey && k === "/")) shortcutsHelp();
  if (k === "/") { e.preventDefault(); openPalette(); }
}

async function boot() {
  try {
    session.me = await api("/api/me");
    features.costs = session.me.config.costs !== false;
    document.body.classList.toggle("no-costs", !features.costs);
  } catch (err) {
    $("#main").innerHTML = `<div class="page"><div class="notice error">${icon("alert")}<div><b>We couldn't confirm who you are.</b><p>${esc(err.message)}</p></div></div></div>`;
    return;
  }
  shell();
  refreshPipelines().catch(() => toast("Couldn't load pipelines", "error"));
  window.addEventListener("hashchange", route);
  document.addEventListener("keydown", keys);
  route();
}

boot();
