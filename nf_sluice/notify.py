"""Run notifications: Slack, Google Chat and email.

Channel settings live in the store (document settings/notifications) so admins
can change them in the UI. SMTP credentials stay in environment variables.
"""
from __future__ import annotations

import json
import logging
import smtplib
import threading
import time
import urllib.request
from email.message import EmailMessage

from .ui_text import duration_text

log = logging.getLogger("nf_sluice.notify")
DEFAULTS = {
    "slack_webhook": "", "gchat_webhook": "", "email_enabled": False,
    "events": ["failed"], "recipients": [], "notify_launcher": True,
}
ICON = {"succeeded": "✅", "failed": "❌", "cancelled": "⏹️"}
VERB = {"succeeded": "finished", "failed": "failed", "cancelled": "was cancelled"}


def get_settings(store) -> dict:
    return {**DEFAULTS, **(store.get("settings", "notifications") or {})}


def masked(cfg: dict) -> dict:
    out = dict(cfg)
    out.pop("id", None)
    for k in ("slack_webhook", "gchat_webhook"):
        if out.get(k):
            out[k + "_set"] = True
            out[k] = out[k][:38] + "…"
    return out


def compose(run: dict, settings) -> dict:
    status = run["status"]
    url = f"{settings.public_url}/#/runs/{run['id']}" if settings.public_url else ""
    dur = (run.get("completed_at") or time.time()) - (run.get("started_at") or run.get("created_at") or time.time())
    title = f"{ICON.get(status, '')} {run['pipeline_name']} {VERB.get(status, status)}"
    lines = [f"Run {run['run_name']} ({run.get('revision') or 'default branch'})",
             f"Started by {run.get('created_by') or 'system'}, ran for {duration_text(dur)}"]
    cost = (run.get("cost") or {}).get("estimate")
    if cost:
        lines.append(f"Estimated cost ${cost:.2f}")
    f = run.get("failure")
    if status == "failed" and f:
        what = f"{(f.get('process') or '').split(':')[-1]}{' (' + f['tag'] + ')' if f.get('tag') else ''}"
        lines.append(f"Failed task: {what}, exit code {f.get('exit')}")
        if f.get("excerpt"):
            excerpt = "\n".join(f["excerpt"].splitlines()[-12:])[-1500:]
            lines.append("```\n" + excerpt + "\n```")
    elif status == "failed" and run.get("error_message"):
        lines.append("```\n" + run["error_message"][-1200:] + "\n```")
    return {"title": title, "lines": lines, "url": url}


def _post_json(url: str, payload: dict) -> None:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json; charset=UTF-8"})
    with urllib.request.urlopen(req, timeout=15) as r:
        r.read()


def send_slack(webhook: str, msg: dict) -> None:
    text = f"*{msg['title']}*\n" + "\n".join(msg["lines"])
    if msg["url"]:
        text += f"\n<{msg['url']}|Open in nf-sluice>"
    _post_json(webhook, {"text": text})


def send_gchat(webhook: str, msg: dict) -> None:
    text = f"*{msg['title']}*\n" + "\n".join(msg["lines"])
    if msg["url"]:
        text += f"\n<{msg['url']}|Open in nf-sluice>"
    _post_json(webhook, {"text": text})


def send_email(settings, to: list[str], msg: dict) -> None:
    if not settings.smtp_host or not to:
        return
    em = EmailMessage()
    em["Subject"] = msg["title"].split(" ", 1)[-1]
    em["From"] = settings.smtp_from or settings.smtp_user
    em["To"] = ", ".join(to)
    body = "\n".join(ln.replace("```", "") for ln in msg["lines"])
    if msg["url"]:
        body += f"\n\nOpen the run: {msg['url']}"
    em.set_content(body)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
        if settings.smtp_tls:
            smtp.starttls()
        if settings.smtp_user:
            smtp.login(settings.smtp_user, settings.smtp_password)
        smtp.send_message(em)


def dispatch(store, settings, run: dict, *, force: bool = False) -> list[str]:
    """Send to every configured channel. Returns a list of problems (empty = ok)."""
    cfg = get_settings(store)
    if not force and run["status"] not in cfg.get("events", []) and not run.get("notify_always"):
        return []
    msg = compose(run, settings)
    problems = []
    for key, fn in (("slack_webhook", send_slack), ("gchat_webhook", send_gchat)):
        if cfg.get(key):
            try:
                fn(cfg[key], msg)
            except Exception as exc:
                problems.append(f"{key.split('_')[0]}: {exc}")
    to = set(run.get("notify_emails") or [])
    if cfg.get("email_enabled"):
        to.update(cfg.get("recipients") or [])
        if cfg.get("notify_launcher") and "@" in (run.get("created_by") or "") and run.get("origin") in (None, "manual", "resume", "relaunch"):
            to.add(run["created_by"])
    to.discard("local@localhost")
    if to:
        try:
            send_email(settings, sorted(to), msg)
        except Exception as exc:
            problems.append(f"email: {exc}")
    return problems


def dispatch_async(store, settings, run: dict) -> None:
    def work():
        problems = dispatch(store, settings, run)
        if problems:
            log.warning("notification problems for %s: %s", run["id"], problems)
            store.patch("runs", run["id"], {"notify_errors": problems})
    threading.Thread(target=work, daemon=True).start()
