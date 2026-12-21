"""Entry point for the Wavelength Android app (android/), which runs this server inside the app with Chaquopy.

The app calls run() on a background thread once the person has allowed sharing the phone's sound, and stop()
from its Stop button. Everything else (the door, pairing, Photos & files, room sync) is the same server.
"""

import argparse
import asyncio
import logging
import os

import wavelength

log = logging.getLogger("wavelength")


def run(port, data_dir, share_dir, web_dir, name, open_door=False, test_tone=False):
    """Serve until stop(). data_dir keeps channels and paired devices; web_dir holds the pages."""
    os.environ["APPDATA"] = data_dir             # where wavelength.data_path() and config_path() keep files
    os.environ["WAVELENGTH_WEB"] = web_dir
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S", force=True)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)
    wavelength.STOP.clear()
    args = argparse.Namespace(port=int(port), test_tone=bool(test_tone), open_door=bool(open_door),
                              share_dir=share_dir, debug=False, name=name, no_name_url=True)
    log.info("Starting Wavelength on Android as %s, port %d", name, args.port)
    return asyncio.run(wavelength.run(args))


def stop():
    wavelength.STOP.set()


def urls(port):
    """The addresses guests can open, for the app's own screen."""
    return [f"http://{ip}:{int(port)}" for ip in wavelength.lan_ips()]
