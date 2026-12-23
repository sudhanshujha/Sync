import asyncio
import json

import pytest

from app.services.audio.channels import (DEFAULT_CHANNELS, TEST_CHANNELS, ChannelManager, ChannelStore,
                                         UnknownChannel, slugify, validate_name, validate_source)
from helpers import closes, drain, make_listener


class FakeSource:
    def __init__(self, source):
        self.source = source
        self.hub = None
        self.running = False
        self.status = "Fake running"
        self.starts = 0
        self.stops = 0

    def start(self, sink):
        self.hub = sink
        self.running = True
        self.starts += 1

    def stop(self, wait=False, timeout=3.0):
        self.running = False
        self.stops += 1


@pytest.fixture
def loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


def make_manager(loop, store=None, app_capture=(True, "")):
    store = store or ChannelStore(None, TEST_CHANNELS, test_mode=True)
    return ChannelManager(loop, "PC", store, FakeSource, test_mode=True, app_capture=app_capture)


# ---- validation

def test_validate_name():
    assert validate_name("  Kitchen   radio ") == "Kitchen radio"
    for bad in ["", "   ", "x" * 41, 5, None]:
        with pytest.raises(ValueError):
            validate_name(bad)


def test_validate_source():
    assert validate_source({"kind": "everything", "extra": 1}) == {"kind": "everything"}
    assert validate_source({"kind": "app", "exe": "Spotify.EXE"}) == {"kind": "app", "exe": "spotify.exe"}
    for bad in [{"kind": "app", "exe": "../x.exe"}, {"kind": "app", "exe": "notes.txt"}, {"kind": "app"},
                {"kind": "nope"}, "everything", {"kind": "tone", "freq": 440}]:
        with pytest.raises(ValueError):
            validate_source(bad)
    assert validate_source({"kind": "tone", "freq": 440}, test_mode=True) == {"kind": "tone", "freq": 440}
    for bad_freq in [10, 9000, "440", True]:
        with pytest.raises(ValueError):
            validate_source({"kind": "tone", "freq": bad_freq}, test_mode=True)


def test_slugify():
    assert slugify("Kitchen Radio!", set()) == "kitchen-radio"
    assert slugify("Kitchen", {"kitchen"}) == "kitchen-2"
    assert slugify("Kitchen", {"kitchen", "kitchen-2"}) == "kitchen-3"
    assert slugify("!!!", set()) == "channel"


# ---- store

def test_store_missing_file_gives_defaults(tmp_path):
    assert ChannelStore(str(tmp_path / "c.json"), DEFAULT_CHANNELS).load() == DEFAULT_CHANNELS


def test_store_roundtrip_creates_folder(tmp_path):
    store = ChannelStore(str(tmp_path / "sub" / "c.json"), DEFAULT_CHANNELS)
    channels = [{"id": "k", "name": "K", "source": {"kind": "app", "exe": "vlc.exe"}}]
    store.save(channels)
    assert store.load() == channels


def test_store_corrupt_file_gives_defaults(tmp_path):
    path = tmp_path / "c.json"
    path.write_text("{nope", encoding="utf-8")
    assert ChannelStore(str(path), DEFAULT_CHANNELS).load() == DEFAULT_CHANNELS


def test_store_skips_invalid_entries(tmp_path):
    path = tmp_path / "c.json"
    good = {"id": "k", "name": "K", "source": {"kind": "everything"}}
    path.write_text(json.dumps([good, {"id": "Bad Id", "name": "X", "source": {"kind": "everything"}},
                                {"id": "t", "name": "T", "source": {"kind": "tone", "freq": 440}},
                                {"id": "k", "name": "Dup", "source": {"kind": "everything"}}]), encoding="utf-8")
    assert ChannelStore(str(path), DEFAULT_CHANNELS).load() == [good]


def test_store_without_path_returns_fresh_copies():
    store = ChannelStore(None, TEST_CHANNELS, test_mode=True)
    first = store.load()
    first[0]["name"] = "changed"
    assert store.load() == TEST_CHANNELS


# ---- manager

def test_source_runs_only_while_someone_listens(loop):
    m = make_manager(loop)
    ch = m.resolve("tone-440")
    a, b = make_listener("1"), make_listener("2")
    m.join(ch, a)
    assert ch.worker.running and ch.worker.starts == 1
    m.join(ch, b)
    assert ch.worker.starts == 1
    m.leave(ch, a)
    assert ch.worker.running
    m.leave(ch, b)
    assert not ch.worker.running and ch.worker.stops == 1
    assert m.status(ch) == "Idle"


def test_join_sends_the_channel_list(loop):
    m = make_manager(loop)
    listener = make_listener("1")
    m.join(m.resolve("tone-440"), listener)
    sent = [json.loads(x) for x in drain(listener) if isinstance(x, str)]
    assert [m for m in sent if m["type"] == "channels"][0] == {"type": "channels", "channels": [
        {"id": "tone-440", "name": "Tone 440 Hz"}, {"id": "tone-660", "name": "Tone 660 Hz"}]}


def test_resolve_falls_back_to_first_channel(loop):
    m = make_manager(loop)
    assert m.resolve("nope").id == "tone-440"
    assert m.resolve("").id == "tone-440"
    with pytest.raises(UnknownChannel):
        m.get("nope")


def test_create_saves_and_broadcasts(loop, tmp_path):
    path = tmp_path / "c.json"
    m = make_manager(loop, ChannelStore(str(path), DEFAULT_CHANNELS, test_mode=True))
    listener = make_listener("1")
    m.join(m.resolve(""), listener)
    drain(listener)
    d = m.create("Kitchen", {"kind": "tone", "freq": 880})
    assert d == {"id": "kitchen", "name": "Kitchen", "source": {"kind": "tone", "freq": 880},
                 "status": "Idle", "side": False, "listeners": [], "delay": 120}
    assert [c["id"] for c in json.loads(path.read_text(encoding="utf-8"))] == ["everything", "kitchen"]
    assert [c["id"] for c in json.loads(drain(listener)[-1])["channels"]] == ["everything", "kitchen"]


def test_create_rejects_bad_input(loop):
    m = make_manager(loop)
    with pytest.raises(ValueError):
        m.create("", {"kind": "everything"})
    with pytest.raises(ValueError):
        m.create("X", {"kind": "app", "exe": "bad"})


def test_update_renames_and_swaps_source(loop):
    m = make_manager(loop)
    ch = m.resolve("tone-440")
    m.join(ch, make_listener("1"))
    old = ch.worker
    d = m.update("tone-440", name="Den", source={"kind": "tone", "freq": 990})
    assert d["name"] == "Den" and ch.hub.channel_name == "Den"
    assert not old.running
    assert ch.worker is not old and ch.worker.running and ch.worker.source == {"kind": "tone", "freq": 990}
    with pytest.raises(UnknownChannel):
        m.update("nope", name="X")


def test_delete_closes_listeners_and_keeps_last_channel():
    async def go():
        m = make_manager(asyncio.get_running_loop())
        ch = m.resolve("tone-660")
        listener = make_listener("1")
        m.join(ch, listener)
        m.delete("tone-660")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert closes(listener) == [(4404, b"Channel deleted")]
        assert "tone-660" not in m.channels and not ch.worker.running
        with pytest.raises(ValueError):
            m.delete("tone-440")
    asyncio.run(go())


def test_unavailable_app_channel_never_starts(loop):
    m = make_manager(loop, app_capture=(False, "too old"))
    d = m.create("Spotify", {"kind": "app", "exe": "spotify.exe"})
    ch = m.channels[d["id"]]
    m.join(ch, make_listener("1"))
    assert ch.worker is None
    assert m.status(ch) == "Unavailable: too old"


def test_status_shows_worker_status_while_running(loop):
    m = make_manager(loop)
    ch = m.resolve("tone-440")
    m.join(ch, make_listener("1"))
    assert m.status(ch) == "Fake running"


def test_state_shape(loop):
    s = make_manager(loop).state()
    assert s["pc"] == "PC" and s["testMode"] is True
    assert s["appCapture"] == {"supported": True, "reason": ""}
    assert [c["id"] for c in s["channels"]] == ["tone-440", "tone-660"]


def messages(listener, kind):
    out = []
    for item in drain(listener):
        if isinstance(item, str):
            data = json.loads(item)
            if data["type"] == kind:
                out.append(data)
    return out


def test_join_sends_sync_and_role(loop):
    m = make_manager(loop)
    a = make_listener("1")
    m.join(m.resolve(""), a)
    items = [json.loads(x) for x in drain(a) if isinstance(x, str)]
    assert {"type": "sync", "delay": 120} in items
    assert {"type": "role", "role": "both", "pref": "auto"} in items


def test_pair_roles_follow_joins_and_leaves(loop):
    m = make_manager(loop)
    ch = m.resolve("")
    a, b, c = make_listener("1"), make_listener("2"), make_listener("3")
    m.join(ch, a)
    m.join(ch, b)
    assert (a.role, b.role) == ("left", "right")
    assert messages(a, "role")[-1]["role"] == "left"
    m.join(ch, c)
    assert (a.role, b.role, c.role) == ("both", "both", "both")
    m.leave(ch, c)
    assert (a.role, b.role) == ("left", "right")
    m.leave(ch, a)
    assert b.role == "both"
    assert [d["listeners"] for d in m.state()["channels"] if d["id"] == ch.id] == [[{"id": b.id, "ip": "2", "device": "", "name": None, "role": "both",
                                                                                  "volume": 1.0, "muted": False}]]


def test_prefs_share_the_largest_delay_and_override_roles(loop):
    m = make_manager(loop)
    ch = m.resolve("")
    a, b = make_listener("1"), make_listener("2")
    m.join(ch, a)
    m.join(ch, b)
    drain(a)
    drain(b)
    m.update_prefs(ch, a, delay=300)
    assert ch.delay == 300
    assert messages(b, "sync") == [{"type": "sync", "delay": 300}]
    m.update_prefs(ch, b, role="both")
    assert (a.role, b.role) == ("both", "both")
    m.update_prefs(ch, a, delay=50)
    assert ch.delay == 50


def test_bad_prefs_are_ignored(loop):
    m = make_manager(loop)
    ch = m.resolve("")
    a = make_listener("1")
    m.join(ch, a)
    m.update_prefs(ch, a, delay=10000, role="up")
    m.update_prefs(ch, a, delay=True, role=["left"])
    assert (a.delay_pref, a.role_pref, ch.delay) == (None, "auto", 120)
    m.update_prefs(ch, make_listener("stranger"), delay=300)   # not on this channel: ignored
    assert ch.delay == 120
