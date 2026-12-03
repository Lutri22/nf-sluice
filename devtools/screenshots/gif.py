"""Record the README's animated demo: a run fills in live, fails, and is resumed.

    pip install playwright pillow
    python devtools/screenshots/gif.py docs/images/demo.gif

Needs a seeded demo server (see seed.py), by default on port 8091.
"""
import io
import json
import os
import sys
import time
import urllib.request

from PIL import Image
from playwright.sync_api import sync_playwright

BASE = os.environ.get("SLUICE_URL", "http://127.0.0.1:8091")
CHANNEL = os.environ.get("BROWSER_CHANNEL", "msedge") or None
OUT = sys.argv[1] if len(sys.argv) > 1 else "docs/images/demo.gif"
W, H = 1280, 800


def api(path, body=None):
    req = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def main():
    pipeline = api("/api/pipelines")[0]
    runs = api("/api/runs")
    runs = runs["items"] if isinstance(runs, dict) else runs
    params = next(r for r in runs if r["status"] == "succeeded")["params"]
    frames, durations = [], []

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=CHANNEL, headless=True)
        page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)

        def grab(ms):
            frames.append(Image.open(io.BytesIO(page.screenshot())).convert("RGB"))
            durations.append(ms)

        run = api("/api/runs", {"pipeline_id": pipeline["id"], "revision": "1.2.0",
                                "params": {**params, "fail_at": "STAR_ALIGN"}})
        page.goto(f"{BASE}/#/runs/{run['id']}")
        page.wait_for_timeout(1200)
        grab(1400)
        end = time.time() + 120
        while time.time() < end:  # the graph fills in until the run fails
            page.wait_for_timeout(900)
            grab(450)
            if api(f"/api/runs/{run['id']}")["status"] == "failed":
                break
        page.reload()  # make sure the header shows the failed state and its Resume button
        page.wait_for_selector("#b-resume", timeout=30000)
        page.wait_for_timeout(1500)
        grab(3500)  # hold on the failure card

        page.hover("#b-resume")
        page.wait_for_timeout(300)
        grab(900)
        # Resume without the demo's forced failure (the button would keep fail_at and fail again)
        failed = api(f"/api/runs/{run['id']}")
        resumed_id = api(f"/api/runs/{run['id']}/resume",
                         {"params": {**failed["params"], "fail_at": ""}})["id"]
        page.goto(f"{BASE}/#/runs/{resumed_id}")
        page.wait_for_timeout(1500)
        grab(1000)
        end = time.time() + 120
        while time.time() < end:  # cached tasks come back at once, the rest runs
            page.wait_for_timeout(900)
            grab(450)
            if api(f"/api/runs/{resumed_id}")["status"] == "succeeded":
                break
        page.wait_for_timeout(2000)
        grab(4000)
        browser.close()

    # one shared palette keeps the file small and the colours steady between frames
    palette = frames[len(frames) // 2].quantize(colors=96, method=Image.Quantize.MEDIANCUT)
    gif = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in frames]
    gif[0].save(OUT, save_all=True, append_images=gif[1:], duration=durations, loop=0, optimize=True)
    print(f"saved {OUT}: {len(gif)} frames, {os.path.getsize(OUT) // 1024} KB")


if __name__ == "__main__":
    main()
