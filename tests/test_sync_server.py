import asyncio
import json
import struct

import numpy as np
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from app.channels import TEST_CHANNELS, ChannelManager, ChannelStore
from app.server import create_app
from app.sources import make_source_factory, tone_presets


async def start():
    store = ChannelStore(None, TEST_CHANNELS, test_mode=True)
    manager = ChannelManager(asyncio.get_running_loop(), "PC", store, make_source_factory(True),
                             test_mode=True, app_capture=(False, "test"))
    client = TestClient(TestServer(create_app(manager, None, tone_presets, [])))
    await client.start_server()
    return client, manager


async def stop(client, manager):
    await client.close()
    manager.stop_all()


async def next_message(ws, kind, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        msg = await ws.receive(timeout=max(0.01, end - loop.time()))
        if msg.type == WSMsgType.TEXT:
            data = json.loads(msg.data)
            if data["type"] == kind:
                return data
        elif msg.type != WSMsgType.BINARY:
            raise AssertionError(f"socket closed while waiting for {kind}")


def test_audio_messages_carry_20ms_timestamps():
    async def go():
        client, manager = await start()
        try:
            ws = await client.ws_connect("/ws?channel=tone-440")
            stamps, loop = [], asyncio.get_running_loop()
            end = loop.time() + 1.0
            while loop.time() < end:
                msg = await ws.receive(timeout=3)
                if msg.type == WSMsgType.BINARY:
                    assert len(msg.data) == 8 + 3840
                    stamps.append(struct.unpack("<d", msg.data[:8])[0])
            await ws.close()
            steps = np.diff(stamps)
            assert len(steps) > 30 and np.all(np.abs(steps - 20) < 1)
        finally:
            await stop(client, manager)
    asyncio.run(go())


def test_ping_gets_a_pong_with_server_times():
    async def go():
        client, manager = await start()
        try:
            ws = await client.ws_connect("/ws")
            await ws.send_str(json.dumps({"type": "ping", "t0": 123.5}))
            pong = await next_message(ws, "pong")
            assert pong["t0"] == 123.5 and pong["t1"] <= pong["t2"]
            await ws.send_str("not json")
            await ws.send_str(json.dumps({"type": "ping", "t0": "x"}))
            await ws.send_str(json.dumps({"type": "ping", "t0": 1}))
            assert (await next_message(ws, "pong"))["t0"] == 1      # junk was ignored, socket still open
            await ws.close()
        finally:
            await stop(client, manager)
    asyncio.run(go())


def test_two_listeners_pair_up_and_a_third_breaks_the_pair():
    async def go():
        client, manager = await start()
        try:
            a = await client.ws_connect("/ws")
            assert (await next_message(a, "sync"))["delay"] == 120
            assert (await next_message(a, "role"))["role"] == "both"
            b = await client.ws_connect("/ws")
            assert (await next_message(a, "role"))["role"] == "left"
            assert (await next_message(b, "role"))["role"] == "right"
            c = await client.ws_connect("/ws")
            assert (await next_message(a, "role"))["role"] == "both"
            assert (await next_message(b, "role"))["role"] == "both"
            assert (await next_message(c, "role"))["role"] == "both"
            for ws in (a, b, c):
                await ws.close()
        finally:
            await stop(client, manager)
    asyncio.run(go())


def test_prefs_override_role_and_share_delay():
    async def go():
        client, manager = await start()
        try:
            a = await client.ws_connect("/ws")
            await next_message(a, "role")
            b = await client.ws_connect("/ws")
            assert (await next_message(b, "sync"))["delay"] == 120      # b's initial sync
            assert (await next_message(a, "role"))["role"] == "left"
            await b.send_str(json.dumps({"type": "prefs", "delay": 120, "role": "both"}))
            assert (await next_message(a, "role"))["role"] == "both"
            await a.send_str(json.dumps({"type": "prefs", "delay": 300, "role": "auto"}))
            assert (await next_message(a, "sync"))["delay"] == 300
            assert (await next_message(b, "sync"))["delay"] == 300
            for ws in (a, b):
                await ws.close()
        finally:
            await stop(client, manager)
    asyncio.run(go())
