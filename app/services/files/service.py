"""FilesService: the home drive, one shared folder on the host ("Wavelength Shared" in the home folder).

Paired Home devices (and the PC itself) can:
- back up photos and videos, so the phone can free up space (see drive.py); backups land in
  "From <device name>/<YYYY-MM>", and what's already there is skipped
- send other files to it; each device's files land in "From <device name>"
- list what's in it, newest first, a page at a time, with small thumbnails
- open any file, with byte ranges, so a video plays and seeks at once instead of downloading first

Guests on the Wi-Fi get 403. Paths can never leave the folder: names are cleaned, ".." and hidden files are refused,
and every resolved path is checked to be inside the folder (so a symlink can't point out of it).
"""

import asyncio
import hashlib
import logging
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import sys
import time

from aiohttp import web

from ...core.http import NotFound, local_only, same_origin
from ...core.services import Service
from ...core.trust import LOCAL
from .search import Index
from .shares import Shares, how_to_show
from .drive import (MAX_CHECK, MAX_SENT_THUMB, BackupIndex, month_folder, save_sent_thumbnail, sha256_of, taken_at,
                    thumbnail, video_thumbnail)

log = logging.getLogger("wavelength")

MAX_FILE_BYTES = 8 * 1024 ** 3          # 8 GB: a long 4K phone video
KEEP_FREE_BYTES = 1024 ** 3             # never fill the disk: leave 1 GB
MAX_LIST = 100_000          # files walked; pages of at most MAX_PAGE go to the browser
MAX_PAGE = 2000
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

    def __init__(self, pairing, folder=None, door=None):
        self.pairing, self.door = pairing, door
        self.folder = os.path.realpath(folder or default_folder())
        self._locks = {}                    # one backup index write at a time per device
        self.index = Index()
        self.shares = Shares()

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
                ("GET", "/api/files/search", self.api_search),
                ("GET", "/api/shares", self.api_shares),
                ("POST", "/api/shares", self.api_share),
                ("POST", "/api/shares/{id}/stop", self.api_unshare),
                ("GET", "/shared/{id}", self.api_shared),
                ("POST", "/api/files", self.api_upload),
                ("GET", "/files/raw/{path:.+}", self.api_raw),
                ("GET", "/files/thumb/{path:.+}", self.api_thumb),
                ("POST", "/files/thumb/{path:.+}", self.api_thumb_sent),
                ("GET", "/api/drive/summary", self.api_summary),
                ("POST", "/api/drive/check", self.api_check),
                ("POST", "/api/drive/backup", self.api_backup),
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
        try:
            offset = max(0, int(request.query.get("offset", 0)))
            limit = min(MAX_PAGE, max(1, int(request.query.get("limit", MAX_PAGE))))
        except ValueError:
            raise web.HTTPBadRequest(text="offset and limit are numbers")
        return web.json_response({"folder": os.path.basename(self.folder), "total": len(items),
                                  "items": items[offset:offset + limit]},
                                 headers={"Cache-Control": "no-store"})

    async def api_search(self, request):
        self.pairing.require(request)
        q = request.query.get("q", "")[:200]
        result = await asyncio.to_thread(lambda: self.index.search(self.folder, self.listing(), q))
        return web.json_response({"query": q, **result}, headers={"Cache-Control": "no-store"})

    # ---- sharing with the party, to view
    def _owner(self, request):
        """(key, name) for the host or a paired device; 403 for anyone else."""
        dev = self.pairing.require(request)
        return ("host", "The host") if dev is None else ("d:" + dev.id, dev.name)

    def _guest(self, request):
        from ...core.party import member
        try:
            return member(request, self.door, self.pairing, "The host")
        except PermissionError as e:
            raise web.HTTPForbidden(text=str(e))

    async def api_shares(self, request):
        who = self._guest(request)
        return web.json_response({"shares": self.shares.listing(who[0])}, headers={"Cache-Control": "no-store"})

    async def api_share(self, request):
        key, name = self._owner(request)
        if not same_origin(request):
            raise web.HTTPForbidden(text="Cross-site request refused.")
        try:
            rel = str((await request.json()).get("path") or "")
            share = self.shares.add(rel, self.resolve(rel), key, name)
        except NotFound:
            raise web.HTTPNotFound(text="No such file")
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response(share.public(key), status=201)

    async def api_unshare(self, request):
        key, _ = self._owner(request)
        if not same_origin(request):
            raise web.HTTPForbidden(text="Cross-site request refused.")
        try:
            self.shares.remove(request.match_info["id"], key)
        except PermissionError as e:
            return web.json_response({"error": str(e)}, status=403)
        return web.json_response({"shares": self.shares.listing(key)})

    async def api_shared(self, request):
        """Open a shared file in the browser. Shown, never sent as a download."""
        self._guest(request)
        share = self.shares.get(request.match_info["id"])
        if share is None or not os.path.isfile(share.real):
            raise web.HTTPNotFound(text="That isn't shared any more")
        safe = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
                "Content-Disposition": f"inline; filename*=UTF-8''{_quote(os.path.basename(share.real))}"}
        if how_to_show(share.real) == "text":
            text = await asyncio.to_thread(self.shares.text_of, share)
            return web.Response(text=text or "(This file has no text to show.)", content_type="text/plain",
                                charset="utf-8", headers={**safe, "Content-Security-Policy": "sandbox"})
        ctype = mimetypes.guess_type(share.real)[0] or "application/octet-stream"
        if share.real.lower().endswith(".mov"):
            ctype = "video/quicktime"
        return web.FileResponse(share.real, headers={**safe, "Content-Type": ctype})   # answers Range: seeks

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
        if ctype.split("/")[0] not in ("image", "video", "audio") and ctype != "application/pdf" or ctype == "image/svg+xml":
            headers["Content-Security-Policy"] = "sandbox"      # an .html or .svg on the drive can't run scripts here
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
        folder = self._own_folder(dev)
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
            try:
                size, _ = await self._receive(part, tmp)
                os.replace(tmp, target)
            except (ValueError, OSError) as e:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                return web.json_response({"error": str(e), "saved": saved}, status=413 if isinstance(e, ValueError) else 500)
            rel = os.path.relpath(target, self.folder).replace(os.sep, "/")
            saved.append({"path": rel, "name": os.path.basename(target), "size": size, "kind": kind_of(target)})
        log.info("Received %d file%s from %s", len(saved), "" if len(saved) == 1 else "s", dev.name if dev else "this PC")
        return web.json_response({"saved": saved}, status=201)

    # ---- home drive
    def _own_folder(self, dev):
        return os.path.join(self.folder, "From " + clean_filename(dev.name if dev else "this PC", "a device"))

    async def _receive(self, part, tmp):
        """Write one uploaded file to tmp, hashing as it goes. Returns (size, sha256). Removes tmp on failure."""
        size, h = 0, hashlib.sha256()
        try:
            with open(tmp, "wb") as f:
                while True:
                    chunk = await part.read_chunk(CHUNK)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_FILE_BYTES:
                        raise ValueError(f"{part.filename} is bigger than {MAX_FILE_BYTES // 1024 ** 3} GB")
                    h.update(chunk)
                    f.write(chunk)
        except BaseException:
            try:
                os.remove(tmp)          # the phone went away mid-upload: don't leave half a file
            except OSError:
                pass
            raise
        return size, h.hexdigest()

    async def api_summary(self, request):
        """What's on the drive, how much came from this device, and the host's free space."""
        dev = self.pairing.require(request)
        items = await asyncio.to_thread(self.listing)
        mine = clean_filename(dev.name, "a device") if dev else None

        def count(sel):
            return {"items": len(sel), "photos": sum(i["kind"] == "image" for i in sel),
                    "videos": sum(i["kind"] == "video" for i in sel), "bytes": sum(i["size"] for i in sel)}
        self._ensure()
        disk = shutil.disk_usage(self.folder)
        return web.json_response({"folder": os.path.basename(self.folder), "all": count(items),
                                  "mine": count([i for i in items if i["from"] == mine]) if dev else None,
                                  "free": disk.free, "disk": disk.total},
                                 headers={"Cache-Control": "no-store"})

    async def api_check(self, request):
        """Which of these files (by name and size) this device has already backed up."""
        dev = self.pairing.require(request)
        if not same_origin(request):
            raise web.HTTPForbidden(text="Cross-site request refused.")
        try:
            files = (await request.json())["files"]
            if not isinstance(files, list) or len(files) > MAX_CHECK:
                raise ValueError
            wanted = [(str(f["name"]), int(f["size"])) for f in files]
        except Exception:
            return web.json_response({"error": f'Send {{"files": [{{"name": ..., "size": ...}}]}}, at most {MAX_CHECK}'},
                                     status=400)
        index = await asyncio.to_thread(BackupIndex, self.folder, dev.id if dev else "host")
        have = await asyncio.to_thread(lambda: [index.find(n, s) is not None for n, s in wanted])
        return web.json_response({"have": have})

    async def api_backup(self, request):
        """Back up one photo or video. ?modified=<ms> is the file's date on the phone."""
        dev = self.pairing.require(request)
        if not same_origin(request):
            raise web.HTTPForbidden(text="Cross-site request refused.")
        if not request.content_type.startswith("multipart/"):
            return web.json_response({"error": "Send the file as multipart/form-data"}, status=415)
        self._ensure()
        base = self._own_folder(dev)
        os.makedirs(base, exist_ok=True)
        if request.content_length is not None and \
                request.content_length > shutil.disk_usage(self.folder).free - KEEP_FREE_BYTES:
            return web.json_response({"error": "The home drive is full. Free up space on the host first."}, status=507)
        reader = await request.multipart()
        part = await reader.next()
        while part is not None and part.filename is None:
            await part.release()
            part = await reader.next()
        if part is None:
            return web.json_response({"error": "No file in the request"}, status=400)
        name = clean_filename(part.filename)
        tmp = os.path.join(base, f".{secrets.token_hex(6)}.part")         # hidden until it's complete
        try:
            size, sha = await self._receive(part, tmp)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=413)
        except OSError as e:
            return web.json_response({"error": f"Couldn't save {name}: {e.strerror or e}"}, status=500)

        key = dev.id if dev else "host"
        async with self._locks.setdefault(key, asyncio.Lock()):
            index = await asyncio.to_thread(BackupIndex, self.folder, key)
            same = await asyncio.to_thread(index.find, None, None, sha)
            if same:                                       # already on the drive under another name
                os.remove(tmp)
                return web.json_response({**same, "duplicate": True})
            t = await asyncio.to_thread(taken_at, tmp, request.query.get("modified"))
            folder = os.path.join(base, month_folder(t))
            os.makedirs(folder, exist_ok=True)
            target = self._unique(folder, name)
            os.replace(tmp, target)
            os.utime(target, (t, t))                       # the drive sorts by when it was taken
            if await asyncio.to_thread(sha256_of, target) != sha:    # read it back: what's on disk is what was sent
                send_to_trash(target)
                return web.json_response({"error": f"{name} didn't save correctly. Try again."}, status=500)
            entry = {"path": os.path.relpath(target, self.folder).replace(os.sep, "/"), "name": part.filename,
                     "size": size, "sha256": sha, "taken": t, "at": time.time()}
            await asyncio.to_thread(index.add, entry)
        log.info("Backed up %s from %s", entry["path"], dev.name if dev else "this PC")
        return web.json_response({**entry, "duplicate": False}, status=201)

    async def api_thumb(self, request):
        self.pairing.require(request)
        try:
            path = self.resolve(request.match_info["path"])
        except NotFound:
            raise web.HTTPNotFound(text="No such file")
        kind = kind_of(path)
        if kind not in ("image", "video"):
            raise web.HTTPNotFound(text="Only photos and videos have thumbnails")
        make = thumbnail if kind == "image" else video_thumbnail
        thumb = await asyncio.to_thread(make, self.folder, path, request.match_info["path"])
        if thumb is None:
            # the page shows the full image, or grabs a frame from the video and sends it (api_thumb_sent)
            raise web.HTTPNotFound(text="No thumbnail yet")
        return web.FileResponse(thumb, headers={"Cache-Control": "private, max-age=86400",
                                                "Content-Type": "image/jpeg", "X-Content-Type-Options": "nosniff"})

    async def api_thumb_sent(self, request):
        """A paired browser grabbed a frame from a video that has no thumbnail yet; keep it for everyone."""
        self.pairing.require(request)
        if not same_origin(request):
            raise web.HTTPForbidden(text="Cross-site request refused.")
        try:
            path = self.resolve(request.match_info["path"])
        except NotFound:
            raise web.HTTPNotFound(text="No such file")
        if kind_of(path) != "video":
            raise web.HTTPBadRequest(text="Only videos take a sent thumbnail")
        if request.content_length is not None and request.content_length > MAX_SENT_THUMB:
            raise web.HTTPRequestEntityTooLarge(max_size=MAX_SENT_THUMB, actual_size=request.content_length)
        data = await request.content.read(MAX_SENT_THUMB + 1)
        try:
            await asyncio.to_thread(save_sent_thumbnail, self.folder, path, request.match_info["path"], data)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"ok": True}, status=201)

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
        self.shares.forget(request.match_info["path"])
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
