"""FilesService: one shared folder on the host ("Wavelength Shared" in the home folder).

Paired Home devices (and the PC itself) can:
- send photos, videos and other files to it; each device's files land in "From <device name>"
- list what's in it, newest first
- open any file, with byte ranges, so a video plays and seeks at once instead of downloading first

Guests on the Wi-Fi get 403. Paths can never leave the folder: names are cleaned, ".." and hidden files are refused,
and every resolved path is checked to be inside the folder (so a symlink can't point out of it).
"""

import asyncio
import logging
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time

from aiohttp import web

from ...core.http import NotFound, local_only, same_origin
from ...core.services import Service
from ...core.trust import LOCAL

log = logging.getLogger("wavelength")

MAX_FILE_BYTES = 8 * 1024 ** 3          # 8 GB: a long 4K phone video
KEEP_FREE_BYTES = 1024 ** 3             # never fill the disk: leave 1 GB
MAX_LIST = 2000
MAX_DEPTH = 3
CHUNK = 1024 * 1024
IMAGE = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".avif", ".bmp"}
VIDEO = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".3gp"}
_BAD = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')


def default_folder():
    return os.path.join(os.path.expanduser("~"), "Wavelength Shared")


def kind_of(name):
    ext = os.path.splitext(name)[1].lower()
    return "image" if ext in IMAGE else "video" if ext in VIDEO else "file"


def clean_filename(name, fallback="file"):
    """A safe single file or folder name: no path separators, control characters or leading dots."""
    name = _BAD.sub("_", os.path.basename(str(name or "").replace("\\", "/"))).strip().lstrip(".").strip()
    if not name or name in (".", ".."):
        name = fallback
    stem, ext = os.path.splitext(name)
    return stem[:120] + ext[:16]


class FilesService(Service):
    name = "files"
    version = 1
    trust = LOCAL            # no streams; its HTTP routes check pairing themselves

    def __init__(self, pairing, folder=None):
        self.pairing = pairing
        self.folder = os.path.realpath(folder or default_folder())

    # ---- paths
    def _ensure(self):
        os.makedirs(self.folder, exist_ok=True)

    def resolve(self, rel):
        """The real path of `rel` inside the shared folder, or NotFound."""
        parts = [p for p in str(rel or "").replace("\\", "/").split("/") if p]
        if not parts or any(p in (".", "..") or p.startswith(".") for p in parts):
            raise NotFound("No such file")
        path = os.path.realpath(os.path.join(self.folder, *parts))
        if os.path.commonpath([path, self.folder]) != self.folder or not os.path.isfile(path):
            raise NotFound("No such file")
        return path

    def _unique(self, folder, name):
        stem, ext = os.path.splitext(name)
        candidate, n = name, 2
        while os.path.exists(os.path.join(folder, candidate)):
            candidate = f"{stem} ({n}){ext}"
            n += 1
        return os.path.join(folder, candidate)

    def listing(self):
        self._ensure()
        items = []
        for root, dirs, files in os.walk(self.folder):
            depth = os.path.relpath(root, self.folder).count(os.sep)
            dirs[:] = [d for d in dirs if not d.startswith(".") and depth < MAX_DEPTH - 1]
            for name in files:
                if name.startswith(".") or name.endswith(".part"):
                    continue
                path = os.path.join(root, name)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                rel = os.path.relpath(path, self.folder).replace(os.sep, "/")
                top = rel.split("/")[0] if "/" in rel else ""
                items.append({"path": rel, "name": name, "size": st.st_size, "modified": st.st_mtime,
                              "kind": kind_of(name), "from": top[5:] if top.startswith("From ") else top})
        items.sort(key=lambda i: i["modified"], reverse=True)
        return items[:MAX_LIST]

    # ---- Service
    def routes(self):
        return [("GET", "/files", self.page),
                ("GET", "/api/files", self.api_list),
                ("POST", "/api/files", self.api_upload),
                ("GET", "/files/raw/{path:.+}", self.api_raw),
                ("DELETE", "/api/files/{path:.+}", self.api_delete),
                ("POST", "/api/files/open-folder", self.api_open_folder)]

    async def state(self):
        return {"sharedFolder": self.folder}

    async def page(self, request):
        from ...core.gateway import web_dir
        return web.FileResponse(os.path.join(web_dir(), "files.html"), headers={"Cache-Control": "no-store"})

    async def api_list(self, request):
        self.pairing.require(request)
        items = await asyncio.to_thread(self.listing)
        return web.json_response({"folder": os.path.basename(self.folder), "items": items},
                                 headers={"Cache-Control": "no-store"})

    async def api_raw(self, request):
        self.pairing.require(request)
        try:
            path = self.resolve(request.match_info["path"])
        except NotFound:
            raise web.HTTPNotFound(text="No such file")
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if os.path.splitext(path)[1].lower() == ".mov":
            ctype = "video/quicktime"
        headers = {"Cache-Control": "private, max-age=3600", "Content-Type": ctype,
                   "X-Content-Type-Options": "nosniff"}
        if request.query.get("download"):
            headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{_quote(os.path.basename(path))}"
        return web.FileResponse(path, headers=headers)          # answers Range requests, so videos seek

    async def api_upload(self, request):
        dev = self.pairing.require(request)
        if not same_origin(request):
            raise web.HTTPForbidden(text="Cross-site request refused.")
        if not request.content_type.startswith("multipart/"):
            return web.json_response({"error": "Send the files as multipart/form-data"}, status=415)
        self._ensure()
        folder = os.path.join(self.folder, "From " + clean_filename(dev.name if dev else "this PC", "a device"))
        os.makedirs(folder, exist_ok=True)
        free = shutil.disk_usage(self.folder).free
        total = request.content_length
        if total is not None and total > free - KEEP_FREE_BYTES:
            return web.json_response({"error": "There isn't enough free space on the host for that."}, status=507)
        reader = await request.multipart()
        saved = []
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.filename is None:
                await part.release()
                continue
            target = self._unique(folder, clean_filename(part.filename))
            tmp = target + ".part"
            size = 0
            try:
                with open(tmp, "wb") as f:
                    while True:
                        chunk = await part.read_chunk(CHUNK)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > MAX_FILE_BYTES:
                            raise ValueError(f"{part.filename} is bigger than {MAX_FILE_BYTES // 1024 ** 3} GB")
                        f.write(chunk)
                os.replace(tmp, target)
            except (ValueError, OSError) as e:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                return web.json_response({"error": str(e), "saved": saved}, status=413 if isinstance(e, ValueError) else 500)
            except BaseException:
                try:
                    os.remove(tmp)          # the phone went away mid-upload: don't leave half a file
                except OSError:
                    pass
                raise
            rel = os.path.relpath(target, self.folder).replace(os.sep, "/")
            saved.append({"path": rel, "name": os.path.basename(target), "size": size, "kind": kind_of(target)})
        log.info("Received %d file%s from %s", len(saved), "" if len(saved) == 1 else "s", dev.name if dev else "this PC")
        return web.json_response({"saved": saved}, status=201)

    async def api_delete(self, request):
        dev = self.pairing.require(request)
        if not same_origin(request):
            raise web.HTTPForbidden(text="Cross-site request refused.")
        try:
            path = self.resolve(request.match_info["path"])
        except NotFound:
            return web.json_response({"error": "No such file"}, status=404)
        own = os.path.join(self.folder, "From " + clean_filename(dev.name, "a device")) if dev else self.folder
        if os.path.commonpath([path, own]) != own:
            return web.json_response({"error": "Only the device that sent a file, or the host, can delete it."},
                                     status=403)
        send_to_trash(path)
        return web.json_response({"ok": True})

    @local_only
    async def api_open_folder(self, request):
        self._ensure()
        opener = {"darwin": ["open"], "win32": ["explorer"]}.get(sys.platform, ["xdg-open"])
        subprocess.Popen(opener + [self.folder])
        return web.json_response({"ok": True})


def _quote(name):
    from urllib.parse import quote
    return quote(name, safe="")


def send_to_trash(path):
    """Move a file to the host's Trash / Recycle Bin where we can, so a mistaken delete can be undone."""
    if sys.platform == "darwin":
        trash = os.path.expanduser("~/.Trash")
        if os.path.isdir(trash):
            stem, ext = os.path.splitext(os.path.basename(path))
            dest = os.path.join(trash, os.path.basename(path))
            if os.path.exists(dest):
                dest = os.path.join(trash, f"{stem} {time.strftime('%H.%M.%S')}{ext}")
            shutil.move(path, dest)
            return
    if sys.platform == "win32":
        try:
            from send2trash import send2trash      # optional; falls back to a Wavelength trash folder
            send2trash(path)
            return
        except ImportError:
            pass
    trash = os.path.join(os.path.dirname(path), ".deleted")
    os.makedirs(trash, exist_ok=True)
    shutil.move(path, os.path.join(trash, os.path.basename(path)))
