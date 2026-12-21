"""How much the node trusts a connection. Services declare the least they need.

Phase 1 knows two real levels: the node itself (LOCAL) and anyone else on the network (GUEST).
PAIRED arrives with pairing in phase 2; until then only LOCAL reaches PAIRED services.
"""

GUEST, PAIRED, LOCAL = 0, 1, 2
NAMES = {GUEST: "guest", PAIRED: "paired", LOCAL: "local"}
