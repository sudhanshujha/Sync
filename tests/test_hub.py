import asyncio
import json
import struct
import threading

from app.media.types import AUDIO, Frame, pcm_format
from app.services.audio.hub import ChannelHub
from helpers import closes, drain, make_listener


def test_format_message_includes_channel_and_is_sent_once():
    async def go():
        hub = ChannelHub(asyncio.get_running_loop(), "PC", "kitchen", "Kitchen")
        listener = make_listener()
        hub.add(listener)
        hub._on_open(pcm_format(44100, 2))
        hub._on_write(Frame(AUDIO, b"ab", 12.5))
        items = drain(listener)
        assert json.loads(items[0]) == {"type": "format", "rate": 44100, "channels": 2, "name": "PC",
                                        "channel": {"id": "kitchen", "name": "Kitchen"}}
        assert items[1] == struct.pack("<d", 12.5) + b"ab"
        hub._on_open(pcm_format(44100, 2))          # unchanged: nothing new is sent
        assert drain(listener) == []
    asyncio.run(go())


def test_new_listener_gets_current_format_and_rename_applies():
    async def go():
        hub = ChannelHub(asyncio.get_running_loop(), "PC", "kitchen", "Kitchen")
        hub._on_open(pcm_format(48000, 2))
        hub.rename("Den")
        listener = make_listener()
        hub.add(listener)
        assert json.loads(drain(listener)[0])["channel"] == {"id": "kitchen", "name": "Den"}
    asyncio.run(go())


def test_reset_format_forgets_the_format():
    async def go():
        hub = ChannelHub(asyncio.get_running_loop(), "PC", "k", "K")
        hub._on_open(pcm_format(48000, 2))
        hub.reset_format()
        assert hub.format is None
    asyncio.run(go())


def test_frames_from_another_thread_reach_listener_with_header():
    async def go():
        hub = ChannelHub(asyncio.get_running_loop(), "PC", "k", "K")
        listener = make_listener()
        hub.add(listener)
        t = threading.Thread(target=lambda: (hub.open(pcm_format(48000)), hub.write(Frame(AUDIO, b"zz", 1234.5))))
        t.start()
        t.join()
        await asyncio.sleep(0.05)
        items = drain(listener)
        assert json.loads(items[0])["rate"] == 48000
        assert items[1] == struct.pack("<d", 1234.5) + b"zz"
    asyncio.run(go())


def test_send_text_and_close_all():
    async def go():
        hub = ChannelHub(asyncio.get_running_loop(), "PC", "k", "K")
        a, b = make_listener("1"), make_listener("2")
        hub.add(a)
        hub.add(b)
        hub.send_text({"type": "hello"})
        assert drain(a) == ['{"type": "hello"}'] and drain(b) == ['{"type": "hello"}']
        hub.close_all(4404, b"gone")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert closes(a) == [(4404, b"gone")] and closes(b) == [(4404, b"gone")]
    asyncio.run(go())


def test_format_change_drops_queued_audio_but_keeps_text():
    async def go():
        listener = make_listener()
        listener.push_audio(b"a")
        listener.push_text({"type": "t"})
        listener.push_audio(b"b")
        listener.push_format({"type": "F"})
        assert drain(listener) == ['{"type": "t"}', '{"type": "F"}']
    asyncio.run(go())


def test_listeners_remember_join_order_and_defaults():
    a, b = make_listener("1"), make_listener("2")
    assert a.joined < b.joined
    assert (a.delay_pref, a.role_pref, a.role) == (None, "auto", None)
