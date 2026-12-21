"""Service: one kind of sharing (audio, system info, later input, files...). Services wire adapters
together and add the policy for their kind of media. The core only knows this interface."""

from .trust import GUEST


class Service:
    name = ""
    version = 1
    trust = GUEST           # the least trust a connection needs to open a stream to this service
    lane_policy = "latest"  # how its streams queue: "latest" for live media, "reliable" otherwise

    def describe(self) -> dict:
        """What this node offers through the service, sent to peers in the hello message."""
        return {}

    def open(self, stream, params: dict) -> None:
        """A peer opened a stream. Raise ValueError (its message goes to the peer) to refuse."""
        raise ValueError(f"{self.name} doesn't accept streams")

    def on_text(self, stream, msg: dict) -> None:
        """A JSON message on one of this service's streams."""

    def on_binary(self, stream, payload: bytes) -> None:
        """A binary frame on one of this service's streams."""

    def close(self, stream) -> None:
        """The stream is gone (closed by either side, or the connection dropped)."""

    def routes(self) -> list:
        """Extra HTTP routes: (method, path, handler). Protect control routes with core.http.local_only."""
        return []

    async def state(self) -> dict:
        """Keys merged into /api/state for the control page."""
        return {}

    def shutdown(self) -> None:
        """Stop sources and put the device back as it was."""


class ServiceRegistry:
    def __init__(self, services=()):
        self._services = {}
        for service in services:
            self.add(service)

    def add(self, service):
        if not service.name or service.name in self._services:
            raise ValueError(f"bad or duplicate service name {service.name!r}")
        self._services[service.name] = service

    def get(self, name):
        return self._services.get(name)

    def __iter__(self):
        return iter(self._services.values())

    def describe(self, trust) -> list:
        """The services a connection with this trust may use."""
        return [{"name": s.name, "version": s.version, **s.describe()} for s in self if trust >= s.trust]

    def shutdown(self):
        for service in self:
            service.shutdown()
