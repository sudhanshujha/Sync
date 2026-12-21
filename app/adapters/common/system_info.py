"""SystemInfoSource: this device's hardware and free resources, as "info" frames.

Wraps psutil and the OS's own way of naming the CPU. Sends a snapshot on start and then every
`interval` seconds, so a devices page can show live free memory and disk space.
"""

import importlib.util
import logging
import os
import platform
import socket
import subprocess
import sys
import time

from ...media.types import INFO, Frame, MediaFormat
from ..base import ThreadedSource

log = logging.getLogger("wavelength")

INFO_FORMAT = MediaFormat(INFO, "json", {"schema": "system/1"})


def cpu_name() -> str:
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True,
                                 text=True, timeout=3).stdout.strip()
            if out:
                return out
        elif sys.platform == "win32":
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        elif os.path.exists("/proc/cpuinfo"):
            with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.lower().startswith("model name"):
                        return line.split(":", 1)[1].strip()
    except Exception as e:
        log.debug("Couldn't read the CPU name: %s", e)
    return platform.processor() or platform.machine() or "Unknown CPU"


def os_name() -> str:
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}".strip()
    if sys.platform == "win32":
        release, version = platform.release(), platform.version()
        build = version.split(".")[-1] if version else ""
        if release == "10" and build.isdigit() and int(build) >= 22000:
            release = "11"          # Windows 11 still reports release "10"
        return f"Windows {release} (build {build})" if build else f"Windows {release}"
    return f"{platform.system()} {platform.release()}".strip()


def _disks(psutil):
    disks, seen = [], set()
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in part.opts or not part.fstype:
            continue
        # macOS shows the same APFS container several times (/, /System/Volumes/Data, ...): keep the first.
        if sys.platform == "darwin" and part.mountpoint != "/" and not part.mountpoint.startswith("/Volumes/"):
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except (PermissionError, OSError):
            continue
        key = (usage.total, part.device)
        if key in seen:
            continue
        seen.add(key)
        disks.append({"mount": part.mountpoint, "total": usage.total, "free": usage.free})
    return disks


def snapshot() -> dict:
    """One reading of this device. Sizes are in bytes."""
    import psutil

    mem = psutil.virtual_memory()
    info = {
        "name": socket.gethostname().split(".")[0],
        "os": os_name(),
        "cpu": {"name": cpu_name(), "cores": psutil.cpu_count(logical=False) or 0,
                "threads": psutil.cpu_count(logical=True) or 0, "load": psutil.cpu_percent(interval=None)},
        "memory": {"total": mem.total, "available": mem.available},
        "disks": _disks(psutil),
        "battery": None,
        "uptime": int(time.time() - psutil.boot_time()),
    }
    try:
        bat = psutil.sensors_battery()
    except Exception:
        bat = None
    if bat is not None:
        info["battery"] = {"percent": round(bat.percent), "plugged": bool(bat.power_plugged)}
    return info


def probe() -> tuple[bool, str]:
    if importlib.util.find_spec("psutil") is None:
        return False, "the psutil package isn't installed"
    return True, ""


class SystemInfoSource(ThreadedSource):
    name = "system-info"

    def __init__(self, interval=5.0, read=snapshot):
        super().__init__()
        self.interval = interval
        self._read = read

    def run(self, stop):
        self.open_format(INFO_FORMAT)
        self.status = "Reading this device"
        while not stop.is_set():
            try:
                self.write(stop, Frame(INFO, self._read(), meta={"at": time.time()}))
            except Exception as e:
                self.status = f"Error: {e}"
                log.warning("Couldn't read system info: %s", e)
            stop.wait(self.interval)
