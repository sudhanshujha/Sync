"""Home drive: backing a phone's photos up to the host, skipping what's already there, and thumbnails."""

import asyncio
import io
import os
import time
from unittest import mock

import aiohttp
import pytest

from app.core import pairing as pairing_mod
from app.services.files import drive
from test_home import PHONE, remote, start

PIL = pytest.importorskip("PIL.Image")


def jpeg(color=(200, 30, 30), taken=None, size=(800, 600)):
    im = PIL.new("RGB", size, color)
    exif = PIL.Exif()
    if taken:
        exif.get_ifd(0x8769)[36867] = taken                 # DateTimeOriginal
    out = io.BytesIO()
    im.save(out, "JPEG", exif=exif.tobytes())
    return out.getvalue()


async def pair(client, name="My iPhone"):
    code = (await (await client.post("/api/pair/code", json={})).json())["code"]
    r = await client.post("/api/pair", json={"code": code, "name": name}, headers=PHONE)
    assert r.status == 200


async def backup(client, data, name, modified=None, headers=PHONE):
    form = aiohttp.FormData()
    form.add_field("file", data, filename=name, content_type="application/octet-stream")
    q = f"?modified={modified}" if modified is not None else ""
    r = await client.post("/api/drive/backup" + q, data=form, headers=headers)
    return r.status, (await r.json() if r.content_type == "application/json" else await r.text())


def test_back_up_skip_repeats_and_free_up_space(tmp_path):
    async def go():
        with mock.patch.object(pairing_mod, "is_local", remote):
            client, manager, pairing, files = await start(tmp_path)
            try:
                photo = jpeg(taken="2024:07:15 18:30:00")
                status, body = await backup(client, photo, "IMG_0001.JPG")
                assert status == 403                                    # not paired: nothing saved
                await pair(client)

                status, saved = await backup(client, photo, "IMG_0001.JPG")
                assert status == 201 and not saved["duplicate"]
                assert saved["path"] == "From My iPhone/2024-07/IMG_0001.JPG"      # sorted by the photo's own date
                on_disk = tmp_path / "Shared" / "From My iPhone" / "2024-07" / "IMG_0001.JPG"
                assert on_disk.read_bytes() == photo
                assert time.localtime(on_disk.stat().st_mtime)[:3] == (2024, 7, 15)

                video = os.urandom(200_000)
                may_2023 = int(time.mktime((2023, 5, 2, 9, 0, 0, 0, 0, -1)) * 1000)
                status, saved_v = await backup(client, video, "clip.mov", modified=may_2023)
                assert status == 201 and saved_v["path"] == "From My iPhone/2023-05/clip.mov"   # no EXIF: phone's date

                r = await client.post("/api/drive/check", headers=PHONE, json={"files": [
                    {"name": "IMG_0001.JPG", "size": len(photo)}, {"name": "img_0001.jpg", "size": len(photo)},
                    {"name": "IMG_0001.JPG", "size": len(photo) + 1}, {"name": "clip.mov", "size": len(video)},
                    {"name": "new.jpg", "size": 10}]})
                assert (await r.json())["have"] == [True, True, False, True, False]

                status, again = await backup(client, photo, "renamed copy.jpg")         # same bytes, new name
                assert status == 200 and again["duplicate"] and again["path"] == saved["path"]
                assert len(list((tmp_path / "Shared" / "From My iPhone").rglob("*.*"))) == 2    # no second copy, no .part

                summary = await (await client.get("/api/drive/summary", headers=PHONE)).json()
                assert summary["mine"] == {"items": 2, "photos": 1, "videos": 1, "bytes": len(photo) + len(video)}
                assert summary["free"] > 0 and summary["all"]["items"] == 2

                on_disk.unlink()                                        # deleted on the host: back it up again
                r = await client.post("/api/drive/check", headers=PHONE,
                                      json={"files": [{"name": "IMG_0001.JPG", "size": len(photo)}]})
                assert (await r.json())["have"] == [False]

                for bad in ({"files": "x"}, {"nope": 1}, {"files": [{"name": "a"}]}):
                    assert (await client.post("/api/drive/check", headers=PHONE, json=bad)).status == 400
                evil = {**PHONE, "Origin": "http://evil.example"}
                assert (await client.post("/api/drive/check", headers=evil, json={"files": []})).status == 403
                assert (await backup(client, photo, "x.jpg", headers=evil))[0] == 403
            finally:
                await client.close()
                manager.stop_all()
    asyncio.run(go())


def test_thumbnails_and_paging(tmp_path):
    async def go():
        with mock.patch.object(pairing_mod, "is_local", remote):
            client, manager, pairing, files = await start(tmp_path)
            try:
                await pair(client)
                for i in range(5):
                    await backup(client, jpeg((i * 40, 100, 100), size=(1600, 1200)), f"IMG_{i}.JPG")
                page = await (await client.get("/api/files?limit=2&offset=1", headers=PHONE)).json()
                assert page["total"] == 5 and len(page["items"]) == 2
                assert (await client.get("/api/files?limit=x", headers=PHONE)).status == 400

                path = page["items"][0]["path"]
                r = await client.get("/files/thumb/" + path, headers=PHONE)
                assert r.status == 200 and r.headers["Content-Type"] == "image/jpeg"
                thumb = PIL.open(io.BytesIO(await r.read()))
                assert max(thumb.size) == drive.THUMB_PX
                cached = list((tmp_path / "Shared" / ".wavelength" / "thumbs").iterdir())
                assert len(cached) == 1                                  # made once, then served from the cache
                await client.get("/files/thumb/" + path, headers=PHONE)
                assert len(list((tmp_path / "Shared" / ".wavelength" / "thumbs").iterdir())) == 1

                listing = await (await client.get("/api/files", headers=PHONE)).json()
                assert not any(".wavelength" in i["path"] for i in listing["items"])    # the drive's own files stay hidden
                assert (await client.get("/files/raw/.wavelength/backup-x.json", headers=PHONE)).status == 404
                assert (await client.get("/files/thumb/nope.jpg", headers=PHONE)).status == 404
            finally:
                await client.close()
                manager.stop_all()
    asyncio.run(go())


def test_taken_at_falls_back(tmp_path):
    p = tmp_path / "a.bin"
    p.write_bytes(b"not an image")
    ms = int(time.mktime((2022, 1, 9, 12, 0, 0, 0, 0, -1)) * 1000)
    assert time.localtime(drive.taken_at(str(p), ms))[:2] == (2022, 1)
    assert abs(drive.taken_at(str(p), "junk") - time.time()) < 5
    assert abs(drive.taken_at(str(p), 1000) - time.time()) < 5                    # 1970: not believable
