# Wavelength for Android: host a party from your phone

The Android app plays your phone's sound on every phone, laptop and TV on the Wi-Fi. Guests join the same way as
with a laptop host: they scan a QR code and listen in their browser.

It runs the same Python server as the Windows and Mac hosts, inside the app ([Chaquopy](https://chaquo.com/chaquopy/)),
so the door, pairing, Photos & files, Speakers and Sync the room all work the same. The Kotlin side:

| File | What it does |
| --- | --- |
| `CaptureBridge.kt` | Records what the phone plays (Android 10+ playback capture), 48 kHz stereo |
| `HostService.kt` | Keeps the party running with the screen off, and runs the server on port 8765 |
| `MainActivity.kt` | The Start screen, then the host panel (the control page, in a WebView) |

The Python side is `wavelength_android.py` and `app/adapters/android/` at the repo root. The build copies the
server and `web/` in from the repo root, so there is one copy to edit.

## Build

Needs Android Studio (or the Android SDK), JDK 17 or newer, and Python 3.12 on the build machine.

```bash
cd android
./gradlew assembleDebug -PbuildPython=/path/to/python3.12
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

With [uv](https://docs.astral.sh/uv/): `uv python install 3.12`, then pass `-PbuildPython=$(uv python find 3.12)`.

## Use

1. Open **Wavelength** and tap **Start the party**.
2. Allow the audio permission, then **Start now** when Android asks to share the screen. Only the sound is used.
3. Guests scan the QR code at the top of the host panel. Play music in any app.

## Limits

- Android 10 or newer. Apps can refuse to be captured: most music and video apps allow it, some (often
  streaming apps with DRM, such as Netflix) come through silent.
- The phone's own speaker keeps playing; it can't be silenced from Wavelength.
- Files guests send land in the app's own folder (Android/data/app.wavelength.android/files/Wavelength Shared),
  not in the phone's gallery yet.
