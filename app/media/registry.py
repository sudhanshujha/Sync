"""AdapterRegistry: which adapters exist on this machine, and a factory for each.

Adapters are keyed by (role, kind, name), for example ("source", "audio", "app"). Each entry knows
whether it works here and, if not, why, in words the UI can show.
"""

import logging
import sys
from dataclasses import dataclass, field
from typing import Callable

log = logging.getLogger("wavelength")

ROLES = ("source", "sink", "output", "transport")


class Unavailable(LookupError):
    """The adapter isn't registered, or doesn't work on this machine. str(e) is the reason."""


@dataclass
class _Entry:
    factory: Callable | None
    label: str
    reason: str = ""                       # empty when available
    probe: Callable | None = None          # () -> (ok, reason); run once, on first use
    probed: bool = field(default=False, repr=False)


class AdapterRegistry:
    def __init__(self, platform: str = sys.platform):
        self.platform = platform
        self._entries: dict[tuple, _Entry] = {}

    def register(self, role, kind, name, factory, *, label="", platforms=None, probe=None):
        """platforms: set of sys.platform values it works on (None = all). probe: an extra check
        that runs once, when someone first asks, e.g. "does this Windows build support per-app capture"."""
        if role not in ROLES:
            raise ValueError(f"unknown adapter role {role!r}")
        reason = ""
        if platforms is not None and self.platform not in platforms:
            reason = f"{label or name} isn't available on this operating system"
        self._entries[(role, kind, name)] = _Entry(factory, label or name, reason, probe, probe is None)

    def register_unavailable(self, role, kind, name, reason, *, label=""):
        self._entries[(role, kind, name)] = _Entry(None, label or name, reason, None, True)

    def available(self, role, kind, name) -> tuple[bool, str]:
        entry = self._entries.get((role, kind, name))
        if entry is None:
            return False, f"no {kind} {role} called {name!r}"
        if not entry.reason and not entry.probed:
            entry.probed = True
            try:
                ok, why = entry.probe()
            except Exception as e:
                ok, why = False, str(e)
            if not ok:
                entry.reason = why or f"{entry.label} doesn't work on this machine"
                log.info("%s unavailable: %s", entry.label, entry.reason)
        return (False, entry.reason) if entry.reason else (True, "")

    def create(self, role, kind, name, *args, **kwargs):
        ok, why = self.available(role, kind, name)
        if not ok:
            raise Unavailable(why)
        return self._entries[(role, kind, name)].factory(*args, **kwargs)

    def names(self, role, kind) -> list:
        return [n for (r, k, n) in self._entries if r == role and k == kind]

    def describe(self) -> list:
        """Everything registered, for the control page and for peers."""
        out = []
        for (role, kind, name) in self._entries:
            ok, why = self.available(role, kind, name)
            out.append({"role": role, "kind": kind, "name": name, "label": self._entries[(role, kind, name)].label,
                        "available": ok, "reason": why})
        return out
