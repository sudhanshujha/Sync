# Wavelength architecture: from "PC sound to browsers" to a device mesh

Status: Phase 1 is built (core, adapters, audio and system services, `/mesh`). Phases 2 to 5 are proposals.

## 1. Where we are

Wavelength 1.0 does one job well: a Windows PC captures its sound and streams it to browsers on the
same Wi-Fi. Every layer assumes that job:

| Part | File | Tied to audio because |
|---|---|---|
| Web server and the one `/ws` socket | `app/server.py` | The socket *is* a listener; its messages are `ping`, `prefs` |
| Fan-out queue | `app/hub.py` | Queue drops old *audio*; `format` messages are PCM rate and channels |
| Channels | `app/channels.py` | A channel is a sound source plus shared delay plus L/R roles |
| Sources | `app/sources.py`, `app/appcapture.py`, `app/winaudio.py` | Windows audio capture, mixed with the threading model |
| Listener page | `web/index.html` | One page, one job |
| Clock sync | inside the audio socket | Video, multi-room and anything timed will need it too |

What is missing for "all types of communication and devices":

- **No idea of a device.** A browser is an anonymous socket. Nothing knows "this is Sudhanshu's iPhone".
- **No trust.** Anyone on the Wi-Fi can listen. That is acceptable for sound, not for keyboard,
  files or camera.
- **One direction.** The PC only sends. A phone can't offer anything (its camera, its keyboard).
- **One kind of data.** Only timed audio. No files, no text or clipboard, no input events, no video.
- **One platform.** The sending side is Windows-only.

## 2. Target shape

```mermaid
flowchart TB
  subgraph Node["Wavelength node (one per device: Windows, Mac, Linux; later an Android app)"]
    direction TB
    subgraph Core["Core (knows nothing about sound or files)"]
      ID["Identity<br/>key pair, device ID = key fingerprint"]
      TRUST["Trust<br/>paired-device allowlist, permissions"]
      DISC["Discovery<br/>mDNS"]
      GW["Gateway<br/>HTTP + one WebSocket per peer,<br/>streams multiplexed on it"]
      CLOCK["Clock sync"]
      REG["Service registry"]
    end
    subgraph Services["Services (plug-ins)"]
      AUDIO["audio"]
      INPUT["input<br/>keyboard and mouse"]
      CLIP["clipboard / text"]
      FILES["files"]
      SYS["system<br/>CPU, RAM, disks"]
      MEDIA["screen, camera<br/>(WebRTC)"]
    end
    subgraph Adapters["Adapters (behind MediaSource, MediaSink, Transport)"]
      WIN["windows/<br/>WASAPI, SendInput, ..."]
      MAC["macos/<br/>ScreenCaptureKit, CGEvent, ..."]
      COMMON["common/<br/>tone, system info, fakes"]
      TRANS["transport/<br/>WebSocket, later WebRTC"]
    end
    Services --> Core
    Services -->|"only through the interfaces"| Adapters
  end
  Browser["Browser client<br/>(phone, Mac, TV, projector)"] <-->|"WebSocket, same protocol"| GW
  Other["Another node"] <-->|"WebSocket, same protocol"| GW
```

Three rules hold it together:

1. **The core never mentions a service by name.** Adding "camera" means adding a folder under
   `services/`, not editing the server.
2. **Nothing talks to an OS API, a library or a wire format directly. It goes through an adapter**
   (section 2.1). So the same service works on Windows and macOS, over WebSocket or WebRTC, and tests
   use fake adapters.
3. **Every service declares the trust it needs.** The core enforces that before a stream opens.

### 2.1 The Adapter pattern: one shape for every kind of media

Every kind of sharing is the same pipeline. Something produces frames, they travel, and something
consumes them:

```mermaid
flowchart LR
  SRC["Source adapter<br/>(wraps an OS API or library)"] --> XF["Transform adapters<br/>(optional: resample, encode, chunk)"]
  XF --> TX["Transport adapter<br/>(WebSocket, WebRTC, HTTP)"]
  TX -->|network| RX["Transport adapter"]
  RX --> SINK["Sink adapter<br/>(wraps an OS API, the browser, a file)"]
```

The core and the services only know three **target interfaces**. Each real API (the *adaptee*) is
wrapped once in an **adapter** that makes it look like one of them.

```python
@dataclass(frozen=True)
class MediaFormat:
    kind: str          # "audio" | "video" | "text" | "file" | "input" | "info"
    codec: str         # "pcm_s16le", "h264", "utf-8", "bytes", "input-events/1", "json"
    params: dict       # audio: {"rate": 48000, "channels": 2}; video: {"width":..., "fps":...}

@dataclass(frozen=True)
class Frame:
    kind: str
    ts: float | None   # server-clock ms for timed media; None for files, text, info
    data: bytes | dict
    meta: dict = field(default_factory=dict)   # e.g. {"seq": 12, "last": True} for file chunks

class MediaSink(ABC):            # consumes frames
    def open(self, fmt: MediaFormat) -> None: ...    # first, and again when the format changes
    def write(self, frame: Frame) -> None: ...
    def close(self) -> None: ...

class MediaSource(ABC):          # produces frames into a sink
    status: str                  # plain words for the UI: "Capturing Speakers", "Idle", "Error: ..."
    running: bool
    def start(self, sink: MediaSink) -> None: ...  # never blocks
    def stop(self, wait: bool = False) -> None: ... # safe to call twice

class Transport(ABC):            # moves messages to one peer
    def open_lane(self, policy="latest") -> Lane: ...   # one queue per stream: "latest" drops old
                                                         # media, "reliable" never drops
    async def run(self) -> None: ...                     # the send loop, taking turns between lanes
    async def close(self) -> None: ...
```

Because a source writes into a `MediaSink`, the pieces snap together: a `Fanout` (core) is a sink
that copies frames to many subscriber sinks, and a `Transform` is a sink that writes new frames into
the next sink. Encoders,
resamplers and file chunkers are transforms, so they are adapters too.

**Adapters we need, by kind of media**

| Kind | Source adapters (adaptee they wrap) | Sink adapters (adaptee) | Usual transport |
|---|---|---|---|
| audio | `WasapiLoopbackSource` (pyaudiowpatch), `AppLoopbackSource` (Windows process loopback), `ToneSource` (test), later `ScreenCaptureKitAudioSource` (macOS) | `BrowserAudioSink` (Web Audio, in JS), later `CoreAudioSink` (Mac app) | WebSocket, `latest` |
| info | `SystemInfoSource` (psutil, platform) | `JsonSink` (UI) | WebSocket, `reliable` |
| text | `ClipboardSource` (OS clipboard), `TextBoxSource` (browser) | `ClipboardSink`, `NotificationSink` | WebSocket, `reliable` |
| input | `BrowserTouchpadSource` (JS), `KeyboardHookSource` (desktop) | `SendInputSink` (Windows), `CGEventSink` (macOS) | WebSocket, `reliable` for keys, `latest` for mouse moves |
| file | `FileReaderSource` (disk, chunked) | `FileWriterSink` (downloads folder, resumable) | WebSocket, `reliable` |
| video | `ScreenSource` (DXGI / ScreenCaptureKit), `CameraSource` (OS camera, browser `getUserMedia`) | `VideoElementSink` (browser) | WebRTC, `latest` |

**Why this pays off**

- *New kind of media* means a new source adapter and a new sink adapter. The core, the transports
  and the trust checks don't change.
- *New OS* means new adapters for the same interfaces. `audio` on a Mac is
  `ScreenCaptureKitAudioSource` instead of `WasapiLoopbackSource`, and the audio service doesn't change.
- *New transport* means one adapter. Video moves to WebRTC without the camera code knowing.
- *Testing:* `FakeSource` and `FakeSink` let every service be tested on any machine, which is what
  `--test-tone` already does for audio.

**Choosing adapters at run time.** An `AdapterRegistry` holds factories keyed by
`(role, kind, name)`, for example `("source", "audio", "app-loopback")`. Each factory reports
`available()` on this machine, so a service can list only what works and show the reason for what
doesn't ("Per-app sound needs Windows 10 version 2004 or newer").

```python
registry.register("source", "audio", "everything", WasapiLoopbackSource, platforms={"win32"})
registry.register("source", "audio", "app", AppLoopbackSource, platforms={"win32"})
registry.register("source", "audio", "tone", ToneSource)              # every platform
registry.register("source", "info", "system", SystemInfoSource)

src = registry.create("source", "audio", channel.source["kind"], **channel.source)
```

**What stays in services.** Policy that is specific to one kind of media: audio's shared delay,
Left/Right roles and channels; file transfer's resume and "ask before saving". Services *compose*
adapters; they don't capture, encode or send anything themselves.

### 2.2 Services

A service is a Python class with a small interface. It wires adapters together and adds the
policy for one kind of media:

```python
class Service:
    name = "audio"            # also the protocol name
    version = 1
    trust = Trust.GUEST       # GUEST: anyone on the Wi-Fi; PAIRED: allowlisted devices only

    def describe(self) -> dict:          # what this node offers, sent in the hello message
    async def open(self, stream, params) # a peer opened a stream to this service
    def on_text(self, stream, msg)       # JSON message on that stream
    def on_binary(self, stream, data)    # binary frame on that stream
    def close(self, stream)
    def routes(self) -> list             # optional extra HTTP routes (control page API)
```

For example, the audio service, when a browser opens a stream to a channel, does this:
`registry.create("source", "audio", ...)`, then `ResampleTransform` if needed, then the peer's
`Transport` with policy `latest`. Its own code is only channels, shared delay and L/R roles.

Planned services and the trust each needs:

| Service | What it does | Trust | Media path |
|---|---|---|---|
| `audio` | today's sound streaming, channels, sync, L/R | guest to listen, local to manage | WebSocket binary |
| `system` | name, OS, CPU, RAM, disks, battery for the combined inventory | paired | JSON |
| `clipboard` | send text or a link to another device | paired | JSON |
| `input` | phone or laptop as keyboard and touchpad for another device | paired, plus "ask" each session | JSON (small, frequent) |
| `files` | send files, browse a shared folder | paired | WebSocket binary, chunked, resumable |
| `screen`, `camera` | show one device's screen or camera on another | paired, plus "ask" | WebRTC (core only relays signalling) |
| `compute` | run a job on the fastest free device | paired | later |

### 2.3 Protocol: one socket per peer, many streams

Today each listener opens `/ws` and gets audio. The new gateway accepts one socket at `/mesh` and
multiplexes streams over it, so a phone can listen to audio *and* act as a keyboard over one connection.

Text frames are JSON with an envelope:

```json
{"s": 3, "type": "prefs", "delay": 120}
```

- `s`: stream number, chosen by whoever opens the stream. `0` is the core's own control stream.
- A stream starts with `{"s":0,"type":"open","stream":3,"svc":"audio","params":{...}}` and the node
  answers `opened` or `error`. The full message list is in `app/core/protocol.py`.
- Core messages on stream 0: `hello` (device ID, name, version, the services it offers),
  `open` / `opened` / `close` / `error`, and clock `ping` / `pong`.

Binary frames start with a 4-byte header: version (1 byte), flags (1 byte), stream number
(2 bytes, little-endian). The rest belongs to the service. Audio keeps its 8-byte timestamp then PCM.

Each stream declares how its queue behaves when the other side is slow:

- `latest`: drop the oldest frames (audio, video, mouse moves). Never builds delay.
- `reliable`: never drop; slow the sender instead (files, clipboard, key presses).

The old `/ws` endpoint stays and maps onto an audio stream, so existing pages and bookmarks keep working.

This socket is one `Transport` adapter (`WebSocketTransport`). A `WebRTCTransport` adapter implements
the same interface for video later; the core relays its signalling messages on stream 0.

### 2.4 Identity and trust

As in the PRD (SEC-1 to SEC-12 and the device allowlist):

- Each node makes a key pair on first run and keeps it in the OS secure store.
  **Device ID = fingerprint of the public key.** Not a MAC, IP or a name the device claims.
- **Pairing** happens in person: scan a QR code shown on one device, confirm a 6-digit code on both.
  The result is an entry in the allowlist: `{device_id, name, public_key, permissions, paired_at}`.
- Node to node: mutual TLS with pinned keys. Browser to node: the browser keeps a key in IndexedDB
  (WebCrypto, non-extractable) and signs a challenge in `hello`; the node checks it against the allowlist.
- Unpaired browsers stay guests: they can do only what `trust = GUEST` services allow (today: listen).
- The control page stays local-only, as now.

### 2.5 Mapping today's code onto adapters

| Today | Becomes | Pattern role |
|---|---|---|
| `sources.Source` base class (thread, start/stop, stamping) | `adapters/base.py`: `ThreadedSource(MediaSource)` | shared adapter base |
| `sources.LoopbackSource` (pyaudiowpatch) | `adapters/windows/wasapi.py`: `WasapiLoopbackSource` | adapter for WASAPI |
| `appcapture.py` | `adapters/windows/app_loopback.py`: `AppLoopbackSource` | adapter for process loopback |
| `sources.ToneSource` | `adapters/common/tone.py`: `ToneSource` | adapter (test) |
| `winaudio.SpeakerMute` | `adapters/windows/speaker.py`: `SpeakerControl` (interface `OutputControl`) | adapter for pycaw |
| `hub.Listener` queue and send loop | `core/peer.py` plus `adapters/transport/websocket.py` | transport adapter |
| `hub.Hub` fan-out | `core/fanout.py`: one source to many transports | core |
| `make_source_factory` | `AdapterRegistry` | factory and registry |
| `channels.py`, `roles.py` | `services/audio/` | service policy |
| listener page Web Audio code | `web/adapters/audio-sink.js`: `BrowserAudioSink` | sink adapter (browser) |

The browser follows the same pattern in JavaScript: one sink or source adapter per kind of media
(`audio-sink.js`, later `touchpad-source.js`, `video-sink.js`), all behind one connection object.

### 2.6 Clients

- **Browser client.** Works on anything with a browser: iPhone, Mac, TV, projector. The listener
  page becomes one of several views: Listen, Keyboard and touchpad, Send, Devices.
- **Node.** The Python app on Windows, macOS and Linux. Both sends and receives.
- **Later:** an Android app (for phone audio out and camera), a Mac menu-bar app.

## 3. New layout

```
app/
  media/                  the target interfaces: no OS code, no network code
    types.py              MediaFormat, Frame
    ports.py              MediaSource, MediaSink, Transform, Transport, OutputControl
    registry.py           AdapterRegistry: (role, kind, name) -> factory, with available() per platform
  adapters/               one adapter per adaptee
    base.py               ThreadedSource: thread, start/stop, timestamps
    common/               tone.py, system_info.py, resample.py, fake.py (tests)
    windows/              wasapi.py, app_loopback.py, speaker.py; later send_input.py, clipboard.py
    macos/                later: sck_audio.py, cg_event.py, clipboard.py
    transport/            websocket.py; later webrtc.py
  core/
    gateway.py            HTTP app, security middleware (host check, same-origin, local-only), /mesh and /ws
    peer.py               one connected peer: its streams, each with a latest or reliable queue
    protocol.py           envelope, binary header, validation
    fanout.py             one source to many transports
    services.py           service base class and registry
    clock.py              clock-sync ping/pong
    identity.py, trust.py, discovery.py      (phase 2)
  services/
    audio/                channels, shared delay, L/R roles, /control API
    system/               this node's inventory
    input/, clipboard/, files/               (phase 3)
web/
  index.html              listener page (later: a shell with views)
  control.html
  adapters/audio-sink.js  later: touchpad-source.js, video-sink.js
```

## 4. Phases

Each phase is one pull request that leaves Wavelength working and its tests green.

**Phase 1: core and services, no change in behaviour.**
- Add `media/` (Frame, MediaFormat, the source, sink, transform and transport interfaces, and the
  adapter registry).
- Turn today's audio code into adapters: `WasapiLoopbackSource`, `AppLoopbackSource`, `ToneSource`,
  `SpeakerControl`, and `WebSocketTransport` for the send loop.
- Create `core/` (gateway, peer, protocol, fan-out, services, clock) and move channels and roles into
  `services/audio/`.
- Add the `/mesh` socket with the envelope protocol; keep `/ws` working through the audio service.
- Add the `system` service, built from a `SystemInfoSource` adapter (CPU, RAM, disks, battery), as
  the second service and the first proof that a new kind of media needs no core change. Show it on
  the control page. It is read-only and local-only until pairing exists, so it adds no risk.
- Tests: the existing 88 move with the code; new tests for the envelope, stream queues, the adapter
  registry, a contract test that every source adapter obeys `MediaSource` (start never blocks, stop
  is safe twice, status in plain words), and the system service.

**Phase 2: identity, pairing, allowlist, discovery.**
- Key pair and device ID, QR plus 6-digit pairing, allowlist file, browser keys, mDNS discovery.
- Devices page: paired devices, what each offers, remove a device.
- The combined inventory across paired nodes (the `system` service of each).

**Phase 3: control services.**
- `input`: phone or laptop as keyboard and touchpad (Windows first, then macOS).
- `clipboard`: send text and links.
- `files`: send files between devices.

**Phase 4: media over WebRTC.**
- `screen` and `camera`: new source and sink adapters plus a `WebRTCTransport` adapter, with the
  core relaying WebRTC signalling.

**Phase 5: more platforms.**
- macOS node: only new adapters (`ScreenCaptureKitAudioSource`, `CGEventSink`, clipboard), no new
  services. Then an Android app and packaged installers.

## 5. What we will not build ourselves

Use proven pieces instead of writing them: WebRTC for video and camera, the OS secure store for
keys, `zeroconf` for mDNS, and the `cryptography` package for keys and TLS. Look at KDE Connect,
LocalSend and Syncthing for proven protocol ideas before inventing new ones.
