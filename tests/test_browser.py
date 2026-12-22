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
    page.click(".tile[data-open=settings]")                  # channels live under Settings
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
    pages[0].click("summary:has-text('Sound settings')")        # the speaker setting is folded away
    pages[0].click("#roleSeg button[data-role=both]")    # override: the pair breaks
    for page in pages:                                   # each page's role message can sit behind its own audio
        page.wait_for_function("wavelength.state().role === 'both'", timeout=5000)
    for page in pages:
        page.click("#toggle")
        page.close()
    assert errors == [[], []]


def test_locked_phone_reports_whether_the_sound_kept_going(server, browser):
    """P0: lock the phone for 5 minutes and the music never drops. The page checks this itself: back from the lock
    screen, it says whether the sound ever stopped."""
    page = browser.new_page()
    errors = watch_errors(page)
    page.goto(server + "/")
    page.wait_for_selector("#channel option", state="attached")
    page.click("#toggle")
    page.wait_for_function("wavelength.state().status.indexOf('Playing') === 0", timeout=10000)
    page.evaluate("wavelength.lockReportAfter(2)")
    lock = """(hidden) => {
        Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
        Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => hidden ? 'hidden' : 'visible' });
        document.dispatchEvent(new Event('visibilitychange'));
    }"""
    page.evaluate(lock, True)
    time.sleep(3)
    page.evaluate(lock, False)
    report = page.locator("#lockReport")
    report.wait_for(state="visible", timeout=3000)
    assert "never stopped" in report.inner_text(), report.inner_text()
    page.evaluate(lock, True)                               # a short look away says nothing
    page.evaluate(lock, False)
    page.click("#toggle")
    assert errors == []
    page.close()


def test_command_bar_does_what_you_pick(server, browser):
    """The host opens the command bar, narrows it with a few letters and picks: nothing to type in full."""
    page = browser.new_page()
    errors = watch_errors(page)
    page.goto(server + "/control")
    page.wait_for_function("document.getElementById('liveTitle').textContent !== 'Starting…'")
    page.keyboard.press("Control+k")
    page.wait_for_selector("#cmd", state="visible")
    labels = page.locator("#cmdList .act .label").all_inner_texts()
    assert "Lock the door" in labels and "Sync the room" in labels
    page.keyboard.type("lock")
    assert page.locator("#cmdList .act").count() == 1
    page.keyboard.press("Enter")
    page.wait_for_selector("#cmd", state="hidden")
    page.wait_for_selector("#doorMode button[data-mode=locked][aria-checked=true]", state="attached")   # in Settings
    page.click("#cmdOpen")
    assert "Lock the door" not in page.locator("#cmdList .act .label").all_inner_texts()   # it only offers what fits now
    page.locator("#cmdList .act", has_text="Make guests knock").click()
    page.wait_for_selector("#doorMode button[data-mode=ask][aria-checked=true]", state="attached")
    page.keyboard.press("Control+k")
    page.keyboard.press("Escape")
    assert page.is_hidden("#cmd")
    assert errors == []
    page.close()


def wifi_ip():
    """This machine's Wi-Fi address, so a page opened there counts as a guest and not as the host."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))         # sends nothing; picks the outgoing interface
            ip = s.getsockname()[0]
    except OSError:
        return None
    return None if ip.startswith("127.") else ip


def test_guest_hears_sound_soon_after_being_let_in(server, browser):
    """The v1 gate: a guest hears sound within 10 s of scanning. The host's own tap is the only slow step left,
    so everything the software does (load the page, knock, notice the yes, start playing) must fit in 3 s.
    And no second tap: the Knock tap already allowed sound."""
    ip = wifi_ip()
    if ip is None:
        pytest.skip("needs a Wi-Fi or Ethernet address, so the page counts as a guest")
    guest_url = server.replace("127.0.0.1", ip)
    page = browser.new_page()
    errors = watch_errors(page)
    t0 = time.monotonic()
    page.goto(guest_url + "/")
    page.wait_for_selector("#knockName", state="visible", timeout=5000)
    loaded = time.monotonic() - t0
    page.fill("#knockName", "Riya")
    t1 = time.monotonic()
    page.click("#knockBtn")
    lobby = None
    while time.monotonic() - t1 < 5:
        lobby = json_get(server + "/api/lobby")
        if lobby["waiting"]:
            break
        time.sleep(0.05)
    assert lobby and lobby["waiting"], "the knock never reached the host"
    knocked = time.monotonic() - t1
    t2 = time.monotonic()
    json_post(server + f"/api/lobby/{lobby['waiting'][0]['id']}/admit", {})
    page.wait_for_function("wavelength.state().status === 'Playing' && wavelength.state().buffered > 0",
                           timeout=5000)
    to_sound = time.monotonic() - t2
    st = page.evaluate("wavelength.state()")
    assert st["listening"] and st["ctxState"] == "running"
    print(f"\n  page {loaded:.2f}s · knock {knocked:.2f}s · let in to sound {to_sound:.2f}s")
    assert loaded + knocked + to_sound < 3.0
    assert page.is_visible("#welcome")                                # mark the moment: "You're in 🎸"
    assert page.inner_text("#welcomeTitle").startswith("You’re in ")
    assert "The music’s starting." in page.inner_text("#welcomeText")
    page.wait_for_selector("#welcome", state="hidden", timeout=5000)  # then it gets out of the way
    assert errors == []
    page.close()


def test_host_header_says_what_is_on(server, browser):
    """The top of the host page says what everyone is watching in party words, not 'Ready' and a device count."""
    page = browser.new_page()
    errors = watch_errors(page)
    page.goto(server + "/control")
    page.wait_for_function("document.getElementById('liveTitle').textContent !== 'Starting…'")
    json_post(server + "/api/watch/start", {"app": "Netflix", "title": "The Night Train"})
    try:
        page.wait_for_function("document.getElementById('liveTitle').textContent === 'Paused: The Night Train'",
                               timeout=5000)
        assert "Netflix" in page.inner_text("#liveSub")
    finally:
        json_post(server + "/api/watch/stop", {})
    page.wait_for_function("!document.getElementById('liveTitle').textContent.includes('Night Train')", timeout=5000)
    assert errors == []
    page.close()


def test_host_header_shows_who_is_here(server, browser):
    """Let a guest in and their face and name appear at the top of the host page, with what is playing to them."""
    ip = wifi_ip()
    if ip is None:
        pytest.skip("needs a Wi-Fi or Ethernet address, so the page counts as a guest")
    host = browser.new_page()
    errors = watch_errors(host)
    host.goto(server + "/control")
    guest = browser.new_page()
    guest.goto(server.replace("127.0.0.1", ip) + "/")
    guest.wait_for_selector("#knockName", state="visible", timeout=5000)
    guest.fill("#knockName", "Meera")
    guest.click("#knockBtn")
    host.wait_for_selector("#liveKnock:not([hidden])", timeout=5000)
    host.click("#liveLetIn")
    host.locator("#liveWho .face", has_text="Meera").wait_for(timeout=5000)
    host.wait_for_function("document.getElementById('liveTitle').textContent.startsWith('▶ ')", timeout=8000)
    assert "phone" in host.inner_text("#liveSub")
    assert errors == []
    guest.close()
    host.close()


def test_guest_knock_is_honest_and_shows_who_is_here(server, browser):
    """A guest is asked to hold the phone near the laptop only while the laptop really listens; once in, they see
    who's here."""
    ip = wifi_ip()
    if ip is None:
        pytest.skip("needs a Wi-Fi or Ethernet address, so the page counts as a guest")
    guest = browser.new_page()
    errors = watch_errors(guest)
    guest.goto(server.replace("127.0.0.1", ip) + "/")
    guest.wait_for_selector("#knockName", state="visible", timeout=5000)
    guest.fill("#knockName", "Tara")
    guest.wait_for_timeout(2100)                       # one knock per address every 2 s, and other tests knock too
    guest.evaluate("window.tones = 0; var p = KnockTone.play; KnockTone.play = function () { tones++; return p.apply(this, arguments); }; 0")
    guest.click("#knockBtn")
    guest.wait_for_function("document.getElementById('waitTitle').textContent === 'Waiting for the host to let you in…'",
                            timeout=5000)
    assert "Tara" in guest.inner_text("#waitText") and guest.is_hidden("#heardChip") and guest.is_hidden("#knockAgain")
    try:
        json_post(server + "/api/presence/listening", {"on": True})             # the host turns on listening
        guest.wait_for_selector("#knockAgain:not([hidden])", timeout=5000)      # the tone is the guest's choice
        guest.wait_for_timeout(1500)
        assert guest.evaluate("tones") == 0, "the waiting phone made a sound by itself"
        assert guest.inner_text("#waitTitle") == "Waiting for the host to let you in…"
        guest.click("#knockAgain")
        assert guest.evaluate("tones") == 1                                     # once, on the tap
    finally:
        json_post(server + "/api/presence/listening", {"on": False})
    [tara] = [v for v in json_get(server + "/api/lobby")["waiting"] if v["name"] == "Tara"]
    json_post(server + f"/api/lobby/{tara['id']}/admit", {})
    guest.wait_for_selector("#people:not([hidden])", timeout=8000)
    row = guest.inner_text("#people")
    assert row.startswith("Just you so far") or "You" in row, row    # alone, or among the others let in earlier
    # one screen: one volume number, four big buttons, no drive link for a guest
    assert guest.locator(".party-tabs > *").all_inner_texts() == ["🎸\nPlay", "🎵\nAsk for a song", "💬\nChat",
                                                                  "🎬\nWatch"]
    assert guest.locator("#boost, #background").count() == 0 and guest.is_hidden("#filesLink")
    assert errors == []
    guest.close()


def test_host_names_the_party_and_guests_see_it(server, browser):
    """A new host is asked once for the party's name; guests see it at the door and in the tab title."""
    ip = wifi_ip()
    if ip is None:
        pytest.skip("needs a Wi-Fi or Ethernet address, so the page counts as a guest")
    host = browser.new_page()
    errors = watch_errors(host)
    host.goto(server + "/control")
    try:
        host.wait_for_selector("#namePartyCard:not([hidden])", timeout=5000)
        host.fill("#partyName", "Sudhanshu’s party")
        host.click("#partySave")
        host.click(".tile[data-open=invite]")                         # the name and the code live under Invite
        host.wait_for_selector("#partyLine:not([hidden])", timeout=5000)
        assert host.inner_text("#partyShow") == "Sudhanshu’s party" and host.is_hidden("#namePartyCard")
        host.wait_for_function("document.title.startsWith('Sudhanshu’s party')", timeout=5000)

        guest = browser.new_page()
        json_post(server + "/api/door", {"mode": "ask"})
        guest.goto(server.replace("127.0.0.1", ip) + "/")
        guest.wait_for_function("document.getElementById('doorTitle').textContent === 'Join Sudhanshu’s party'",
                                timeout=5000)
        assert guest.title().startswith("Sudhanshu’s party")
        guest.close()

        host.click("#partyRename")                                      # rename later
        assert host.input_value("#partyName") == "Sudhanshu’s party"
        host.fill("#partyName", "Rooftop")
        host.press("#partyName", "Enter")
        host.wait_for_function("document.getElementById('partyShow').textContent === 'Rooftop'", timeout=5000)
        assert errors == []
    finally:
        json_post(server + "/api/party", {"name": ""})
        host.close()


def test_big_join_screen_and_invite(server, browser):
    """The host can put the join QR, address and code on a TV, and share a ready-made invite."""
    json_post(server + "/api/door", {"mode": "ask"})
    json_post(server + "/api/party", {"name": "Rooftop"})
    context = browser.new_context(permissions=["clipboard-read", "clipboard-write"])
    host = context.new_page()
    errors = watch_errors(host)
    try:
        host.add_init_script("localStorage.setItem('wl.partyAsked', '1'); delete Navigator.prototype.share;")
        host.goto(server + "/control")
        host.click(".tile[data-open=invite]")
        host.wait_for_selector("#partyLine:not([hidden])", timeout=5000)
        host.click("#stageOpen")
        host.wait_for_selector("#stage:not([hidden])", timeout=5000)
        assert host.inner_text("#stageTitle") == "Join Rooftop"
        assert host.inner_text("#stageUrl") != "" and host.get_attribute("#stageQr", "src").startswith("/api/qr.svg")
        assert len(host.inner_text("#stageDigits").replace(" ", "")) == 6      # guests knock, so the code shows
        host.keyboard.press("Escape")
        host.wait_for_selector("#stage", state="hidden", timeout=5000)

        host.click("#inviteShare")                                    # no share sheet here, so it copies
        host.wait_for_selector("#inviteDone:not([hidden])", timeout=5000)
        text = host.evaluate("navigator.clipboard.readText()")
        assert text.startswith("Join Rooftop on Wi-Fi: http") and text.endswith("/")
        assert errors == []
    finally:
        json_post(server + "/api/party", {"name": ""})
        context.close()


def test_new_host_is_walked_through_setup(server, browser):
    """A new laptop gets four short screens: name, who can come in, the microphone, and the code."""
    json_post(server + "/api/setup", {"done": False})
    json_post(server + "/api/door", {"mode": "open"})
    host = browser.new_page()
    errors = watch_errors(host)
    try:
        host.goto(server + "/control")
        host.wait_for_selector("#setup:not([hidden])", timeout=5000)
        assert host.inner_text("#setupStep").lower() == "step 1 of 3"     # open door: no microphone step
        assert host.is_hidden("#namePartyCard")                     # setup asks for the name instead
        host.fill("#setupName", "Rooftop")
        host.press("#setupName", "Enter")
        host.wait_for_selector("section[data-step=door]:not([hidden])", timeout=5000)
        host.click(".choice[data-mode=ask]")                       # knocking adds the microphone step
        host.wait_for_selector("section[data-step=mic]:not([hidden])", timeout=5000)
        assert host.inner_text("#setupStep").lower() == "step 3 of 4"
        host.click("#setupMicSkip")
        host.wait_for_selector("section[data-step=ready]:not([hidden])", timeout=5000)
        assert host.inner_text("#setupReadyTitle") == "Rooftop is ready"
        assert host.get_attribute("#setupQr", "src").startswith("/api/qr.svg") and host.inner_text("#setupUrl")
        host.click("#setupDone")
        host.wait_for_selector("#setup", state="hidden", timeout=5000)
        lobby = json_get(server + "/api/lobby")
        assert lobby["setUp"] is True and lobby["party"] == "Rooftop" and lobby["mode"] == "ask"

        again = browser.new_page()                                  # asked once per laptop, not per browser
        again.goto(server + "/control")
        again.wait_for_selector("#partyLine:not([hidden])", state="attached", timeout=5000)
        assert again.is_hidden("#setup")
        again.close()
        assert errors == []
    finally:
        json_post(server + "/api/party", {"name": ""})
        json_post(server + "/api/setup", {"done": True})
        host.close()


def test_microphone_is_explained_once_before_it_is_used(server, browser):
    """Listen for knocks and Sync the room share one explainer, shown before the browser's own prompt."""
    host = browser.new_page()
    errors = watch_errors(host)
    try:
        host.goto(server + "/control")
        host.click(".tile[data-open=settings]")                       # Listen for knocks is a setting
        host.wait_for_selector("#hearRow", timeout=5000)
        host.click("#hear")
        host.wait_for_selector("#micAsk:not([hidden])", timeout=5000)
        assert "Knocks" in host.inner_text("#micAsk") and "Sync the room" in host.inner_text("#micAsk")
        host.click("#micLater")                                       # Not now: nothing turns on
        assert host.is_hidden("#micAsk") and not host.is_checked("#hear")

        host.click("#view-settings [data-back]")
        host.click(".tile[data-open=sync]")
        host.click("#syncBtn")                                        # the other use asks the same way
        host.wait_for_selector("#micAsk:not([hidden])", timeout=5000)
        host.keyboard.press("Escape")
        assert host.is_hidden("#micAsk") and host.inner_text("#syncResult") == ""

        host.click("#view-sync [data-back]")
        host.click(".tile[data-open=settings]")
        host.click("#hearRow .mic-why")                               # "What does it hear?" only explains
        host.wait_for_selector("#micInfoActs:not([hidden])", timeout=5000)
        host.click("#micGotIt")
        assert host.is_hidden("#micAsk") and not host.is_checked("#hear")
        assert errors == []
    finally:
        host.close()


def test_chat_pings_softly_and_sends_quick_emoji(server, browser):
    """Someone else's message plays a soft ping (not your own, not old ones), and one tap sends an emoji."""
    ip = wifi_ip()
    if ip is None:
        pytest.skip("needs a Wi-Fi or Ethernet address, so the page counts as a guest")
    json_post(server + "/api/door", {"mode": "open"})
    json_post(server + "/api/chat", {"text": "welcome all"})            # already there: no ping for it
    guest = browser.new_page()
    errors = watch_errors(guest)
    try:
        guest.goto(server.replace("127.0.0.1", ip) + "/")
        guest.wait_for_selector("body.in-party", timeout=5000)
        guest.click(".party-tabs button[data-ptab=chat]")
        guest.wait_for_function("document.getElementById('chatLog').textContent.includes('welcome all')", timeout=5000)
        guest.wait_for_timeout(2200)
        assert guest.evaluate("wavelength.pings()") == 0

        json_post(server + "/api/chat", {"text": "pizza is here 🍕"})     # the host says something
        guest.wait_for_function("wavelength.pings() === 1", timeout=5000)

        guest.wait_for_timeout(4100)
        guest.click("#chatQuick button[aria-label='Send 🔥']")           # one tap sends it
        guest.wait_for_selector("#chatLog li.mine.big", timeout=5000)     # emoji-only shows big
        guest.wait_for_timeout(2200)
        assert guest.evaluate("wavelength.pings()") == 1                  # not for your own message

        guest.click("#chatSound")
        assert guest.inner_text("#chatSound") == "🔕 Off"
        json_post(server + "/api/chat", {"text": "last call"})
        guest.wait_for_function("document.getElementById('chatLog').textContent.includes('last call')", timeout=5000)
        assert guest.evaluate("wavelength.pings()") == 1                  # sound off: no ping
        assert errors == []
    finally:
        guest.close()
        json_post(server + "/api/door", {"mode": "ask"})


def test_host_page_is_a_now_card_tiles_and_settings(server, browser):
    """Home is what's on, five big things to do and Settings; every tile opens its view and Back comes home."""
    page = browser.new_page()
    errors = watch_errors(page)
    page.goto(server + "/control#settings")                           # a new visit always opens on home
    page.wait_for_function("document.getElementById('liveTitle').textContent !== 'Starting…'")
    assert page.is_visible("#view-home") and page.is_hidden("#view-settings") and "#" not in page.url
    tiles = page.locator(".tile").evaluate_all("ts => ts.map(t => t.getAttribute('data-open'))")
    assert tiles == ["invite", "watch", "requests", "chat", "sync", "settings"]
    looks_for = {"invite": "#joinQr", "watch": "#watchCard", "requests": "#requestList", "chat": "#chatText",
                 "sync": "#syncBtn", "settings": "#doorMode"}
    for name, el in looks_for.items():
        page.click(f".tile[data-open={name}]")
        page.wait_for_selector(f"#view-{name}", timeout=3000)
        assert page.is_visible(el) and page.is_hidden("#view-home") and page.url.endswith("#" + name)
        if name == "invite":
            page.go_back()                                            # the browser's Back works too
        else:
            page.click(f"#view-{name} [data-back]")
        page.wait_for_selector("#view-home", timeout=3000)
    page.keyboard.press("Control+k")                                  # the command bar reaches into the views
    page.keyboard.type("pair")
    page.keyboard.press("Enter")
    page.wait_for_selector("#view-settings", timeout=3000)
    page.click("#pairCancel")
    assert errors == []
    page.close()


def test_host_devices_see_the_drive_link(server, browser):
    page = browser.new_page()
    page.goto(server + "/")
    page.wait_for_selector("#filesLink:not([hidden])", timeout=5000)      # this laptop counts as paired
    page.close()


def json_get(url):
    import json
    with urllib.request.urlopen(url, timeout=3) as r:
        return json.load(r)


def json_post(url, body):
    import json
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=3) as r:
        return json.load(r)
