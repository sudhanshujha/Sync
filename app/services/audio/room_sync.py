"""Room sync: the PC cues every listening device to chirp in its own time slot, so the control page can hear,
through the PC's microphone, how early or late each device really plays. web/room-sync.js does the hearing and
works out each device's correction; apply() hands the corrections to the devices.

Keep SLOT_MS and ROUNDS in step with web/room-sync.js."""

import logging

from ...media.clock import server_now_ms

log = logging.getLogger("wavelength")

SLOT_MS = 700
ROUNDS = 3
LEAD_MS = 1000          # time for the cue to reach each device before the first chirp
MAX_ADJUST_MS = 300


class RoomSync:
    def __init__(self, manager, now=server_now_ms):
        self.manager = manager
        self.now = now

    def start(self) -> dict:
        """Cue every listener. Returns the schedule (server ms) the control page listens against."""
        listeners = self.manager.all_listeners()
        now = self.now()
        first = now + LEAD_MS
        devices = []
        for i, listener in enumerate(listeners):
            at = [round(first + (r * len(listeners) + i) * SLOT_MS, 1) for r in range(ROUNDS)]
            listener.push_text({"type": "chirp", "at": at})
            devices.append({"id": listener.id, "ip": listener.ip, "device": listener.device, "name": listener.name, "at": at})
        if devices:
            log.info("Room sync: %d device%s chirping", len(devices), "" if len(devices) == 1 else "s")
        return {"serverNow": now, "slotMs": SLOT_MS, "rounds": ROUNDS, "devices": devices,
                "endsAt": first + ROUNDS * len(listeners) * SLOT_MS}

    def apply(self, adjust) -> dict:
        """adjust: {listener id: ms to add to that device's sync}. Unknown ids and bad values are skipped."""
        if not isinstance(adjust, dict):
            raise ValueError('"adjust" must map devices to milliseconds')
        by_id = {l.id: l for l in self.manager.all_listeners()}
        applied = {}
        for lid, ms in adjust.items():
            listener = by_id.get(lid)
            if listener is None or isinstance(ms, bool) or not isinstance(ms, (int, float)):
                continue
            if not -MAX_ADJUST_MS <= ms <= MAX_ADJUST_MS:
                continue
            listener.push_text({"type": "trim", "add": round(ms)})
            applied[lid] = round(ms)
        log.info("Room sync: adjusted %s", ", ".join(f"{by_id[k].ip} {v:+d} ms" for k, v in applied.items()) or "nothing")
        return {"applied": applied}
