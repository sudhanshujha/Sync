<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/logo-dark.png">
    <img src="docs/images/logo-light.png" alt="Wavelength" width="300">
  </picture>
</h1>

<p align="center">
  <b>Turn every phone, tablet and laptop in the house into a speaker for your Windows PC.</b><br>
  No app to install on them, just a web page. In sync, in stereo, up to 150% loud.
</p>

<p align="center">
  <a href="../../releases/latest"><b>⬇ Download Wavelength.exe</b></a>
  &nbsp;·&nbsp;
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-1ed760.svg" alt="License: MIT" align="center"></a>
</p>

<p align="center">
  <img src="docs/images/demo.gif" alt="The Wavelength listener page: live equalizer bars bounce with the music, then the volume is boosted to 150%" width="380">
</p>

| On your phone | On the PC |
| :---: | :---: |
| <img src="docs/images/listener-light.png" alt="Listener page in light mode, playing the Spotify channel" width="300"> | <img src="docs/images/control.png" alt="Control page with Spotify, VLC and Chrome channels and the silence switch on" width="440"> |

- **Live equalizer**: bars bounce with whatever is playing, and a glow pulses with the loudness.
- **Up to 150% volume** on each device, with a soft limiter so boosted sound doesn't crackle.
- **Several devices in sync**, and **stereo pairs**: two phones become the Left and Right speakers.
- **Channels per app**: Spotify in the living room, a VLC movie in the bedroom, from one PC.
- **Silent laptop**: mute the PC's own speakers while the app channels keep streaming.

## Download

Get **`Wavelength.exe`** from the [latest release](../../releases/latest) and double-click it.
It doesn't need Python or anything else. Windows 10 or 11.

The exe isn't code-signed, so the first time Windows may say *"Windows protected your PC"*:
click **More info → Run anyway**.

## 1. Start it on the PC

Double-click **`Wavelength.exe`**.

The window shows an address such as `http://192.168.1.23:8765` and a QR code.
Keep that window open: closing it (or pressing Ctrl+C) stops the sound.

**Running from source instead:** install Python 3.10+ from <https://www.python.org/downloads/>
(on the installer's first screen, **tick "Add python.exe to PATH"**), then double-click **`Start Wavelength.bat`**.
The first start takes a minute while it sets itself up.

## 2. Let it through Windows Firewall

The first time, Windows asks whether to allow Python (or Wavelength) on networks.
**Tick "Private networks" and click Allow.**

Your Wi-Fi must also be marked as private:
Settings > Network & internet > Wi-Fi > (your network) > Network profile type > **Private network**.

If other devices can't connect, check both of these first.

## 3. Listen on another device

On the phone, tablet or computer (connected to the **same Wi-Fi**):

- scan the QR code with the camera, **or**
- type the address from the window into the browser,

then tap the **play** button. Several devices can listen at the same time.

- **Volume**: changes only this device's volume. It goes up to 150%; the **150%** button jumps straight there and back.
- **Delay**: how far behind the PC the sound plays. Lower feels more "live"; higher stops stuttering on weak Wi-Fi.
  With **Auto** ticked, it goes up by itself when the sound stutters.

## 4. Channels: send different apps to different devices

On the PC, open **http://localhost:8765/control** (the window shows this link too).

- **Add a channel**: pick an app that's playing sound (Spotify, Chrome, VLC...) or *Everything*, give it a name, click Add.
- Each listener picks a channel at the top of their page. Several devices can share a channel.
- A channel only captures while someone is listening to it.
- Channels are saved, so they're still there next time.

## 5. Silence the laptop

On the control page, turn on **"Silence this laptop's speakers"**. The laptop goes quiet,
but **app channels keep streaming** to the other devices at full volume.

- *Everything* channels go silent while the laptop is muted, so use app channels for this.
- When Wavelength closes, the speakers are put back how they were. (If it ever crashes,
  unmute from the speaker icon in the Windows taskbar.)

## 6. Several devices, in sync — and stereo pairs

All devices on the same channel play **in sync**, so you can put phones or tablets in different rooms.

- **Two devices on one channel become a stereo pair automatically**: the first one plays the **Left**
  channel, the second the **Right**. Change it with **Speaker: Auto · Both · Left · Right** on each device.
- A channel uses one shared **delay**: the largest any of its devices needs. If one device is on weak Wi-Fi,
  the others wait for it a little.
- If one device sounds a bit early or late next to the others (Bluetooth speakers add their own delay),
  move its **Sync adjust** slider until they line up.

## Muting the PC's own speakers

Use the silence switch on the control page (see above). Without channels, if muting Windows also
silences the stream, turn the PC's volume down to its lowest setting instead.

## Known limits

- Phones may stop the sound when the screen locks. Keep the screen on, or tap the page to resume.
- How much delay you need depends on Wi-Fi quality. Connecting the PC by Ethernet cable helps a lot.
- Wavelength follows the PC's default output. If you switch outputs (say, to headphones), restart it.
- App channels capture a whole program: all Chrome tabs together, not one tab.
- The laptop can't play one app out loud while a different app streams to the phones; that would need
  a virtual audio driver, which Wavelength deliberately doesn't use.
- App channels need a recent Windows 10 or Windows 11. On older Windows, only *Everything* works.
- Sync is good to roughly 10 ms over Wi-Fi: a stereo pair sounds right, but it isn't studio-precise.

## For developers

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python wavelength.py
```

Options: `--port 9000` picks another port, and `--test-tone` streams two test-tone channels instead of the
PC's sound (it works on macOS and Linux too). `build-exe.bat` builds a single `dist\Wavelength.exe` with PyInstaller.

Tests:

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m playwright install chromium
.venv\Scripts\python -m pytest
```

The Windows audio tests play a quiet tone and briefly mute the speakers, so they only run when you set
`WAVELENGTH_AUDIO_TESTS=1`.

### Making a release

1. Bump `__version__` in `app/__init__.py` (for example to `1.0.1`) and commit.
2. Tag it with the same version and push the tag: `git tag v1.0.1` then `git push origin main v1.0.1`.

The **Release** workflow checks that the tag matches `__version__`, runs the tests, builds `Wavelength.exe`
with `build-exe.bat`, and publishes a GitHub Release with the `.exe` and a `.zip` attached.

## License

[MIT](LICENSE)
