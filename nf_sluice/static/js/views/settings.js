// Settings: notifications, people, audit log, system configuration.
import { api, html, esc, $, $$, ic, ago, when, toast, initials, money, features } from "../ui.js";
import { session } from "../app.js";

const SECTIONS = [["notifications", "Notifications", "bell"], ["budget", "Budget", "gauge"], ["people", "People", "users"], ["audit", "Audit log", "shield"], ["system", "System", "server"]];
const ROLE_HELP = { viewer: "Can see runs, logs and results", operator: "Can also launch, cancel, schedule and add pipelines", admin: "Can do everything, including people and notifications" };

export async function mount(root, { args }) {
  let section = args[0] || (session.me.role === "admin" ? "notifications" : "system");
  root.innerHTML = String(html`<div class="settings">
    <nav class="settings-nav" aria-label="Settings"><h1>Settings</h1>${SECTIONS.map(([k, l, i]) => html`<a href="#/settings/${k}" data-s="${k}" class="${k !== "system" ? "admin-only" : ""}">${ic(i, { size: 17 })}<span>${l}</span></a>`)}</nav>
    <div class="settings-body" id="sb"></div></div>`);
  const body = $("#sb", root);

  async function draw() {
    $$("[data-s]", root).forEach((a) => a.toggleAttribute("aria-current", a.dataset.s === section));
    body.innerHTML = `<div class="loading"><span class="dots"><i></i><i></i><i></i></span></div>`;
    if (section !== "system" && session.me.role !== "admin") { body.innerHTML = `<p class="muted">Only admins can change this.</p>`; return; }
    await ({ notifications, budget, people, audit, system })[section]();
  }

  async function budget() {
    const b = await api("/api/settings/budget");
    if (!b.enabled) {
      body.innerHTML = String(html`<header class="sb-head"><h2>Budget</h2></header><div class="notice">${ic("info")}<p>Budgets use nf-sluice's cost estimates, which are off for this executor. Turn them on with SLUICE_COSTS=true and set your prices to use budgets.</p></div>`);
      return;
    }
    body.innerHTML = String(html`<header class="sb-head"><h2>Budget</h2><p class="muted">Limits on nf-sluice's estimated cost, checked about once a minute. They are a safety net, not a hard cap: the real amount comes from Cloud Billing, hours later, so keep a budget alert there too.</p></header>
      <form id="bf" class="stack">
        <div class="card"><dl class="facts"><dt>Estimated spend this month</dt><dd><b>${money(b.month_spend)}</b>${b.monthly_limit ? html` of ${money(b.monthly_limit)}` : ""}</dd></dl></div>
        <fieldset class="card"><legend>Limits</legend>
          <div class="grid-2"><div class="field"><label for="b-run">Per run (USD)</label><input id="b-run" type="number" min="0" step="0.01" value="${b.run_limit || ""}" placeholder="No limit"></div>
          <div class="field"><label for="b-month">Per calendar month (USD)</label><input id="b-month" type="number" min="0" step="0.01" value="${b.monthly_limit || ""}" placeholder="No limit"></div></div></fieldset>
        <fieldset class="card"><legend>When a limit is reached</legend>
          <label class="radio"><input type="radio" name="b-act" value="warn" ${b.action !== "stop" ? "checked" : ""}> Warn: flag the run and keep going</label>
          <label class="radio"><input type="radio" name="b-act" value="stop" ${b.action === "stop" ? "checked" : ""}> Stop: cancel a run over its limit, and launch nothing new once the month's limit is reached</label>
          <p class="hint">Stopped runs can be resumed later; finished tasks come from the cache.</p></fieldset>
        <div class="form-foot"><span class="spacer"></span><button class="primary">Save</button></div></form>`);
    $("#bf", body).onsubmit = async (e) => {
      e.preventDefault();
      const num = (s) => Math.max(0, Number($(s, body).value) || 0);
      try {
        await api("/api/settings/budget", { method: "PUT", body: { run_limit: num("#b-run"), monthly_limit: num("#b-month"), action: $("[name=b-act]:checked", body).value } });
        toast("Budget saved"); budget();
      } catch (err) { toast(err.message, "error"); }
    };
  }

  async function notifications() {
    const n = await api("/api/settings/notifications");
    body.innerHTML = String(html`<header class="sb-head"><h2>Notifications</h2><p class="muted">Tell people when runs finish or fail, with the failing task and its error.</p></header>
      <form id="nf" class="stack">
        <fieldset class="card"><legend>When</legend>
          <div class="chips">${[["failed", "A run fails"], ["succeeded", "A run succeeds"], ["cancelled", "A run is cancelled"]].map(([k, l]) => html`<label class="chip-check"><input type="checkbox" name="ev" value="${k}" ${n.events.includes(k) ? "checked" : ""}><span>${l}</span></label>`)}</div>
        </fieldset>
        <fieldset class="card"><legend>Slack</legend>
          <div class="field"><label for="n-slack">Incoming webhook URL</label><input id="n-slack" value="${n.slack_webhook}" placeholder="https://hooks.slack.com/services/…" spellcheck="false">
          <p class="hint">In Slack, create an app with an incoming webhook for the channel you want.</p></div></fieldset>
        <fieldset class="card"><legend>Google Chat</legend>
          <div class="field"><label for="n-gchat">Space webhook URL</label><input id="n-gchat" value="${n.gchat_webhook}" placeholder="https://chat.googleapis.com/v1/spaces/…" spellcheck="false">
          <p class="hint">In the Chat space, open Apps &amp; integrations, then Webhooks.</p></div></fieldset>
        <fieldset class="card"><legend>Email</legend>
          ${n.email_configured ? "" : html`<div class="notice warn">${ic("info")}<p>Email needs an SMTP server. Set SLUICE_SMTP_HOST, SLUICE_SMTP_USER, SLUICE_SMTP_PASSWORD and SLUICE_SMTP_FROM, then restart.</p></div>`}
          <label class="switch"><input type="checkbox" id="n-email" ${n.email_enabled ? "checked" : ""}><span></span>Send emails</label>
          <label class="switch"><input type="checkbox" id="n-launcher" ${n.notify_launcher ? "checked" : ""}><span></span>Email the person who launched the run</label>
          <div class="field mt"><label for="n-rcpt">Always email</label><input id="n-rcpt" value="${n.recipients.join(", ")}" placeholder="bioinfo-team@example.org"></div>
          <p class="hint">People can also tick “Email me when it finishes” when they launch.</p></fieldset>
        ${!n.public_url ? html`<div class="notice warn">${ic("info")}<p>Set SLUICE_PUBLIC_URL so messages can link to the run.</p></div>` : ""}
        <div class="form-foot"><button type="button" id="n-test">${ic("bell", { size: 16 })} Send a test</button><span class="spacer"></span><button class="primary">Save</button></div>
      </form>`);
    const collect = () => ({
      slack_webhook: $("#n-slack", body).value.trim(), gchat_webhook: $("#n-gchat", body).value.trim(),
      email_enabled: $("#n-email", body).checked, notify_launcher: $("#n-launcher", body).checked,
      recipients: $("#n-rcpt", body).value.split(/[,\s]+/).filter(Boolean),
      events: $$("[name=ev]:checked", body).map((c) => c.value),
    });
    $("#nf", body).onsubmit = async (e) => { e.preventDefault(); try { await api("/api/settings/notifications", { method: "PUT", body: collect() }); toast("Notification settings saved"); notifications(); } catch (err) { toast(err.message, "error"); } };
    $("#n-test", body).onclick = async () => {
      try {
        await api("/api/settings/notifications", { method: "PUT", body: collect() });
        const r = await api("/api/settings/notifications/test", { method: "POST" });
        r.ok ? toast("Test sent. Check your channels.") : toast("Some channels failed: " + r.problems.join("; "), "error");
      } catch (err) { toast(err.message, "error"); }
    };
  }

  async function people() {
    const users = await api("/api/users");
    const auth = session.me.config.auth;
    const intro = auth === "iap" ? "People sign in with Google through Identity-Aware Proxy. Give them access in IAP first, then set their role here."
      : auth === "oidc" ? "People sign in with your organisation's single sign-on. Roles from groups (if configured) apply automatically; you can raise anyone's role here."
      : "Without sign-in there's one user with full access. Use single sign-on or IAP to share nf-sluice with a team.";
    body.innerHTML = String(html`<header class="sb-head"><h2>People</h2><p class="muted">${intro}</p></header>
      <div class="card flush">${users.length ? html`<div class="people">${users.map((u) => html`<div class="person"><span class="avatar">${initials(u.email)}</span><span class="grow"><b>${u.email}</b><small class="faint">Last seen ${ago(u.last_seen)}</small></span>
        <select data-email="${u.email}" aria-label="Role for ${u.email}">${["viewer", "operator", "admin"].map((r) => html`<option value="${r}" ${u.role === r ? "selected" : ""}>${r}</option>`)}</select></div>`)}</div>`
        : html`<div class="empty-block"><p class="muted">People appear here after they first sign in.</p></div>`}
        <form id="add" class="add-person"><input id="add-email" placeholder="name@example.org" aria-label="Email"><select id="add-role" aria-label="Role"><option>operator</option><option>viewer</option><option>admin</option></select><button>${ic("plus", { size: 16 })} Add</button></form></div>
      <dl class="role-help">${Object.entries(ROLE_HELP).map(([r, h]) => html`<dt>${r}</dt><dd>${h}</dd>`)}</dl>`);
    const setRole = async (email, role) => { try { await api(`/api/users/${encodeURIComponent(email)}`, { method: "PUT", body: { role } }); toast(`${email} is now ${role}`); } catch (e) { toast(e.message, "error"); } };
    $$("[data-email]", body).forEach((s) => s.onchange = () => setRole(s.dataset.email, s.value));
    $("#add", body).onsubmit = async (e) => { e.preventDefault(); const em = $("#add-email", body).value.trim(); if (!em.includes("@")) return toast("Enter an email address", "error"); await setRole(em, $("#add-role", body).value); people(); };
  }

  async function audit() {
    const rows = await api("/api/audit?limit=300");
    body.innerHTML = String(html`<header class="sb-head"><h2>Audit log</h2><p class="muted">Who did what, newest first.</p></header>
      <div class="card flush"><div class="table-wrap tall"><table><thead><tr><th>When</th><th>Who</th><th>Action</th><th>Target</th></tr></thead><tbody>
        ${rows.map((a) => html`<tr><td class="small nowrap">${when(a.ts)}</td><td class="small">${(a.user || "system").replace("local@localhost", "you")}</td><td><code>${a.action}</code></td>
          <td class="small">${a.action.startsWith("run.") ? html`<a class="mono" href="#/runs/${a.target}">${a.target}</a>` : html`<span class="mono">${a.target}</span>`}${a.detail && Object.keys(a.detail).length ? html`<span class="sub mono">${JSON.stringify(a.detail).slice(0, 120)}</span>` : ""}</td></tr>`)}
      </tbody></table></div></div>`);
  }

  async function system() {
    const c = session.me.config;
    const sign = { none: "None (localhost only)", iap: "Google Identity-Aware Proxy", oidc: "OpenID Connect" }[c.auth] || c.auth;
    const rows = [["Mode", c.mode === "cloud" ? "Cloud Run, head jobs on Google Batch" : "Local, head jobs on this machine"], ["Executor", c.executor],
      ...(c.hpc ? [["Queue", c.queue || "Cluster default"]] : [["Project", c.project || "—"], ["Region", c.region], ["Spot VMs", c.spot ? "Yes" : "No"]]),
      ["Sign-in", sign], ["Work directory", c.work_dir || "Nextflow default"], ["Browsable storage", c.storage_roots.join(", ") || "None"],
      ["Samplesheets saved to", c.staging_uri || "Not set"], ["Runs at once", c.max_concurrent_runs],
      ...(c.costs ? [["Billing export", c.billing ? "Connected" : "Not connected"], ["Price per vCPU hour", `$${c.prices.vcpu_hour}`],
        ["Price per GB hour", `$${c.prices.gb_hour}`]] : [["Cost estimates", "Off (turn on with SLUICE_COSTS=true)"]])];
    body.innerHTML = String(html`<header class="sb-head"><h2>System</h2><p class="muted">Set with SLUICE_* environment variables; restart to change.</p></header>
      <div class="card"><dl class="facts wide">${rows.map(([k, v]) => html`<dt>${k}</dt><dd class="${/directory|storage|saved/.test(k) ? "mono small" : ""}">${v}</dd>`)}</dl></div>`);
  }

  await draw();
  return { async update({ args: a }) { section = a[0] || section; await draw(); } };
}
