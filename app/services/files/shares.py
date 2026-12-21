"""Share a file with the party to view, without copying it to anyone.

The owner (the host, or a paired device) picks a file on the home drive and taps Share with the party. Everyone
the host let in then sees it on their party page and opens it in the browser: photos, videos, music, PDFs and
text play or show from the host, and Word, Excel and PowerPoint files show their text. Nothing is copied to the
guests' phones unless they choose to save it, and the share ends when its owner stops it or Wavelength stops.
"""

import mimetypes
import os
import secrets
import time

from .search import OFFICE, TEXT_EXT, read_text

VIEWABLE_MEDIA = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".bmp", ".heic",
                  ".mp4", ".m4v", ".mov", ".webm", ".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac", ".pdf"}
MAX_SHARES = 50


def how_to_show(path):
    """'media' (the browser shows the file itself), 'text' (shown as plain text) or None (can't be viewed)."""
    ext = os.path.splitext(path)[1].lower()
    if ext in VIEWABLE_MEDIA:
        return "media"
    if ext in TEXT_EXT or ext in OFFICE:
        return "text"
    return None


def icon_for(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        return "📕"
    kind = (mimetypes.guess_type(path)[0] or "").split("/")[0]
    return {"image": "🖼️", "video": "🎬", "audio": "🎵"}.get(kind, "📄")


class Share:
    def __init__(self, rel, real, by_key, by_name, now):
        self.id, self.rel, self.real = secrets.token_urlsafe(9), rel, real
        self.by_key, self.by_name, self.at = by_key, by_name, now

    def public(self, viewer_key=None):
        return {"id": self.id, "path": self.rel, "name": os.path.basename(self.rel), "icon": icon_for(self.rel),
                "by": self.by_name, "at": self.at, "mine": viewer_key == self.by_key,
                "show": how_to_show(self.rel), "url": f"/shared/{self.id}"}


class Shares:
    def __init__(self, now=time.time):
        self.now = now
        self._by_id = {}

    def add(self, rel, real, by_key, by_name):
        if how_to_show(real) is None:
            raise ValueError("Only photos, videos, music, PDFs, text and Office files can be shared to view")
        for s in self._by_id.values():
            if s.rel == rel:
                return s                                  # already shared
        if len(self._by_id) >= MAX_SHARES:
            raise ValueError(f"That's {MAX_SHARES} shared already: stop sharing some first")
        s = Share(rel, real, by_key, by_name, self.now())
        self._by_id[s.id] = s
        return s

    def get(self, sid):
        return self._by_id.get(sid)

    def remove(self, sid, by_key):
        s = self._by_id.get(sid)
        if s is None:
            return
        if by_key != "host" and by_key != s.by_key:
            raise PermissionError("Only whoever shared it, or the host, can stop sharing it")
        del self._by_id[sid]

    def forget(self, rel):
        """The file was deleted: its share goes too."""
        for sid in [i for i, s in self._by_id.items() if s.rel == rel]:
            del self._by_id[sid]

    def listing(self, viewer_key=None):
        return [s.public(viewer_key) for s in sorted(self._by_id.values(), key=lambda s: s.at, reverse=True)
                if os.path.isfile(s.real)]

    @staticmethod
    def text_of(share):
        return read_text(share.real)
