import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server():
    port = free_port()
    proc = subprocess.Popen([sys.executable, "wavelength.py", "--test-tone", "--port", str(port)], cwd=ROOT,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
    try:                                   # the venv's python.exe is a launcher with a child process
        import psutil
        for child in psutil.Process(proc.pid).children(recursive=True):
            child.kill()
    except Exception:
        pass
    proc.terminate()
    proc.wait(10)


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch(headless=True, args=["--autoplay-policy=no-user-gesture-required"])
        yield b
        b.close()


def watch_errors(page):
    errors = []
    page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type in ("error", "warning") else None)
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    return errors


def test_listener_plays_and_switches_channel(server, browser):
    page = browser.new_page()
    errors = watch_errors(page)
    page.goto(server + "/")
    page.wait_for_function("document.querySelectorAll('#channel option').length === 2")
    assert page.is_visible("#channel")
    page.click("#toggle")
    time.sleep(10)
    st = page.evaluate("wavelength.state()")
    assert st["status"] == "Playing" and st["underruns"] == 0 and st["channel"] == "tone-440"
    page.select_option("#channel", "tone-660")
    page.wait_for_function("wavelength.state().channel === 'tone-660' && wavelength.state().status === 'Playing'",
                           timeout=5000)
    assert "Tone 660 Hz" in page.inner_text("#source")
    page.click("#toggle")
    assert page.evaluate("wavelength.state().listening") is False
    assert errors == []
    page.close()


def test_control_page_adds_and_deletes_a_channel(server, browser):
    page = browser.new_page()
    errors = watch_errors(page)
    page.on("dialog", lambda d: d.accept())
    page.goto(server + "/control")
    page.wait_for_selector("#channels li")
    assert page.locator("#channels li").count() == 2
    assert page.is_disabled("#silence")                      # test-tone mode has no speaker switch
    page.wait_for_function("document.querySelectorAll('#newSource option').length === 4")
    page.select_option("#newSource", label="Tone 880 Hz")
    page.fill("#newName", "Browser test")
    page.click("#addBtn")
    row = page.locator("#channels li", has_text="Browser test")
    row.wait_for()
    assert "Test tone 880 Hz" in row.inner_text()
    row.get_by_role("button", name="Delete").click()
    row.wait_for(state="detached")
    assert page.locator("#channels li").count() == 2
    assert errors == []
    page.close()


def test_two_devices_form_a_synced_stereo_pair(server, browser):
    pages, errors = [], []
    for _ in range(2):
        page = browser.new_page()
        errors.append(watch_errors(page))
        page.goto(server + "/")
        page.wait_for_selector("#channel option", state="attached")
        page.click("#toggle")
        pages.append(page)
        time.sleep(0.5)                                   # the first page joins first, so it becomes Left
    time.sleep(10)
    a, b = [p.evaluate("wavelength.state()") for p in pages]
    assert (a["role"], b["role"]) == ("left", "right")
    assert a["status"] == "Playing · Left speaker" and b["status"] == "Playing · Right speaker"
    assert a["underruns"] == 0 and b["underruns"] == 0
    assert a["channelDelay"] == b["channelDelay"] == 120
    assert abs(a["syncErr"]) < 5 and abs(b["syncErr"]) < 5
    ea, eb = [p.evaluate("wavelength.serverToEpoch(1e7)") for p in pages]
    assert abs(ea - eb) < 3, f"clock sync disagrees by {ea - eb:.1f} ms"
    pages[0].click("#roleSeg button[data-role=both]")    # override: the pair breaks
    for page in pages:                                   # each page's role message can sit behind its own audio
        page.wait_for_function("wavelength.state().role === 'both'", timeout=5000)
    for page in pages:
        page.click("#toggle")
        page.close()
    assert errors == [[], []]
