"""WebSocketTransport: the Transport adapter for an aiohttp WebSocket."""

import asyncio
import logging

from ...media import Transport
from ...media.lanes import LATEST, Lane

log = logging.getLogger("wavelength")


class WebSocketTransport(Transport):
    def __init__(self, ws):
        self.ws = ws
        self._lanes: list[Lane] = []
        self._wake = asyncio.Event()

    def open_lane(self, policy=LATEST, size=None):
        lane = Lane(policy, size, wake=self._wake.set)
        self._lanes.append(lane)
        return lane

    def close_lane(self, lane):
        lane.close()
        if lane in self._lanes:
            self._lanes.remove(lane)

    async def _send(self, item):
        if isinstance(item, (bytes, bytearray, memoryview)):
            await self.ws.send_bytes(item)
        else:
            await self.ws.send_str(item() if callable(item) else item)

    async def run(self):
        """Take one item from each lane in turn until all are empty, then wait for more."""
        try:
            while not self.ws.closed:
                await self._wake.wait()
                self._wake.clear()
                sent = True
                while sent:
                    sent = False
                    for lane in list(self._lanes):
                        item = lane.pop()
                        if item is not None:
                            await self._send(item)
                            sent = True
        except asyncio.CancelledError:
            raise
        except Exception as e:              # the peer went away mid-send
            log.debug("WebSocket send failed: %s", e)
            await self.ws.close()

    async def close(self, code=1000, message=b""):
        await self.ws.close(code=code, message=message)
