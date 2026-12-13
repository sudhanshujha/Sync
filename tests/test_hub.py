import asyncio
import json
import struct
import threading

from app.hub import QUEUE_CHUNKS, Hub, Listener


def drain(listener):
    q = listener.queue
    return [q.get_nowait() for _ in range(q.qsize())]


def test_full_queue_drops_oldest_audio():
    async def go():
        listener = Listener(None, "1.2.3.4")
        for i in range(40):
            listener.push_audio(bytes([i]))
        items = drain(listener)
        assert len(items) == QUEUE_CHUNKS
        assert items[0] == bytes([15]) and items[-1] == bytes([39])
    asyncio.run(go())


def test_text_and_format_survive_a_full_queue():
    async def go():
        listener = Listener(None, "x")
        listener.push_text("channels")
        listener.push_format("FMT")
        for i in range(40):
            listener.push_audio(bytes([i]))
        items = drain(listener)
        assert items[:2] == ["channels", "FMT"]
        assert len(items) == QUEUE_CHUNKS and items[-1] == bytes([39])
    asyncio.run(go())


def test_push_format_drops_queued_audio_but_keeps_text():
    async def go():
        listener = Listener(None, "x")
        listener.push_audio(b"a")
        listener.push_text("t")
        listener.push_audio(b"b")
        listener.push_format("F")
        assert drain(listener) == ["t", "F"]
    asyncio.run(go())


def test_format_message_includes_channel_and_is_sent_once():
    async def go():
        hub = Hub(asyncio.get_running_loop(), "PC", "kitchen", "Kitchen")
        listener = Listener(None, "x")
        hub.add(listener)
        hub._on_format(44100, 2)
        hub._on_audio(b"ab")
        items = drain(listener)
        assert json.loads(items[0]) == {"type": "format", "rate": 44100, "channels": 2, "name": "PC",
                                        "channel": {"id": "kitchen", "name": "Kitchen"}}
        assert items[1] == b"ab"
        hub._on_format(44100, 2)          # unchanged: nothing new is sent
        assert drain(listener) == []
    asyncio.run(go())


def test_new_listener_gets_current_format_and_rename_applies():
    async def go():
        hub = Hub(asyncio.get_running_loop(), "PC", "kitchen", "Kitchen")
        hub._on_format(48000, 2)
        hub.rename("Den")
        listener = Listener(None, "x")
        hub.add(listener)
        assert json.loads(drain(listener)[0])["channel"] == {"id": "kitchen", "name": "Den"}
    asyncio.run(go())


def test_reset_format_forgets_the_format():
    async def go():
        hub = Hub(asyncio.get_running_loop(), "PC", "k", "K")
        hub._on_format(48000, 2)
        hub.reset_format()
        assert hub.format is None and hub.format_text is None
    asyncio.run(go())


def test_publish_from_another_thread_reaches_listener_with_header():
    async def go():
        hub = Hub(asyncio.get_running_loop(), "PC", "k", "K")
        listener = Listener(None, "x")
        hub.add(listener)
        t = threading.Thread(target=lambda: (hub.publish_format(48000), hub.publish_audio(b"zz", 1234.5)))
        t.start()
        t.join()
        await asyncio.sleep(0.05)
        items = drain(listener)
        assert json.loads(items[0])["rate"] == 48000
        assert items[1] == struct.pack("<d", 1234.5) + b"zz"
    asyncio.run(go())


def test_send_text_and_close_all():
    async def go():
        closed = []

        class FakeWS:
            async def close(self, code, message=b""):
                closed.append((code, message))

        hub = Hub(asyncio.get_running_loop(), "PC", "k", "K")
        a, b = Listener(FakeWS(), "1"), Listener(FakeWS(), "2")
        hub.add(a)
        hub.add(b)
        hub.send_text("hello")
        assert drain(a) == ["hello"] and drain(b) == ["hello"]
        hub.close_all(4404, b"gone")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert closed == [(4404, b"gone"), (4404, b"gone")]
    asyncio.run(go())


def test_pongs_survive_a_full_queue_and_format_changes():
    async def go():
        listener = Listener(None, "x")
        listener.push_pong(1.0, 2.0)
        for i in range(40):
            listener.push_audio(bytes([i]))
        listener.push_format("F")
        assert drain(listener) == [("pong", 1.0, 2.0), "F"]
    asyncio.run(go())


def test_listeners_remember_join_order_and_defaults():
    async def go():
        a, b = Listener(None, "1"), Listener(None, "2")
        assert a.joined < b.joined
        assert (a.delay_pref, a.role_pref, a.role) == (None, "auto", None)
    asyncio.run(go())
