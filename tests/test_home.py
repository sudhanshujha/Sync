"""Pairing (Home devices) and the shared Photos & files folder."""

import asyncio
import json
import os
from unittest import mock

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from app.core import pairing as pairing_mod
from app.core.door import Door
from app.core.pairing import COOKIE, MAX_TRIES, Pairing
from app.core.trust import GUEST, LOCAL, PAIRED
from app.services.files.service import FilesService, clean_filename, kind_of
from helpers import make_app

UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Version/18.0 Mobile Safari/604.1"


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


# ---- pairing on its own

def test_pairing_with_the_right_code():
    clock = Clock()
    p = Pairing(now=clock)
    code = p.start_code()["code"]
    assert len(code) == 6 and code.isdigit()
    dev, key = p.pair(code[:3] + " " + code[3:], "My iPhone", UA, "10.0.0.2")
    assert dev.name == "My iPhone" and dev.kind == "iPhone · Safari" and len(key) > 30
    assert dev.key_hash != key                               # only a hash is kept
    clock.t += 2
    with pytest.raises(PermissionError):                     # a code pairs one device
        p.pair(code, "Second", UA, "10.0.0.3")


def test_wrong_codes_use_the_code_up():
    clock = Clock()
    p = Pairing(now=clock)
    code = p.start_code()["code"]
    wrong = "000000" if code != "000000" else "111111"
    for i in range(MAX_TRIES):
        clock.t += 2
        with pytest.raises(PermissionError) as err:
            p.pair(wrong, "X", UA, "10.0.0.9")
    assert "Too many" in str(err.value)
    clock.t += 2
    with pytest.raises(PermissionError):                     # even the right code is dead now
        p.pair(code, "X", UA, "10.0.0.9")


def test_codes_run_out_and_guessing_is_slowed():
    clock = Clock()
    p = Pairing(now=clock)
    code = p.start_code()["code"]
    p_wrong = "000000" if code != "000000" else "111111"
    with pytest.raises(PermissionError):
        p.pair(p_wrong, "X", UA, "10.0.0.5")
    with pytest.raises(PermissionError) as err:              # straight away again: too fast
        p.pair(code, "X", UA, "10.0.0.5")
    assert "fast" in str(err.value)
    clock.t += pairing_mod.CODE_SECONDS + 1
    with pytest.raises(PermissionError) as err:
        p.pair(code, "X", UA, "10.0.0.6")
    assert "run out" in str(err.value)


def test_paired_devices_are_saved_and_can_be_unpaired(tmp_path):
    path = str(tmp_path / "devices.json")
    p = Pairing(path)
    dev, key = p.pair(p.start_code()["code"], "Lenovo", "Windows NT 10.0 Chrome/120", "10.0.0.8")
    saved = json.loads(open(path).read())
    assert key not in open(path).read() and saved["devices"][0]["name"] == "Lenovo"
    again = Pairing(path)
    assert [d.name for d in again.devices()] == ["Lenovo"]
    again.unpair(dev.id)
    assert Pairing(path).devices() == []


# ---- the shared folder

def test_names_are_cleaned():
    assert clean_filename("../../etc/passwd") == "passwd"
    assert clean_filename("..") == "file"
    assert clean_filename(".hidden") == "hidden"
    assert clean_filename('a:b*c?.jpg') == "a_b_c_.jpg"
    assert kind_of("IMG_1.HEIC") == "image" and kind_of("clip.MOV") == "video" and kind_of("a.pdf") == "file"


def remote(request):
    return "X-Remote" not in request.headers


async def start(tmp_path, door_mode="ask"):
    pairing = Pairing()
    files = FilesService(pairing, str(tmp_path / "Shared"))
    door = Door(door_mode, home=lambda r: pairing.device_for(r) is not None)
    app, manager = make_app(asyncio.get_running_loop(), door=door, extra=[pairing, files])
    client = TestClient(TestServer(app), cookie_jar=aiohttp.CookieJar(unsafe=True))
    await client.start_server()
    return client, manager, pairing, files


PHONE = {"X-Remote": "1", "User-Agent": UA}


def test_phone_pairs_sends_browses_and_streams(tmp_path):
    async def go():
        with mock.patch.object(pairing_mod, "is_local", remote):
            client, manager, pairing, files = await start(tmp_path)
            try:
                r = await client.get("/api/files", headers=PHONE)
                assert r.status == 403                                   # a guest sees nothing
                assert (await (await client.get("/api/me", headers=PHONE)).json())["paired"] is False

                code = (await (await client.post("/api/pair/code", json={})).json())["code"]
                r = await client.post("/api/pair", json={"code": code, "name": "My iPhone"}, headers=PHONE)
                assert r.status == 200 and COOKIE in r.cookies
                me = await (await client.get("/api/me", headers=PHONE)).json()
                assert me["paired"] and me["device"]["name"] == "My iPhone"
                assert pairing.trust_for(mock.Mock(headers=PHONE, cookies={COOKIE: r.cookies[COOKIE].value})) == PAIRED

                video = os.urandom(300_000)
                form = aiohttp.FormData()
                form.add_field("file", b"\xff\xd8photo", filename="IMG_0001.JPG", content_type="image/jpeg")
                form.add_field("file", video, filename="clip.mov", content_type="video/quicktime")
                r = await client.post("/api/files", data=form, headers=PHONE)
                saved = (await r.json())["saved"]
                assert r.status == 201 and [s["path"] for s in saved] == ["From My iPhone/IMG_0001.JPG",
                                                                         "From My iPhone/clip.mov"]

                listing = (await (await client.get("/api/files", headers=PHONE)).json())["items"]
                assert {i["path"] for i in listing} == {s["path"] for s in saved}
                assert all(i["from"] == "My iPhone" for i in listing)

                r = await client.get("/files/raw/From%20My%20iPhone/clip.mov", headers={**PHONE, "Range": "bytes=1000-1999"})
                assert r.status == 206 and await r.read() == video[1000:2000]       # videos can seek
                assert r.headers["Content-Type"] == "video/quicktime"

                for bad in ("../secret", "From%20My%20iPhone/../../x", "%2e%2e/x", ".hidden"):
                    assert (await client.get("/files/raw/" + bad, headers=PHONE)).status == 404

                r = await client.delete("/api/files/From%20My%20iPhone/IMG_0001.JPG", headers=PHONE)
                assert r.status == 200
                assert not os.path.exists(tmp_path / "Shared" / "From My iPhone" / "IMG_0001.JPG")

                pairing.unpair(me["device"]["id"])                        # the host unpairs it: locked out at once
                assert (await client.get("/api/files", headers=PHONE)).status == 403
            finally:
                await client.close()
                manager.stop_all()
    asyncio.run(go())


def test_a_device_cant_delete_another_devices_files(tmp_path):
    async def go():
        with mock.patch.object(pairing_mod, "is_local", remote):
            client, manager, pairing, files = await start(tmp_path)
            try:
                other = tmp_path / "Shared" / "From Lenovo"
                other.mkdir(parents=True)
                (other / "notes.txt").write_text("hi")
                code = (await (await client.post("/api/pair/code", json={})).json())["code"]
                await client.post("/api/pair", json={"code": code, "name": "My iPhone"}, headers=PHONE)
                r = await client.delete("/api/files/From%20Lenovo/notes.txt", headers=PHONE)
                assert r.status == 403 and (other / "notes.txt").exists()
                r = await client.delete("/api/files/From%20Lenovo/notes.txt")    # the host can
                assert r.status == 200
            finally:
                await client.close()
                manager.stop_all()
    asyncio.run(go())


def test_paired_devices_skip_the_door(tmp_path):
    async def go():
        with mock.patch.object(pairing_mod, "is_local", remote), \
             mock.patch("app.core.door.is_local", remote):
            client, manager, pairing, files = await start(tmp_path, door_mode="locked")
            try:
                assert (await (await client.get("/api/door", headers=PHONE)).json())["admitted"] is False
                code = (await (await client.post("/api/pair/code", json={})).json())["code"]
                await client.post("/api/pair", json={"code": code, "name": "My iPhone"}, headers=PHONE)
                assert (await (await client.get("/api/door", headers=PHONE)).json())["admitted"] is True
            finally:
                await client.close()
                manager.stop_all()
    asyncio.run(go())


def test_host_only_routes(tmp_path):
    async def go():
        client, manager, pairing, files = await start(tmp_path)
        try:
            r = await client.get("/api/qr.svg", params={"text": "http://192.168.1.5:8765/files#pair=123456"})
            assert r.status == 200 and (await r.read()).startswith(b"<svg")
            r = await client.get("/api/qr.svg", params={"text": "javascript:alert(1)"})
            assert r.status == 400
            r = await client.post("/api/pair/code", json={}, headers={"Origin": "http://evil.example"})
            assert r.status == 403
            r = await client.post("/api/pair", json={"code": "1", "name": "x"}, headers={"Origin": "http://evil.example"})
            assert r.status == 403
        finally:
            await client.close()
            manager.stop_all()
    asyncio.run(go())


def test_trust_levels():
    p = Pairing()
    with mock.patch.object(pairing_mod, "is_local", remote):
        guest = mock.Mock(headers={"X-Remote": "1"}, cookies={})
        host = mock.Mock(headers={}, cookies={})
        assert p.trust_for(guest) == GUEST and p.trust_for(host) == LOCAL
