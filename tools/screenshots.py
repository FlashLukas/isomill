"""Takes the documentation screenshots in docs/images from a simulator.

Needs Playwright (pip install playwright) and Microsoft Edge. Start a simulator
with a clean data folder, set it up, then run this:

    set USERPROFILE=%TEMP%\isomill-demo
    python -m isomill --sim --sim-speed 15 --http 8799 --no-browser

    POST /api/settings {"edge_probe_unverified_enabled": true}
    POST /api/probe/z, then load examples/demo_isolation.nc (POST /api/job/load),
    add examples/demo_drill.nc (POST /api/map/files/add), probe the map
    (POST /api/map/probe {"x0": 2, "y0": 4, "x1": 40, "y1": 21.5,
    "spacing": 3, "mode": "cuts"}) and tick levelling (POST /api/map/apply).

    python tools/screenshots.py http://127.0.0.1:8799 docs/images
"""
import json
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE, OUT = sys.argv[1].rstrip("/"), Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)


def api(path, body=None):
    req = urllib.request.Request(BASE + "/api/" + path, method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read() or b"null")


def wait_idle(timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        s = api("status")
        if s["state"] == "idle" and not s.get("op"):
            return
        time.sleep(0.3)
    raise RuntimeError("not idle")


def card(page, title):
    return page.locator(".card", has=page.locator("h2", has_text=title)).first


def shot(target, name):
    target.screenshot(path=str(OUT / name))
    print("saved", name)


with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="msedge")
    for scheme in ("light", "dark"):
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1.5,
                                  color_scheme=scheme)
        page = ctx.new_page()
        page.goto(BASE + "/")
        page.wait_for_timeout(2000)
        page.evaluate("document.getElementById('log').scrollTop = 1e6")
        shot(page, f"overview-{scheme}.png")
        ctx.close()

    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1.5)
    page = ctx.new_page()
    page.goto(BASE + "/")
    page.wait_for_timeout(2000)

    # cards
    shot(card(page, "Position"), "position.png")
    shot(card(page, "Jog"), "jog.png")
    shot(card(page, "Height map"), "heightmap-card.png")
    shot(card(page, "Edge, corner, hole"), "edge-corner-hole.png")
    shot(card(page, "Job"), "job-card.png")

    # the toolpath with the height map, zoomed in a little
    view = page.locator(".viewcol")
    shot(view, "heightmap-view.png")

    # a running job: progress, cut part highlighted, G-code panel following
    api("job/start", {})
    for _ in range(400):
        if api("status")["job"]["progress"] > 0.45:
            break
        time.sleep(0.1)
    page.wait_for_timeout(400)
    shot(page, "running.png")
    shot(page.locator(".bottom"), "gcode-running.png")

    # stop part way: the continue line is filled in and the cut part previewed
    api("stop", {})
    wait_idle()
    page.wait_for_timeout(800)
    shot(page, "continue-from-line.png")

    # the G-code editor
    page.click("#btnGEdit")
    page.locator("#gedit").evaluate("t => { t.scrollTop = 0; t.setSelectionRange(0, 0); }")
    page.wait_for_timeout(300)
    shot(page.locator(".bottom"), "gcode-editor.png")
    page.click("#btnGCancel")

    # settings
    page.click("text=Settings…")
    page.wait_for_timeout(400)
    shot(page.locator("dialog#settings"), "settings.png")
    page.keyboard.press("Escape")

    ctx.close()
    browser.close()
