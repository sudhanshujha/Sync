"""Lane: the outgoing queue for one stream to one peer, with a policy for when the peer is slow.

latest:   bounded; when full, the oldest *droppable* item (media) goes, so delay never builds up.
reliable: nothing is dropped; if the peer falls this far behind, push raises OverflowError.
Text items (control messages) are never dropped by a latest lane unless it holds nothing else.
A text item may be a callable that returns the text when it is actually sent (for timestamps).
"""

from collections import deque

LATEST, RELIABLE = "latest", "reliable"
LATEST_SIZE = 25          # ~500 ms of 20 ms audio chunks
RELIABLE_SIZE = 4096


class Lane:
    def __init__(self, policy=LATEST, size=None, wake=None):
        if policy not in (LATEST, RELIABLE):
            raise ValueError(f"unknown lane policy {policy!r}")
        self.policy = policy
        self.size = size or (LATEST_SIZE if policy == LATEST else RELIABLE_SIZE)
        self._items = deque()           # (item, droppable)
        self._wake = wake or (lambda: None)
        self.closed = False

    def __len__(self):
        return len(self._items)

    def _make_room(self):
        if self.policy == RELIABLE:
            raise OverflowError("the peer isn't keeping up")
        for i, (_, droppable) in enumerate(self._items):
            if droppable:
                del self._items[i]
                return
        self._items.popleft()

    def _push(self, item, droppable):
        if self.closed:
            return
        if len(self._items) >= self.size:
            self._make_room()
        self._items.append((item, droppable))
        self._wake()

    def push_text(self, text):
        self._push(text, False)

    def push_binary(self, data: bytes, droppable=True):
        self._push(data, droppable and self.policy == LATEST)

    def flush_droppable(self):
        """Drop queued media but keep control messages, e.g. after the media format changed."""
        self._items = deque(entry for entry in self._items if not entry[1])

    def pop(self):
        """The next item to send, or None."""
        return self._items.popleft()[0] if self._items else None

    def peek_all(self) -> list:
        """Everything queued, oldest first (for tests and debugging)."""
        return [item for item, _ in self._items]

    def close(self):
        self.closed = True
        self._items.clear()
