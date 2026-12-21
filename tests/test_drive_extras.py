"""The home drive's extras: video thumbnails, finding anything, and sharing a file with the party to view."""

import asyncio
import io
import os
import zipfile
from unittest import mock

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from app.core import pairing as pairing_mod
from app.core.door import Door
from app.core.pairing import Pairing
from app.services.files.drive import save_sent_thumbnail, thumb_path
from app.services.files.search import Index, read_text, snippet, words_of
from app.services.files.service import FilesService
from app.services.files.shares import Shares, how_to_show
from helpers import make_app

UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Safari/604.1"


def docx(path, text):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f"<w:document><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>")


def jpeg():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (64, 36), (200, 40, 40)).save(buf, "JPEG")
    return buf.getvalue()


def test_reading_text():
    assert words_of("  Goa  TRIP ") == ["goa", "trip"]
    assert snippet("a" * 100 + " the Goa plan " + "b" * 100, "goa").startswith("…")


def test_search_names_and_insides(tmp_path):
    (tmp_path / "From Riya").mkdir()
    (tmp_path / "From Riya" / "goa-trip.jpg").write_bytes(b"\xff\xd8")
    (tmp_path / "budget.txt").write_text("Flights 12000\nHotel in Goa 9000\n")
    docx(tmp_path / "plan.docx", "Day 2: beach in Goa &amp; dinner")
    (tmp_path / "other.txt").write_text("nothing here")
    files = FilesService(None, str(tmp_path))
    assert "beach in Goa & dinner" in read_text(str(tmp_path / "plan.docx"))
    res = Index().search(files.folder, files.listing(), "goa")
    names = [r["name"] for r in res["results"]]
    assert names[0] == "goa-trip.jpg" and set(names[1:]) == {"budget.txt", "plan.docx"}   # names rank first
    assert "Hotel in Goa" in next(r for r in res["results"] if r["name"] == "budget.txt")["snippet"]
    assert [r["name"] for r in Index().search(files.folder, files.listing(), "riya")["results"]] == ["goa-trip.jpg"]
    assert Index().search(files.folder, files.listing(), "goa hotel")["results"][0]["name"] == "budget.txt"
    assert Index().search(files.folder, files.listing(), "")["results"] == []


def test_shares():
    s = Shares()
    assert how_to_show("a.mp4") == "media" and how_to_show("b.docx") == "text" and how_to_show("c.exe") is None
    with pytest.raises(ValueError):
        s.add("c.exe", "/x/c.exe", "host", "The host")
    a = s.add("notes.txt", __file__, "d:1", "My iPhone")
    assert s.add("notes.txt", __file__, "d:1", "My iPhone") is a                # sharing twice keeps one
    with pytest.raises(PermissionError):
        s.remove(a.id, "d:2")
    s.remove(a.id, "host")                                                        # the host can stop any
    assert s.listing() == []


def test_sent_thumbnails(tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"\x00" * 100)
    with pytest.raises(ValueError):
        save_sent_thumbnail(str(tmp_path), str(video), "clip.mp4", b"<svg/>")
    out = save_sent_thumbnail(str(tmp_path), str(video), "clip.mp4", jpeg())
    assert out == thumb_path(str(tmp_path), str(video), "clip.mp4") and open(out, "rb").read(3) == b"\xff\xd8\xff"


def remote(request):
    return "X-Remote" not in request.headers


@pytest.fixture
def lan():
    with mock.patch.object(pairing_mod, "is_local", remote), \
         mock.patch("app.core.door.is_local", remote), \
         mock.patch("app.core.gateway.is_local", remote), \
         mock.patch("app.core.http.is_local", remote):
        yield


def test_phone_shares_a_file_with_the_party(lan, tmp_path):
    shared = tmp_path / "Shared"
    shared.mkdir()
    (shared / "Itinerary.docx").touch()
    docx(shared / "Itinerary.docx", "Saturday: ferry at 9")
    (shared / "page.html").write_text("<script>alert(1)</script>")
    (shared / "clip.mp4").write_bytes(b"\x00" * 2000)

    async def go():
        pairing = Pairing()
        door = Door("ask", home=lambda r: pairing.device_for(r) is not None)
        files = FilesService(pairing, str(shared), door)
        app, manager = make_app(asyncio.get_running_loop(), door=door, extra=[pairing, files])
        host = TestClient(TestServer(app))
        await host.start_server()
        url = host.make_url
        phone = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), headers={"X-Remote": "1", "User-Agent": UA})
        guest = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), headers={"X-Remote": "1"})
        try:
            code = (await (await host.post("/api/pair/code", json={})).json())["code"]
            await phone.post(url("/api/pair"), json={"code": code, "name": "My iPhone"})

            r = await phone.get(url("/api/files/search?q=ferry"))
            found = (await r.json())["results"]
            assert [f["name"] for f in found] == ["Itinerary.docx"] and "ferry at 9" in found[0]["snippet"]
            assert (await guest.get(url("/api/files/search?q=ferry"))).status == 403   # guests can't search

            r = await phone.post(url("/files/thumb/clip.mp4"), data=jpeg(), headers={"Content-Type": "image/jpeg"})
            assert r.status == 201
            r = await phone.get(url("/files/thumb/clip.mp4"))
            assert r.status == 200 and r.headers["Content-Type"] == "image/jpeg"
            r = await guest.post(url("/files/thumb/clip.mp4"), data=jpeg())
            assert r.status == 403

            r = await phone.get(url("/files/raw/page.html"))
            assert r.headers.get("Content-Security-Policy") == "sandbox"          # can't run on the host's address

            r = await phone.post(url("/api/shares"), json={"path": "Itinerary.docx"})
            share = await r.json()
            assert r.status == 201 and share["by"] == "My iPhone" and share["show"] == "text"

            assert (await guest.get(url("/api/shares"))).status == 403            # not in the party yet
            assert (await guest.get(url(share["url"]))).status == 403
            await guest.post(url("/api/knock"), json={"name": "Riya", "emoji": "🎸"})
            await host.post(f"/api/lobby/{door.lobby()['waiting'][0]['id']}/admit", json={})
            listed = (await (await guest.get(url("/api/shares"))).json())["shares"]
            assert [s["name"] for s in listed] == ["Itinerary.docx"] and not listed[0]["mine"]
            r = await guest.get(url(share["url"]))
            assert r.status == 200 and "ferry at 9" in await r.text()
            assert r.headers["Content-Type"].startswith("text/plain") and r.headers["Content-Security-Policy"] == "sandbox"
            assert r.headers["Content-Disposition"].startswith("inline")
            assert (await guest.post(url("/api/shares"), json={"path": "clip.mp4"})).status == 403   # guests can't share
            assert (await guest.post(url(f"/api/shares/{share['id']}/stop"), json={})).status == 403

            await phone.post(url(f"/api/shares/{share['id']}/stop"), json={})
            assert (await guest.get(url(share["url"]))).status == 404
        finally:
            await phone.close()
            await guest.close()
            await host.close()
            manager.stop_all()
    asyncio.run(go())
