"""Channels: named streams of sound, each with its own ChannelHub and source adapter, saved to channels.json.
Keeps each channel's listeners in step: one shared delay, and Left/Right roles for a pair."""

import copy
import json
import logging
import os
import re

from ...core.http import NotFound
from .hub import ChannelHub
from .roles import DEFAULT_DELAY_MS, MAX_DELAY_MS, MIN_DELAY_MS, ROLES, assign_roles, channel_delay

log = logging.getLogger("wavelength")

DEFAULT_CHANNELS = [{"id": "everything", "name": "Everything", "source": {"kind": "everything"}}]
TEST_CHANNELS = [
    {"id": "tone-440", "name": "Tone 440 Hz", "source": {"kind": "tone", "freq": 440}},
    {"id": "tone-660", "name": "Tone 660 Hz", "source": {"kind": "tone", "freq": 660}},
]
MAX_NAME = 40
MAX_VOLUME = 1.5        # 150 %, the most a listener page plays at
DELETED_CODE = 4404

_EXE_RE = re.compile(r"^[\w .()\-]+\.exe$", re.IGNORECASE)
_ID_RE = re.compile(r"^[a-z0-9-]{1,40}$")


class UnknownChannel(NotFound):
    def __init__(self, cid=""):
        super().__init__("No such channel")
        self.cid = cid


def valid_volume(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= MAX_VOLUME


def validate_name(name) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("The channel needs a name")
    name = " ".join(name.split())
    if len(name) > MAX_NAME:
        raise ValueError(f"Channel names can be at most {MAX_NAME} characters")
    return name


def validate_source(source, test_mode=False) -> dict:
    if not isinstance(source, dict):
        raise ValueError("Pick where the channel's sound comes from")
    kind = source.get("kind")
    if kind == "everything":
        return {"kind": "everything"}
    if kind == "app":
        exe = source.get("exe")
        if not isinstance(exe, str) or not _EXE_RE.match(exe):
            raise ValueError("An app source needs a program name like spotify.exe")
        return {"kind": "app", "exe": exe.lower()}
    if kind == "tone" and test_mode:
        freq = source.get("freq")
        if isinstance(freq, bool) or not isinstance(freq, (int, float)) or not 50 <= freq <= 5000:
            raise ValueError("Test tone frequency must be 50-5000 Hz")
        return {"kind": "tone", "freq": freq}
    raise ValueError(f"Unknown sound source: {kind!r}")


def slugify(name: str, taken) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24].strip("-") or "channel"
    slug, n = base, 2
    while slug in taken:
        slug = f"{base}-{n}"
        n += 1
    return slug


def _sync_message(delay):
    return {"type": "sync", "delay": delay}


class ChannelStore:
    """Loads and saves the channel list. path=None keeps everything in memory (test-tone mode)."""

    def __init__(self, path, defaults, test_mode=False):
        self.path = path
        self.defaults = defaults
        self.test_mode = test_mode

    def load(self) -> list:
        if self.path is None:
            return copy.deepcopy(self.defaults)
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
        except FileNotFoundError:
            return copy.deepcopy(self.defaults)
        except (OSError, ValueError) as e:
            log.warning("Ignoring unreadable %s (%s); using the default channel", self.path, e)
            return copy.deepcopy(self.defaults)
        channels, seen = [], set()
        for item in raw if isinstance(raw, list) else []:
            try:
                cid = item["id"]
                if not isinstance(cid, str) or not _ID_RE.match(cid) or cid in seen:
                    raise ValueError("bad or duplicate id")
                channels.append({"id": cid, "name": validate_name(item["name"]),
                                 "source": validate_source(item["source"], self.test_mode)})
                seen.add(cid)
            except (KeyError, TypeError, ValueError) as e:
                log.warning("Skipping invalid channel in %s: %r (%s)", self.path, item, e)
        if not channels:
            log.warning("No usable channels in %s; using the default channel", self.path)
            return copy.deepcopy(self.defaults)
        return channels

    def save(self, channels):
        if self.path is None:
            return
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(channels, f, indent=2)
        os.replace(tmp, self.path)


class Channel:
    def __init__(self, cid, name, source, hub):
        self.id = cid
        self.name = name
        self.source = source
        self.hub = hub
        self.worker = None              # its MediaSource adapter, created on first listen
        self.delay = DEFAULT_DELAY_MS   # shared playback delay of this channel's listeners (ms)
        self.side_owner = None          # a side room a guest made: (key, name, emoji) of its owner; never saved
        self.feed_label = None          # while a guest's phone plays into this channel: whose ("Riya 🎸")

    @property
    def side(self):
        return self.side_owner is not None


class ChannelManager:
    """Owns the channels. A channel's source runs only while the channel has listeners.
    All methods run on the asyncio loop thread.

    make_source(source_config) -> MediaSource: builds the adapter for a channel (see adapters.catalog).
    app_capture: (works, reason) for per-app sources on this machine."""

    def __init__(self, loop, pc_name, store, make_source, test_mode=False, app_capture=(True, "")):
        self.loop = loop
        self.pc_name = pc_name
        self.store = store
        self.make_source = make_source
        self.test_mode = test_mode
        self.app_capture_ok, self.app_capture_reason = app_capture
        self.channels = {}
        self.on_air = True          # the host's computer sends its own sound out (False: "Just me")
        for cfg in store.load():
            self._add(cfg)

    def _add(self, cfg):
        hub = ChannelHub(self.loop, self.pc_name, cfg["id"], cfg["name"])
        hub.gate = type(hub.gate)(self.on_air)
        ch = Channel(cfg["id"], cfg["name"], cfg["source"], hub)
        self.channels[ch.id] = ch
        return ch

    # ---- lookups
    def public_list(self):
        return [{"id": c.id, "name": c.name, **({"side": True, "owner": c.side_owner[1]} if c.side else {})}
                for c in self.channels.values()]

    def main(self):
        """The party's main room: the first of the host's channels."""
        return next(c for c in self.channels.values() if not c.side)

    def resolve(self, cid):
        return self.channels.get(cid) or next(iter(self.channels.values()))

    def get(self, cid):
        ch = self.channels.get(cid)
        if ch is None:
            raise UnknownChannel(cid)
        return ch

    def unavailable_reason(self, ch):
        if ch.source["kind"] == "app" and not self.app_capture_ok:
            return self.app_capture_reason or "per-app capture isn't supported on this PC"
        return None

    def status(self, ch):
        reason = self.unavailable_reason(ch)
        if reason:
            return f"Unavailable: {reason}"
        if ch.feed_label:
            return f"Playing from {ch.feed_label}’s phone"
        worker = ch.worker
        if worker is not None and (worker.running or worker.status.startswith("Error")):
            return worker.status
        return "Idle"

    # ---- listeners
    def join(self, ch, listener):
        ch.hub.add(listener)
        listener.push_text(self._channels_message())
        listener.push_text(_sync_message(ch.delay))
        self._rebalance(ch)
        self._ensure_running(ch)

    def leave(self, ch, listener):
        ch.hub.remove(listener)
        self._rebalance(ch)
        if not ch.hub.listeners and ch.worker is not None:
            ch.worker.stop()

    def update_prefs(self, ch, listener, delay=None, role=None, volume=None, muted=None):
        """A listener's wishes and settings: delay (ms), speaker role, volume and mute. Invalid values are ignored."""
        if listener not in ch.hub.listeners:
            return
        if valid_volume(volume):
            listener.volume = round(float(volume), 2)
        if isinstance(muted, bool):
            listener.muted = muted
        if isinstance(delay, (int, float)) and not isinstance(delay, bool) and MIN_DELAY_MS <= delay <= MAX_DELAY_MS:
            listener.delay_pref = int(round(delay))
        if isinstance(role, str) and role in ROLES:
            listener.role_pref = role
        self._rebalance(ch)

    def set_volume(self, lid, volume=None, muted=None):
        """The host sets one device's volume and/or mute. Returns that device's new settings."""
        listener = next((l for l in self.all_listeners() if l.id == lid), None)
        if listener is None:
            raise NotFound("That device isn't listening any more")
        if volume is None and muted is None:
            raise ValueError('Give "volume" (0 to 1.5) or "muted" (true or false)')
        if volume is not None and not valid_volume(volume):
            raise ValueError('"volume" must be a number from 0 to 1.5')
        if muted is not None and not isinstance(muted, bool):
            raise ValueError('"muted" must be true or false')
        msg = {"type": "volume"}
        if volume is not None:
            listener.volume = msg["volume"] = round(float(volume), 2)
        if muted is not None:
            listener.muted = msg["muted"] = muted
        listener.push_text(msg)
        log.info("Host set %s: %s", listener.ip, ", ".join(f"{k} {v}" for k, v in msg.items() if k != "type"))
        return {"id": listener.id, "volume": listener.volume, "muted": listener.muted}

    def all_listeners(self):
        """Every listening device on every channel, in the order they joined."""
        return sorted((l for c in self.channels.values() for l in c.hub.listeners), key=lambda l: l.joined)

    def _ordered(self, ch):
        return sorted(ch.hub.listeners, key=lambda listener: listener.joined)

    def _rebalance(self, ch):
        listeners = self._ordered(ch)
        for listener, role in zip(listeners, assign_roles([l.role_pref for l in listeners])):
            if listener.role != role:
                listener.role = role
                listener.push_text({"type": "role", "role": role, "pref": listener.role_pref})
        delay = channel_delay([l.delay_pref for l in listeners])
        if delay != ch.delay:
            ch.delay = delay
            log.info("[%s] Shared delay is now %d ms", ch.name, delay)
            ch.hub.send_text(_sync_message(delay))

    def _ensure_running(self, ch):
        if not ch.hub.listeners or self.unavailable_reason(ch) or ch.side or ch.feed_label:
            return
        if ch.worker is None:
            ch.worker = self.make_source(ch.source)
        if not ch.worker.running:
            ch.worker.start(ch.hub)

    # ---- editing
    def create(self, name, source):
        name = validate_name(name)
        source = validate_source(source, self.test_mode)
        ch = self._add({"id": slugify(name, self.channels.keys()), "name": name, "source": source})
        self._changed()
        return self._describe(ch)

    def update(self, cid, name=None, source=None):
        ch = self.get(cid)
        if name is not None:
            ch.name = validate_name(name)
            ch.hub.rename(ch.name)
        if source is not None:
            source = validate_source(source, self.test_mode)
            if source != ch.source:
                if ch.worker is not None:
                    ch.worker.stop()
                ch.worker = None
                ch.source = source
                ch.hub.reset_format()
                self._ensure_running(ch)
        self._changed()
        return self._describe(ch)

    # ---- on air: does this computer's own sound go out?
    def set_on_air(self, on, fade=True):
        self.on_air = bool(on)
        for ch in self.channels.values():
            ch.hub.gate.set(self.on_air)
            if not fade:
                ch.hub.gate.gain = ch.hub.gate.target
        log.info("%s", "On air: this computer's sound goes out" if self.on_air else "Just me: this computer's sound stays here")

    # ---- a guest's phone playing into a channel (see aux.py)
    def hand_to_guest(self, ch, label):
        """Stop this computer's source: a guest's phone plays into the channel now."""
        ch.feed_label = label
        if ch.worker is not None and ch.worker.running:
            ch.worker.stop()
        ch.hub.reset_format()

    def hand_back(self, ch):
        """The guest is done: this computer's source plays again, if anyone's listening."""
        if not ch.feed_label:
            return
        ch.feed_label = None
        ch.hub.reset_format()
        self._ensure_running(ch)

    def create_side(self, name, owner):
        """A side room a guest made. owner: (key, name, emoji). It lives until it's closed or left empty."""
        name = validate_name(name)
        ch = self._add({"id": slugify(name, self.channels.keys()), "name": name, "source": {"kind": "guest"}})
        ch.side_owner = tuple(owner)
        self._changed()
        return ch

    def delete(self, cid):
        ch = self.get(cid)
        if not ch.side and sum(1 for c in self.channels.values() if not c.side) == 1:
            raise ValueError("You can't delete the last channel")
        if ch.worker is not None:
            ch.worker.stop()
        del self.channels[cid]
        ch.hub.close_all(DELETED_CODE, b"Channel deleted")
        self._changed()

    def _changed(self):
        try:
            self.store.save([{"id": c.id, "name": c.name, "source": c.source} for c in self.channels.values()
                             if not c.side])
        except OSError as e:
            log.error("Couldn't save the channel list: %s", e)
        message = self._channels_message()
        for ch in self.channels.values():
            ch.hub.send_text(message)

    def _channels_message(self):
        return {"type": "channels", "channels": self.public_list()}

    def _describe(self, ch):
        return {"id": ch.id, "name": ch.name, "source": ch.source, "status": self.status(ch), "side": ch.side,
                "listeners": [{"id": l.id, "ip": l.ip, "device": l.device, "name": l.name, "role": l.role or "both",
                               "volume": l.volume, "muted": l.muted}
                              for l in self._ordered(ch)],
                "delay": ch.delay}

    def state(self):
        return {"pc": self.pc_name,
                "channels": [self._describe(c) for c in self.channels.values()],
                "appCapture": {"supported": self.app_capture_ok, "reason": self.app_capture_reason},
                "testMode": self.test_mode, "onAir": self.on_air}

    def stop_all(self):
        for ch in self.channels.values():
            if ch.worker is not None:
                ch.worker.stop(wait=True)
