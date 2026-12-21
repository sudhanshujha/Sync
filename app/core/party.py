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
