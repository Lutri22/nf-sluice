"""Capture the README screenshots from a seeded demo server (see seed.py).

    pip install playwright
    python devtools/screenshots/capture.py docs/images

Uses an installed Edge by default; set BROWSER_CHANNEL=chrome, or set it empty to use
Playwright's own Chromium (`playwright install chromium`). Keep the images the README uses.
"""
import json
import os
import sys
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.environ.get("SLUICE_URL", "http://127.0.0.1:8091")
CHANNEL = os.environ.get("BROWSER_CHANNEL", "msedge") or None
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "docs/images")
OUT.mkdir(parents=True, exist_ok=True)


def api(path, body=None):
    req = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


runs = api("/api/runs")
runs = runs["items"] if isinstance(runs, dict) else runs
pid = api("/api/pipelines")[0]["id"]
by_status = {}
for r in runs:
    by_status.setdefault(r["status"], []).append(r)
ok = next(r for r in runs if r["status"] == "succeeded" and not r.get("resume_of"))
failed = by_status["failed"][0]
params = {**ok["params"]}


with sync_playwright() as p:
    browser = p.chromium.launch(channel=CHANNEL, headless=True)
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
    page = ctx.new_page()

    def shot(name, url=None, wait=1500, full=False):
        if url:
            page.goto(BASE + "/#" + url)
        page.wait_for_timeout(wait)
        page.screenshot(path=str(OUT / f"{name}.png"), full_page=full)
        print("saved", name)

    def tab(name):
        page.click(f'.tabs [data-tab="{name}"]')
        page.wait_for_timeout(1200)

    # 1. live run: launch now, catch it mid-flight on the graph
    live = api("/api/runs", {"pipeline_id": pid, "revision": "1.2.0", "params": params})
    page.goto(BASE + f"/#/runs/{live['id']}")
    page.wait_for_timeout(7000)
    shot("run-live")

    # 2. failure details
    shot("run-failed", f"/runs/{failed['id']}", 2500)

    # 3-5. tabs of the successful run
    page.goto(BASE + f"/#/runs/{ok['id']}")
    page.wait_for_timeout(2500)
    shot("run-graph")
    tab("timeline"); shot("run-timeline")
    tab("tasks"); shot("run-tasks")
    tab("resources"); shot("run-resources")
    tab("tasks")
    page.click("tr[data-t]:nth-of-type(8)")
    shot("task-drawer", wait=1500)
    page.keyboard.press("Escape")

    # 6. launch form
    shot("launch", f"/new/{pid}", 3000)

    # 7. pipelines + automations
    shot("pipelines", f"/pipelines/{pid}", 2500)
    shot("automations", "/automations", 2000)

    # 8. command palette
    page.goto(BASE + "/#/runs"); page.wait_for_timeout(1500)
    page.keyboard.press("Control+k"); page.wait_for_timeout(300)
    page.keyboard.type("rna"); shot("palette", wait=800)
    page.keyboard.press("Escape")

    # 9. phone
    m = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=3, is_mobile=True, has_touch=True)
    mp = m.new_page()
    mp.goto(BASE + f"/#/runs/{failed['id']}"); mp.wait_for_timeout(2500)
    mp.screenshot(path=str(OUT / "mobile-run.png")); print("saved mobile-run")
    browser.close()
