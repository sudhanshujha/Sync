"""Web server: listener page, control page, JSON API and the audio WebSocket."""

import asyncio
import functools
import ipaddress
import json
import logging
import os
import re
import sys
from urllib.parse import urlsplit

from aiohttp import WSCloseCode, WSMsgType, web

from .audioutil import server_now_ms
from .channels import UnknownChannel
from .hub import Listener

log = logging.getLogger("wavelength")

MANAGER = web.AppKey("manager", object)
SPEAKER = web.AppKey("speaker", object)
LIST_SOURCES = web.AppKey("list_sources", object)
LISTEN_URLS = web.AppKey("listen_urls", list)
SOCKETS = web.AppKey("sockets", set)
ALLOWED_HOSTS = web.AppKey("allowed_hosts", frozenset)


def web_dir():
    """Folder holding the web pages, also when bundled by PyInstaller."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "web")


def is_local(request) -> bool:
    try:
        addr = ipaddress.ip_address(request.remote)
    except (TypeError, ValueError):
        return False
    mapped = getattr(addr, "ipv4_mapped", None)
    return (mapped or addr).is_loopback


def host_name(host) -> str:
    """The name part of a Host header ('192.168.1.5:8765' -> '192.168.1.5', '[::1]:80' -> '::1'), lowercased."""
    try:
        return urlsplit("//" + (host or "")).hostname or ""
    except ValueError:
        return ""


def local_name(hostname) -> str:
    """The name other devices can reach this PC by over mDNS, e.g. "BHOOMI-LAPTOP" -> "bhoomi-laptop.local".

    Empty if the PC's name can't be used in an address (spaces, accents and so on).
    """
    label = (hostname or "").split(".")[0].lower()
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label):
        return ""
    return label + ".local"


def allowed_hosts(listen_urls=(), extra=()):
    """Names this server answers to. Anything else is a DNS-rebinding attempt or a misdirected request."""
    names = {"localhost", "127.0.0.1", "::1"}
    names.update(host_name(urlsplit(u).netloc) for u in listen_urls)
    names.update(n.lower() for n in extra if n)
    names.discard("")
    return frozenset(names)


def same_origin(request) -> bool:
    """True when the request carries no Origin (not from a browser page) or one matching the Host it was sent to."""
    origin = request.headers.get("Origin")
    if origin is None:
        return True
    try:
        return urlsplit(origin).netloc.lower() == request.host.lower()
    except ValueError:
        return False


@web.middleware
async def check_host(request, handler):
    """Refuse requests whose Host isn't one of ours, so a page on another site can't rebind its name to us."""
    if host_name(request.host) not in request.app[ALLOWED_HOSTS]:
        raise web.HTTPMisdirectedRequest(text="Unknown host name.")
    return await handler(request)


def local_only(handler):
    """Only the PC itself may use the control page and API. Changing requests must be JSON from the same origin."""
    @functools.wraps(handler)
    async def wrapper(request):
        if not is_local(request):
            raise web.HTTPForbidden(text="The control page only works on the PC that runs Wavelength.")
        if request.method != "GET":
            if not same_origin(request):
                raise web.HTTPForbidden(text="Cross-site request refused.")
            if request.method in ("POST", "PATCH") and request.content_type != "application/json":
                raise web.HTTPUnsupportedMediaType(text="Send JSON with Content-Type: application/json.")
        try:
            return await handler(request)
        except UnknownChannel:
            return web.json_response({"error": "No such channel"}, status=404)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
    return wrapper


async def read_json(request):
    try:
        data = await request.json()
    except ValueError:
        raise ValueError("The request body must be JSON")
    if not isinstance(data, dict):
        raise ValueError("The request body must be a JSON object")
    return data


def _page(name):
    return web.FileResponse(os.path.join(web_dir(), name), headers={"Cache-Control": "no-store"})


async def handle_index(request):
    return _page("index.html")


@local_only
async def handle_control(request):
    return _page("control.html")


async def api_channels(request):
    return web.json_response(request.app[MANAGER].public_list())


@local_only
async def api_state(request):
    state = request.app[MANAGER].state()
    speaker = request.app[SPEAKER]
    state["silenced"] = None if speaker is None else await asyncio.to_thread(speaker.is_muted)
    state["listenUrls"] = request.app[LISTEN_URLS]
    return web.json_response(state)


@local_only
async def api_apps(request):
    try:
        sources = await asyncio.to_thread(request.app[LIST_SOURCES])
    except Exception as e:
        log.warning("Couldn't list apps: %s", e)
        sources = []
    return web.json_response(sources)


@local_only
async def api_create(request):
    data = await read_json(request)
    created = request.app[MANAGER].create(data.get("name"), data.get("source"))
    return web.json_response(created, status=201)


@local_only
async def api_update(request):
    data = await read_json(request)
    updated = request.app[MANAGER].update(request.match_info["id"], name=data.get("name"),
                                            source=data.get("source"))
    return web.json_response(updated)


@local_only
async def api_delete(request):
    request.app[MANAGER].delete(request.match_info["id"])
    return web.json_response({"ok": True})


@local_only
async def api_silence(request):
    data = await read_json(request)
    on = data.get("on")
    if not isinstance(on, bool):
        raise ValueError('"on" must be true or false')
    speaker = request.app[SPEAKER]
    if speaker is None:
        return web.json_response({"error": "Silencing the speakers isn't available here"}, status=409)
    await asyncio.to_thread(speaker.set, on)
    return web.json_response({"silenced": await asyncio.to_thread(speaker.is_muted)})


def handle_client_message(manager, channel, listener, text):
    """Messages from a browser: clock-sync pings and its preferences. Anything malformed is ignored."""
    t1 = server_now_ms()
    try:
        data = json.loads(text)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    kind = data.get("type")
    if kind == "ping":
        t0 = data.get("t0")
        if isinstance(t0, (int, float)) and not isinstance(t0, bool):
            listener.push_pong(t0, t1)
    elif kind == "prefs":
        manager.update_prefs(channel, listener, delay=data.get("delay"), role=data.get("role"))


async def handle_ws(request):
    if not same_origin(request):     # a page on another site must not be able to listen in
        raise web.HTTPForbidden(text="Cross-site connection refused.")
    manager = request.app[MANAGER]
    channel = manager.resolve(request.query.get("channel", ""))
    ws = web.WebSocketResponse(heartbeat=10)
    await ws.prepare(request)
    listener = Listener(ws, request.remote)
    request.app[SOCKETS].add(ws)
    manager.join(channel, listener)
    log.info("Listener connected: %s -> %s (%d listening)", listener.ip, channel.name, len(channel.hub.listeners))

    async def sender():
        try:
            while True:
                item = await listener.queue.get()
                if isinstance(item, bytes):
                    await ws.send_bytes(item)
                elif isinstance(item, str):
                    await ws.send_str(item)
                else:                       # ("pong", t0, t1): stamp t2 at the moment it goes out
                    _, t0, t1 = item
                    await ws.send_str(json.dumps({"type": "pong", "t0": t0, "t1": t1, "t2": server_now_ms()}))
        except asyncio.CancelledError:
            raise
        except Exception:               # client went away mid-send
            await ws.close()

    task = asyncio.create_task(sender())
    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                handle_client_message(manager, channel, listener, msg.data)
            elif msg.type == WSMsgType.ERROR:
                break
    finally:
        task.cancel()
        manager.leave(channel, listener)
        request.app[SOCKETS].discard(ws)
        log.info("Listener disconnected: %s (%s, %d listening)", listener.ip, channel.name,
                 len(channel.hub.listeners))
    return ws


async def close_sockets(app):
    for ws in list(app[SOCKETS]):
        await ws.close(code=WSCloseCode.GOING_AWAY, message=b"Server shutting down")


def create_app(manager, speaker=None, list_sources=None, listen_urls=(), extra_hosts=()):
    """extra_hosts: more names the server may be reached by, such as the PC's own hostname."""
    app = web.Application(middlewares=[check_host])
    app[MANAGER] = manager
    app[SPEAKER] = speaker
    app[LIST_SOURCES] = list_sources or (lambda: [])
    app[LISTEN_URLS] = list(listen_urls)
    app[ALLOWED_HOSTS] = allowed_hosts(listen_urls, extra_hosts)
    app[SOCKETS] = set()
    app.router.add_get("/", handle_index)
    app.router.add_get("/control", handle_control)
    app.router.add_get("/ws", handle_ws)
    app.router.add_get("/api/channels", api_channels)
    app.router.add_get("/api/state", api_state)
    app.router.add_get("/api/apps", api_apps)
    app.router.add_post("/api/channels", api_create)
    app.router.add_patch("/api/channels/{id}", api_update)
    app.router.add_delete("/api/channels/{id}", api_delete)
    app.router.add_post("/api/silence", api_silence)
    app.on_shutdown.append(close_sockets)
    return app
