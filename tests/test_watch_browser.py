"""Watch together in real browsers: two screens play the host's video at the same moment, and follow its pause and
seek. The clip is recorded by the browser itself from an animated canvas, so the test needs no video tools."""

import base64
import json
import os
import subprocess
import sys
import time
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_browser import ROOT, free_port, watch_errors  # noqa: E402

RECORD = """async (seconds) => {
    const c = document.createElement('canvas'); c.width = 320; c.height = 180;
    const g = c.getContext('2d'), stream = c.captureStream(30);
    const rec = new MediaRecorder(stream, { mimeType: 'video/webm;codecs=vp8', videoBitsPerSecond: 300000 });
    const parts = []; rec.ondataavailable = e => parts.push(e.data);
    const t0 = performance.now();
    const draw = () => { const t = (performance.now() - t0) / 1000;
        g.fillStyle = `hsl(${(t * 60) % 360} 70% 40%)`; g.fillRect(0, 0, 320, 180);
        g.fillStyle = '#fff'; g.font = '48px sans-serif'; g.fillText(t.toFixed(1), 100, 110);
        if (t < seconds) requestAnimationFrame(draw); };
    rec.start(); draw();
    await new Promise(r => setTimeout(r, seconds * 1000)); rec.stop();
    await new Promise(r => rec.onstop = r);
    const buf = new Uint8Array(await new Blob(parts, { type: 'video/webm' }).arrayBuffer());
    let s = ''; for (let i = 0; i < buf.length; i += 32768) s += String.fromCharCode.apply(null, buf.subarray(i, i + 32768));
    return btoa(s);
}"""


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch(headless=True, args=["--autoplay-policy=no-user-gesture-required"])
        yield b
        b.close()


@pytest.fixture(scope="module")
def server(browser, tmp_path_factory):
    share = tmp_path_factory.mktemp("share")
    page = browser.new_page()
    page.goto("about:blank")
    (share / "Clip.webm").write_bytes(base64.b64decode(page.evaluate(RECORD, 12)))
    page.close()
    port = free_port()
    proc = subprocess.Popen([sys.executable, "wavelength.py", "--test-tone", "--port", str(port), "--share-dir", str(share)],
                            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 20
    while True:
        try:
            urllib.request.urlopen(url + "/api/channels", timeout=1)
            break
        except OSError:
            if time.time() > deadline:
                proc.kill()
                raise
            time.sleep(0.2)
    yield url
    proc.terminate()
    proc.wait(10)


def post(url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body or {}).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=5))


def test_two_screens_watch_in_step(server, browser):
    post(server + "/api/watch/start", {"path": "Clip.webm"})
    pages, errors = [], []
    for _ in range(2):
        page = browser.new_page()
        errors.append(watch_errors(page))
        page.goto(server + "/watch")
        page.click("#tap")
        pages.append(page)
    post(server + "/api/watch/play", {"position": 1})
    for page in pages:
        page.wait_for_function("watch.state().playing && Math.abs(watch.state().err) < 0.15", timeout=8000)
    time.sleep(1)
    a, b = [p.evaluate("watch.state()") for p in pages]
    assert abs(a["time"] - b["time"]) < 0.3, (a, b)           # read a few ms apart, so allow a little
    assert abs(a["err"]) < 0.15 and abs(b["err"]) < 0.15
    assert "In step" in pages[0].inner_text("#status")

    post(server + "/api/watch/pause")
    for page in pages:
        page.wait_for_function("!watch.state().playing", timeout=4000)
    a, b = [p.evaluate("watch.state()") for p in pages]
    assert abs(a["time"] - b["time"]) < 0.3
    assert "Paused" in pages[1].inner_text("#status")

    post(server + "/api/watch/seek", {"position": 6})
    post(server + "/api/watch/play")
    for page in pages:
        page.wait_for_function("watch.state().playing && Math.abs(watch.state().time - watch.state().target) < 0.15",
                               timeout=8000)
        assert 5.5 < page.evaluate("watch.state().time") < 9

    state = json.load(urllib.request.urlopen(server + "/api/watch?peek=1"))
    assert len(state["watching"]) == 1                        # both screens are this laptop: one viewer
    post(server + "/api/watch/stop")
    for page in pages:
        page.wait_for_selector("#empty", state="visible", timeout=4000)
        page.close()
    assert errors == [[], []]


def test_netflix_style_countdown_and_clock(server, browser):
    """Netflix and the like can't be steered by a page: everyone gets the same countdown, GO and clock instead."""
    post(server + "/api/watch/start", {"app": "Netflix", "title": "Stranger Things S4 E1"})
    post(server + "/api/watch/seek", {"position": 2530})
    page = browser.new_page()
    errors = watch_errors(page)
    page.goto(server + "/watch")
    page.wait_for_function("document.getElementById('eSay').textContent === 'Get ready'")
    assert page.inner_text("#eClock") == "42:10" and page.is_hidden("#tap")      # nothing to tap: it plays elsewhere
    post(server + "/api/watch/play", {"countdown": 3})
    page.wait_for_function("document.getElementById('eSay').textContent === 'Press play on GO'", timeout=3000)
    assert page.inner_text("#eClock") in ("3", "2")
    page.wait_for_function("document.getElementById('eClock').textContent === 'GO'", timeout=5000)
    page.wait_for_function("document.getElementById('eClock').textContent === '42:12'", timeout=5000)
    post(server + "/api/watch/pause")
    page.wait_for_function("document.getElementById('eSay').textContent === 'Paused · pause yours too'", timeout=3000)
    post(server + "/api/watch/stop")
    page.wait_for_selector("#empty", state="visible", timeout=4000)
    page.close()
    assert errors == []
