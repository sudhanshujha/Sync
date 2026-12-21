"""The node's clock, shared by sources (timestamps) and the core (clock sync with peers)."""

import time


def server_now_ms() -> float:
    """Monotonic time in ms. Peers learn its offset from their own clock with ping/pong."""
    return time.monotonic() * 1000.0
