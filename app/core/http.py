"""HTTP helpers shared by the gateway and by services' own routes."""

import functools
import ipaddress
import re
from urllib.parse import urlsplit

from aiohttp import web


class NotFound(LookupError):
    """Raise from a route to answer 404 with this message."""


def is_local(request) -> bool:
    try:
        addr = ipaddress.ip_address(request.remote)
    except (TypeError, ValueError):
        return False
    mapped = getattr(addr, "ipv4_mapped", None)
    return (mapped or addr).is_loopback


def host_name(host) -> str:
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
    names = {"localhost", "127.0.0.1", "::1"}
    names.update(host_name(urlsplit(u).netloc) for u in listen_urls)
    names.update(n.lower() for n in extra if n)
    names.discard("")
    return frozenset(names)


def same_origin(request) -> bool:
    """Browsers always send Origin on WebSockets and cross-site requests. No Origin means a non-browser
    client, which a web page can't impersonate."""
    origin = request.headers.get("Origin")
    if origin is None:
        return True
    try:
        return urlsplit(origin).netloc.lower() == request.host.lower()
    except ValueError:
        return False


async def read_json(request):
    try:
        data = await request.json()
    except ValueError:
        raise ValueError("The request body must be JSON")
    if not isinstance(data, dict):
        raise ValueError("The request body must be a JSON object")
    return data


def guarded(allowed, refused="The control page only works on the PC that runs Wavelength."):
    """A route decorator: `allowed(handler args)` says who may use it. Changing requests must be JSON from the same
    origin. In the handler, NotFound answers 404 and ValueError answers 400, each with its message."""
    def decorate(handler):
        @functools.wraps(handler)
        async def wrapper(*args):               # (request) for functions, (self, request) for methods
            request = args[-1]
            if not allowed(*args):
                raise web.HTTPForbidden(text=refused)
            if request.method != "GET":
                if not same_origin(request):
                    raise web.HTTPForbidden(text="Cross-site request refused.")
                if request.method in ("POST", "PATCH") and request.content_type != "application/json":
                    raise web.HTTPUnsupportedMediaType(text="Send JSON with Content-Type: application/json.")
            try:
                return await handler(*args)
            except NotFound as e:
                return web.json_response({"error": str(e.args[0]) if e.args else "Not found"}, status=404)
            except ValueError as e:
                return web.json_response({"error": str(e)}, status=400)
        return wrapper
    return decorate


def local_only(handler):
    """Only the PC itself may use the control page and API."""
    return guarded(lambda *args: is_local(args[-1]))(handler)
