#!/usr/bin/env python3
"""Wavelength: stream this PC's sound to any browser on the same network.

Run it, then open http://<this-pc-name>.local:8765 (or http://<this-pc-ip>:8765) on a phone, tablet, Mac or PC and tap "Listen".
Set up channels at http://localhost:8765/control on this PC.
"""

import sys

sys.coinit_flags = 0  # COM multithreaded apartment; must be set before anything imports comtypes

import argparse
import asyncio
import atexit
import logging
import os
import shutil
import socket
import threading

from aiohttp import web

from app import __version__
from app.adapters.catalog import audio_source_factory, build_registry
from app.adapters.common.tone import tone_presets
from app.core.door import Door
from app.core.gateway import create_app
from app.core.http import local_name
from app.core.pairing import Pairing
from app.core.services import ServiceRegistry
from app.services.audio.channels import DEFAULT_CHANNELS, TEST_CHANNELS, ChannelManager, ChannelStore
from app.services.audio.service import AudioService
from app.services.files.service import FilesService
from app.services.audio.aux import AuxService
from app.services.requests.service import RequestsService
from app.services.chat.service import ChatService
from app.services.watch.service import WatchService
from app.services.remote.service import RecordingInput, RemoteService
from app.services.system.service import SystemService

DEFAULT_PORT = 8765

log = logging.getLogger("wavelength")
STOP = threading.Event()        # set to stop run() from another thread (the Android app's Stop button)


def data_path(name):
    return os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Wavelength", name)


def config_path():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    path = os.path.join(base, "Wavelength", "channels.json")
    old = os.path.join(base, "AnySpeaker", "channels.json")     # this app's name before 1.0
    if not os.path.exists(path) and os.path.exists(old):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            shutil.copyfile(old, path)
        except OSError as e:
            log.warning("Couldn't carry over the old channel list: %s", e)
            return old
    return path


def lan_ips():
    ips = []
    try:
        # Connecting a UDP socket sends nothing; it just picks the outgoing interface.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ips.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.append(info[4][0])
    except OSError:
        pass
    seen = []
    for ip in ips:
        if not ip.startswith("127.") and ip not in seen:
            seen.append(ip)
    return seen or ["127.0.0.1"]


def print_banner(port, test_tone, urls, name_url=""):
    print()
    print(f"  Wavelength {__version__} is running" +("  (TEST TONE)" if test_tone else ""))
    print()
    print("  On your phone, tablet or other computer (same Wi-Fi), open:")
    if name_url:
        print(f"      {name_url}")
        print()
        print("  If that doesn't open (some Android phones), use:")
    for i, url in enumerate(urls):
        print(f"      {url}" + ("   <- main" if i == 0 and len(urls) > 1 else ""))
    print()
    try:
        import qrcode
        qr = qrcode.QRCode(border=2)
        qr.add_data(urls[0])            # the number address: every phone can open it
        qr.make(fit=True)
        print("  Or scan this with the phone's camera:")
        qr.print_ascii(invert=True)
    except Exception as e:      # e.g. a console that can't show block characters
        log.debug("QR code not shown: %s", e)
    print(f"  On this PC, set up channels and silence the speakers at http://localhost:{port}/control")
    print("  Press Ctrl+C to stop.")
    print(flush=True)


def audio_extras(registry, test):
    """Per-app capture support, the speaker control and the app list. Runs on a thread: the per-app
    check can take a few seconds the first time."""
    app_capture = registry.available("source", "audio", "app")
    if not app_capture[0] and not test:
        log.warning("App channels are unavailable: %s", app_capture[1])
    speaker = None
    if registry.available("output", "audio", "speakers")[0]:
        speaker = registry.create("output", "audio", "speakers")
        atexit.register(speaker.restore)
    if test:
        list_sources = tone_presets
    elif sys.platform == "win32":
        from app.adapters.windows.audio_sessions import list_app_sources
        list_sources = list_app_sources
    else:
        list_sources = lambda: []       # per-app sound is Windows-only for now; "Everything" works on a Mac  # noqa: E731
    return app_capture, speaker, list_sources


async def run(args):
    loop = asyncio.get_running_loop()
    test = args.test_tone
    registry = build_registry(test)
    app_capture, speaker, list_sources = await asyncio.to_thread(audio_extras, registry, test)
    store = ChannelStore(None, TEST_CHANNELS, test_mode=True) if test else ChannelStore(config_path(), DEFAULT_CHANNELS)
    pc_name = getattr(args, "name", None) or socket.gethostname()
    manager = ChannelManager(loop, pc_name, store, audio_source_factory(registry),
                             test_mode=test, app_capture=app_capture)
    pairing = Pairing(None if test else data_path("devices.json"))      # test mode forgets pairings on exit
    door = Door("open" if args.open_door else "ask", home=lambda request: pairing.device_for(request) is not None,
                path=None if test else data_path("party.json"))
    services = ServiceRegistry([AudioService(manager, speaker, list_sources, None if test else data_path("onair.json")), SystemService(loop, registry),
                                door, pairing, (files := FilesService(pairing, args.share_dir, door)),
                                 RequestsService(door, pairing), ChatService(door, pairing),
                                 AuxService(manager, door, pairing, loop=loop),
                                 WatchService(door, pairing, files),
                                 RemoteService(pairing, RecordingInput() if test else "auto")])
    urls = [f"http://{ip}:{args.port}" for ip in lan_ips()]
    mdns = "" if getattr(args, "no_name_url", False) else local_name(socket.gethostname())   # phones don't answer .local
    name_url = f"http://{mdns}:{args.port}" if mdns else ""

    pc = socket.gethostname().lower()
    hosts = {pc, pc.split(".")[0], pc.split(".")[0] + ".local"}    # http://my-pc:8765 and http://my-pc.local:8765
    shown = ([name_url] if name_url else []) + urls                 # the control page lists the name first
    app = create_app(services, {"name": pc_name.split(".")[0]}, shown, hosts)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", args.port).start()
    except OSError as e:
        log.error("Can't listen on port %d (%s). Is Wavelength already running? "
                  "Try another port with --port.", args.port, e)
        await runner.cleanup()
        return 1

    print_banner(args.port, test, urls, name_url)
    try:
        while not STOP.is_set():        # sleep in a loop so Ctrl+C works on Windows
            await asyncio.sleep(0.5)
    finally:
        services.shutdown()
        await runner.cleanup()
    return 0


def main():
    parser = argparse.ArgumentParser(description="Stream this PC's sound to browsers on your network.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"web port (default {DEFAULT_PORT})")
    parser.add_argument("--test-tone", action="store_true",
                        help="stream generated test tones instead of the PC's sound (works on any OS)")
    parser.add_argument("--open-door", action="store_true",
                        help="let anyone on the Wi-Fi listen without knocking (the host can change it on the control page)")
    parser.add_argument("--share-dir", metavar="FOLDER",
                        help="folder paired devices send to and browse (default: Wavelength Shared in your home folder)")
    parser.add_argument("--debug", action="store_true", help="verbose logging")
    parser.add_argument("--version", action="version", version=f"Wavelength {__version__}")
    args = parser.parse_args()

    try:    # the QR code uses block characters; redirected output on Windows defaults to cp1252
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("aiohttp").setLevel(logging.WARNING)

    if not args.test_tone and sys.platform not in ("win32", "darwin"):
        sys.exit("Wavelength captures sound on Windows and macOS.\n"
                 "To try the streaming on this OS, run it with --test-tone.")

    try:
        code = asyncio.run(run(args))
    except KeyboardInterrupt:
        code = 0
        print("\nWavelength stopped.")
    sys.exit(code)


if __name__ == "__main__":
    main()
