"""The web gateway: pages, security checks, the /mesh socket, the legacy /ws socket and service routes."""

import asyncio
import logging
import os
import sys

from aiohttp import WSCloseCode, WSMsgType, web

from .. import __version__
from ..adapters.transport.websocket import WebSocketTransport
from .door import device_label
from .http import allowed_hosts, host_name, is_local, local_only, same_origin
from .peer import LEGACY_STREAM, Peer
from .trust import GUEST, LOCAL

log = logging.getLogger("wavelength")

SERVICES = web.AppKey("services", object)
NODE = web.AppKey("node", dict)
LISTEN_URLS = web.AppKey("listen_urls", list)
SOCKETS = web.AppKey("sockets", set)
ALLOWED_HOSTS = web.AppKey("allowed_hosts", frozenset)

MAX_MESSAGE = 4 * 1024 * 1024     # biggest frame a peer may send us


def web_dir():
    """Folder holding the web pages, also when bundled by PyInstaller or the Android app (WAVELENGTH_WEB)."""
    if os.environ.get("WAVELENGTH_WEB"):
        return os.environ["WAVELENGTH_WEB"]
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    return os.path.join(base, "web")


@web.middleware
async def check_host(request, handler):
    """Refuse requests whose Host isn't one of ours, so a page on another site can't rebind its name to us."""
    if host_name(request.host) not in request.app[ALLOWED_HOSTS]:
        raise web.HTTPMisdirectedRequest(text="Unknown host name.")
    return await handler(request)


def _page(name):
    return web.FileResponse(os.path.join(web_dir(), name), headers={"Cache-Control": "no-store"})


async def handle_index(request):
    return _page("index.html")


async def handle_knock_tone(request):
    return _page("knock-tone.js")


async def handle_room_sync(request):
    return _page("room-sync.js")


async def handle_host(request):
    return _page("host.html")


@local_only
async def handle_control(request):
    return _page("control.html")


@local_only
async def api_state(request):
    state = {}
    for service in request.app[SERVICES]:
        state.update(await service.state())
    state["listenUrls"] = request.app[LISTEN_URLS]
    state["node"] = request.app[NODE]
    return web.json_response(state)


def trust_for(request):
    pairing = request.app[SERVICES].get("pairing")
    if pairing is not None:
        return pairing.trust_for(request)
    return LOCAL if is_local(request) else GUEST


async def _serve(request, legacy):
    if not same_origin(request):     # a page on another site must not be able to connect
        raise web.HTTPForbidden(text="Cross-site connection refused.")
    door = request.app[SERVICES].get("door")
    if door is not None and not door.admits(request):
        raise web.HTTPForbidden(text="Knock first: the host lets guests in.")
    ws = web.WebSocketResponse(heartbeat=10, max_msg_size=MAX_MESSAGE)
    await ws.prepare(request)
    if door is not None:
        door.track(request, ws)
    transport = WebSocketTransport(ws)
    peer = Peer(transport, request.remote, trust_for(request), request.app[SERVICES], legacy=legacy)
    peer.device = device_label(request.headers.get("User-Agent"))
    pairing = request.app[SERVICES].get("pairing")
    paired = pairing.device_for(request) if pairing is not None else None
    if paired is not None:
        peer.name = paired.name
    request.app[SOCKETS].add(ws)
    sender = asyncio.create_task(transport.run())
    try:
        if legacy:
            try:
                peer.open_stream(LEGACY_STREAM, "audio", {"channel": request.query.get("channel", "")})
            except ValueError as e:
                await ws.close(code=WSCloseCode.POLICY_VIOLATION, message=str(e).encode()[:120])
                return ws
        else:
            peer.hello(request.app[NODE])
            log.info("Peer connected: %s", peer.ip)
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                peer.on_text(msg.data)
            elif msg.type == WSMsgType.BINARY:
                peer.on_binary(msg.data)
            elif msg.type == WSMsgType.ERROR:
                break
    finally:
        sender.cancel()
        peer.close_all()
        request.app[SOCKETS].discard(ws)
        if door is not None:
            door.untrack(ws)
        if not legacy:
            log.info("Peer disconnected: %s", peer.ip)
    return ws


async def handle_ws(request):
    """Wavelength 1.0's audio socket: one audio stream, kept so existing pages and links keep working."""
    return await _serve(request, legacy=True)


async def handle_mesh(request):
    return await _serve(request, legacy=False)


async def close_sockets(app):
    for ws in list(app[SOCKETS]):
        await ws.close(code=WSCloseCode.GOING_AWAY, message=b"Server shutting down")


def create_app(services, node=None, listen_urls=(), extra_hosts=()):
    """services: a ServiceRegistry. node: {"name": ...} about this device.
    extra_hosts: more names the server may be reached by, such as the PC's own hostname."""
    app = web.Application(middlewares=[check_host])
    app[SERVICES] = services
    app[NODE] = {"version": __version__, **(node or {})}
    app[LISTEN_URLS] = list(listen_urls)
    app[ALLOWED_HOSTS] = allowed_hosts(listen_urls, extra_hosts)
    app[SOCKETS] = set()
    app.router.add_get("/", handle_index)
    app.router.add_get("/knock-tone.js", handle_knock_tone)
    app.router.add_get("/room-sync.js", handle_room_sync)
    app.router.add_get("/host", handle_host)
    app.router.add_get("/control", handle_control)
    app.router.add_get("/ws", handle_ws)
    app.router.add_get("/mesh", handle_mesh)
    app.router.add_get("/api/state", api_state)
    for service in services:
        for method, path, handler in service.routes():
            app.router.add_route(method, path, handler)
    app.on_shutdown.append(close_sockets)
    return app
