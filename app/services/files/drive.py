"""Home drive: back a phone's photos and videos up to the host, so the phone can free up space.

A web page can't delete photos from a phone, so the drive never does. It backs them up, checks every byte arrived
(SHA-256 computed while writing), and tells the phone what is safe to delete.

- Backups land in "From <device>/<YYYY-MM>", by the photo's own date (EXIF when the image has one, else the
  file's date from the phone, else today).
- Each device has an index (.wavelength/backup-<device id>.json), so the phone can pick its whole camera roll
  again and only new items upload: check() answers by name and size before uploading, and an upload whose
  content is already there is dropped.
- Thumbnails (360 px JPEG) are made on demand and cached in .wavelength/thumbs, with Pillow, or with macOS's
  sips for HEIC. Without either the page falls back to the full image.
"""

import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import time

log = logging.getLogger("wavelength")

META_DIR = ".wavelength"            # hidden: never listed, never served
THUMB_PX = 360
MAX_CHECK = 5000
EARLIEST = time.mktime((2000, 1, 1, 0, 0, 0, 0, 0, -1))


def meta_dir(folder):
    path = os.path.join(folder, META_DIR)
    os.makedirs(path, exist_ok=True)
    return path


class BackupIndex:
    """What one device has backed up: entries keyed by name+size and by content hash."""

    def __init__(self, folder, device_id):
        safe = "".join(c for c in str(device_id) if c.isalnum() or c in "-_") or "host"
        self.path = os.path.join(meta_dir(folder), f"backup-{safe}.json")
        self.folder = folder
        try:
            with open(self.path, encoding="utf-8") as f:
                self.entries = json.load(f).get("entries", [])
        except (OSError, ValueError):
            self.entries = []

    @staticmethod
    def key(name, size):
        return f"{str(name).lower()}|{int(size)}"

    def _alive(self, entry):
        return os.path.isfile(os.path.join(self.folder, *entry["path"].split("/")))

    def find(self, name=None, size=None, sha256=None):
        """The live entry for this file, by name and size or by content; None if it's gone from the drive."""
        k = self.key(name, size) if name is not None and size is not None else None
        for e in self.entries:
            if (sha256 and e.get("sha256") == sha256) or (k and self.key(e["name"], e["size"]) == k):
                if self._alive(e):
                    return e
        return None

    def add(self, entry):
        self.entries = [e for e in self.entries if e["path"] != entry["path"] and self._alive(e)]
        self.entries.append(entry)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"entries": self.entries}, f)
        os.replace(tmp, self.path)


def taken_at(path, client_ms=None):
    """When the photo or video was taken: EXIF, else the phone's file date, else now (seconds)."""
    try:
        from PIL import Image
        with Image.open(path) as im:
            exif = im.getexif()
            raw = exif.get_ifd(0x8769).get(36867) or exif.get(306)       # DateTimeOriginal, else DateTime
        if raw:
            return time.mktime(time.strptime(str(raw).strip()[:19], "%Y:%m:%d %H:%M:%S"))
    except Exception:       # no Pillow, not an image, no or bad EXIF
        pass
    try:
        t = float(client_ms) / 1000
        if EARLIEST < t < time.time() + 86400:
            return t
    except (TypeError, ValueError):
        pass
    return time.time()


def month_folder(t):
    return time.strftime("%Y-%m", time.localtime(t))


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


MAX_SENT_THUMB = 400 * 1024
QUICK_LOOK_VIDEO = {".mp4", ".mov", ".m4v"}       # what a Mac's Quick Look reliably draws; it can hang on others


def thumb_path(folder, path, rel):
    """Where the thumbnail for this version of the file is cached (a new one if the file changes)."""
    st = os.stat(path)
    name = hashlib.sha1(f"{rel}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest() + ".jpg"
    thumbs = os.path.join(meta_dir(folder), "thumbs")
    os.makedirs(thumbs, exist_ok=True)
    return os.path.join(thumbs, name)


def video_thumbnail(folder, path, rel):
    """A cached frame from the video at `path`: made here with Quick Look on a Mac, otherwise one a browser sent
    (save_sent_thumbnail). None if there is none yet."""
    out = thumb_path(folder, path, rel)
    if os.path.isfile(out):
        return out
    failed = out + ".none"
    if (sys.platform != "darwin" or not shutil.which("qlmanage") or os.path.exists(failed)
            or os.path.splitext(path)[1].lower() not in QUICK_LOOK_VIDEO):
        return None
    tmpdir = out + ".ql"
    try:
        os.makedirs(tmpdir, exist_ok=True)
        subprocess.run(["qlmanage", "-t", "-s", str(THUMB_PX), "-o", tmpdir, path],
                       check=True, capture_output=True, timeout=10)
        made = [os.path.join(tmpdir, f) for f in os.listdir(tmpdir) if f.endswith(".png")]
        if not made:
            raise OSError("Quick Look made no picture")
        try:
            from PIL import Image
            with Image.open(made[0]) as im:
                im.convert("RGB").save(out + ".tmp.jpg", "JPEG", quality=76)
        except Exception:
            subprocess.run(["sips", "-s", "format", "jpeg", made[0], "--out", out + ".tmp.jpg"],
                           check=True, capture_output=True, timeout=20)
        os.replace(out + ".tmp.jpg", out)
        return out
    except (OSError, subprocess.SubprocessError):
        try:
            open(failed, "w").close()          # don't try again; a browser will send a frame instead
        except OSError:
            pass
        return None
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def save_sent_thumbnail(folder, path, rel, data):
    """Keep a frame a browser grabbed from the video. Only a real JPEG is kept, re-encoded when Pillow is here."""
    if not data or len(data) > MAX_SENT_THUMB or not data.startswith(b"\xff\xd8\xff"):
        raise ValueError("Send a JPEG under 400 KB")
    out = thumb_path(folder, path, rel)
    tmp = out + ".tmp.jpg"
    try:
        from PIL import Image
        import io
        with Image.open(io.BytesIO(data)) as im:
            im.thumbnail((THUMB_PX, THUMB_PX))
            im.convert("RGB").save(tmp, "JPEG", quality=76)
    except ImportError:
        with open(tmp, "wb") as f:
            f.write(data)
    except Exception:
        raise ValueError("That isn't a picture")
    os.replace(tmp, out)
    return out


def thumbnail(folder, path, rel):
    """Path of a cached JPEG thumbnail for the image at `path`, or None if it can't be made."""
    out = thumb_path(folder, path, rel)
    if os.path.isfile(out):
        return out
    tmp = out + ".tmp.jpg"
    try:
        from PIL import Image, ImageOps
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            im.thumbnail((THUMB_PX, THUMB_PX))
            im.convert("RGB").save(tmp, "JPEG", quality=76)
        os.replace(tmp, out)
        return out
    except Exception:
        pass
    if sys.platform == "darwin" and shutil.which("sips"):          # HEIC on a Mac without pillow-heif
        try:
            subprocess.run(["sips", "-s", "format", "jpeg", "-Z", str(THUMB_PX), path, "--out", tmp],
                           check=True, capture_output=True, timeout=20)
            os.replace(tmp, out)
            return out
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        os.remove(tmp)
    except OSError:
        pass
    return None
