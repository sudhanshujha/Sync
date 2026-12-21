"""Who is behind a request, for features everyone in the party can use (song requests, the party chat)."""

from app.core import http


def member(request, door=None, pairing=None, host_name="Host"):
    """(key, name, emoji) for the person behind a request, or PermissionError if they aren't in the party."""
    if http.is_local(request):
        return ("host", host_name, "🎛️")
    visitor = door.visitor_for(request) if door is not None else None
    if visitor is not None and visitor.status == "admitted":
        return ("v:" + visitor.id, visitor.name, visitor.emoji)
    device = pairing.device_for(request) if pairing is not None else None
    if device is not None:
        return ("d:" + device.id, device.name, "📱")
    if door is None or door.admits(request):
        return ("ip:" + (request.remote or ""), "A guest", "🎧")
    raise PermissionError("Knock first: the host lets guests in.")


def can_host(request, door) -> bool:
    """The host's own laptop, or a guest the host made co-host."""
    return http.is_local(request) or (door is not None and door.is_cohost(request))


def _door_of(obj):
    return obj if hasattr(obj, "is_cohost") else getattr(obj, "door", None)


# For routes the host can share with co-hosts: letting people in, the movie, song requests and chat moderation.
hosts_only = http.guarded(lambda self, request: can_host(request, _door_of(self)),
                          "Only the host or a co-host can do that.")
