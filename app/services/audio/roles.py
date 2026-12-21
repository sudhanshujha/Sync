"""Stereo-pair roles and the shared channel delay (pure functions)."""

ROLES = ("auto", "both", "left", "right")
DEFAULT_DELAY_MS = 120
MIN_DELAY_MS, MAX_DELAY_MS = 40, 500


def assign_roles(prefs):
    """prefs: each listener's role preference, in join order. Returns effective roles in the same order.
    With exactly two listeners, 'auto' ones take the free sides (Left first) but only when that covers
    Left and Right exactly; otherwise 'auto' plays both channels."""
    roles = [p if p != "auto" else "both" for p in prefs]
    if len(prefs) != 2:
        return roles
    taken = {p for p in prefs if p in ("left", "right")}
    free = [side for side in ("left", "right") if side not in taken]
    autos = [i for i, p in enumerate(prefs) if p == "auto"]
    if autos and len(autos) == len(free):
        for i, side in zip(autos, free):
            roles[i] = side
    return roles


def channel_delay(delays):
    """The delay every listener on a channel uses: the largest any of them asked for."""
    asked = [d for d in delays if d is not None]
    return max(asked) if asked else DEFAULT_DELAY_MS
