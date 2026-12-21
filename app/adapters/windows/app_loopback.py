"""AppLoopbackSource: one program's sound, through Windows "process loopback" (no drivers needed). Windows only.

Captures one program's sound (its whole process tree) even while the speakers are muted.
"""

import ctypes
import logging
import os
import threading
import time
from ctypes import POINTER, byref, c_int32, c_uint32, c_uint64, c_void_p, wintypes

import comtypes
import psutil
from comtypes import COMMETHOD, GUID, HRESULT, COMObject, IUnknown

from ..base import RETRY_SECONDS, PcmSource
from ..common.apps import label_for, pick_root_pid
from ..common.pcm import Rechunker, is_silent
from .audio_sessions import coinit

RATE, CHANNELS, CHUNK_FRAMES = 48000, 2, 960

_LOOPBACK, _EVENTCALLBACK, _AUTOCONVERTPCM = 0x00020000, 0x00040000, 0x80000000
_BUFFER_SILENT = 0x2
_VT_BLOB = 65
_ACTIVATION_PROCESS_LOOPBACK = 1
_INCLUDE_TREE = 0

log = logging.getLogger("wavelength")


# ---------------------------------------------------------------- COM definitions

class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [("wFormatTag", wintypes.WORD), ("nChannels", wintypes.WORD),
                ("nSamplesPerSec", wintypes.DWORD), ("nAvgBytesPerSec", wintypes.DWORD),
                ("nBlockAlign", wintypes.WORD), ("wBitsPerSample", wintypes.WORD), ("cbSize", wintypes.WORD)]


class _BLOB(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.ULONG), ("pBlobData", c_void_p)]


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", wintypes.USHORT), ("r1", wintypes.WORD), ("r2", wintypes.WORD), ("r3", wintypes.WORD),
                ("blob", _BLOB)]


class _ACTIVATION_PARAMS(ctypes.Structure):
    _fields_ = [("ActivationType", c_int32), ("TargetProcessId", wintypes.DWORD),
                ("ProcessLoopbackMode", c_int32)]


_REFTIME = ctypes.c_longlong


class IAudioCaptureClient(IUnknown):
    _iid_ = GUID("{C8ADBD64-E71E-48a0-A4DE-185C395CD317}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetBuffer",
                  (["out"], POINTER(c_void_p), "ppData"), (["out"], POINTER(c_uint32), "pNumFramesToRead"),
                  (["out"], POINTER(wintypes.DWORD), "pdwFlags"), (["out"], POINTER(c_uint64), "pu64DevicePosition"),
                  (["out"], POINTER(c_uint64), "pu64QPCPosition")),
        COMMETHOD([], HRESULT, "ReleaseBuffer", (["in"], c_uint32, "NumFramesRead")),
        COMMETHOD([], HRESULT, "GetNextPacketSize", (["out"], POINTER(c_uint32), "pNumFramesInNextPacket")),
    ]


class IAudioClient(IUnknown):
    _iid_ = GUID("{1CB9AD4C-DBFA-4c32-B178-C2F568A703B2}")
    _methods_ = [
        COMMETHOD([], HRESULT, "Initialize", (["in"], c_int32, "ShareMode"), (["in"], wintypes.DWORD, "StreamFlags"),
                  (["in"], _REFTIME, "hnsBufferDuration"), (["in"], _REFTIME, "hnsPeriodicity"),
                  (["in"], POINTER(WAVEFORMATEX), "pFormat"), (["in"], POINTER(GUID), "AudioSessionGuid")),
        COMMETHOD([], HRESULT, "GetBufferSize", (["out"], POINTER(c_uint32), "pNumBufferFrames")),
        COMMETHOD([], HRESULT, "GetStreamLatency", (["out"], POINTER(_REFTIME), "phnsLatency")),
        COMMETHOD([], HRESULT, "GetCurrentPadding", (["out"], POINTER(c_uint32), "pNumPaddingFrames")),
        COMMETHOD([], HRESULT, "IsFormatSupported", (["in"], c_int32, "ShareMode"),
                  (["in"], POINTER(WAVEFORMATEX), "pFormat"), (["out"], POINTER(POINTER(WAVEFORMATEX)), "ppClosest")),
        COMMETHOD([], HRESULT, "GetMixFormat", (["out"], POINTER(POINTER(WAVEFORMATEX)), "ppDeviceFormat")),
        COMMETHOD([], HRESULT, "GetDevicePeriod", (["out"], POINTER(_REFTIME), "phnsDefault"),
                  (["out"], POINTER(_REFTIME), "phnsMinimum")),
        COMMETHOD([], HRESULT, "Start"),
        COMMETHOD([], HRESULT, "Stop"),
        COMMETHOD([], HRESULT, "Reset"),
        COMMETHOD([], HRESULT, "SetEventHandle", (["in"], wintypes.HANDLE, "eventHandle")),
        COMMETHOD([], HRESULT, "GetService", (["in"], POINTER(GUID), "riid"),
                  (["out"], POINTER(POINTER(IUnknown)), "ppv")),
    ]


class IActivateAudioInterfaceAsyncOperation(IUnknown):
    _iid_ = GUID("{72A22D78-CDE4-431D-B8CC-843A71199B6D}")
    _methods_ = [COMMETHOD([], HRESULT, "GetActivateResult", (["out"], POINTER(c_int32), "activateResult"),
                           (["out"], POINTER(POINTER(IUnknown)), "activatedInterface"))]


class IActivateAudioInterfaceCompletionHandler(IUnknown):
    _iid_ = GUID("{41D949AB-9862-444A-80F6-C261334DA5EB}")
    _methods_ = [COMMETHOD([], HRESULT, "ActivateCompleted",
                           (["in"], POINTER(IActivateAudioInterfaceAsyncOperation), "activateOperation"))]


class IAgileObject(IUnknown):
    _iid_ = GUID("{94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90}")
    _methods_ = []


class _ActivationHandler(COMObject):
    _com_interfaces_ = [IActivateAudioInterfaceCompletionHandler, IAgileObject]

    def __init__(self):
        super().__init__()
        self.done = threading.Event()
        self.client = None
        self.error = None

    def ActivateCompleted(self, operation):
        try:
            hr, unknown = operation.GetActivateResult()
            if hr < 0:
                self.error = f"activation failed (HRESULT 0x{hr & 0xFFFFFFFF:08X})"
            else:
                self.client = unknown.QueryInterface(IAudioClient)
        except Exception as e:
            self.error = str(e)
        finally:
            self.done.set()


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateEventW.restype = wintypes.HANDLE
_kernel32.CreateEventW.argtypes = [c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.WaitForSingleObject.restype = wintypes.DWORD
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

_activate = ctypes.WinDLL("Mmdevapi.dll").ActivateAudioInterfaceAsync
_activate.argtypes = [wintypes.LPCWSTR, POINTER(GUID), POINTER(_PROPVARIANT),
                      POINTER(IActivateAudioInterfaceCompletionHandler),
                      POINTER(POINTER(IActivateAudioInterfaceAsyncOperation))]
_activate.restype = HRESULT


def open_process_loopback(pid):
    """Start capturing process `pid` and its children as 48 kHz stereo int16.
    Returns (audio_client, capture_client, event_handle); the caller must CloseHandle(event)."""
    params = _ACTIVATION_PARAMS(_ACTIVATION_PROCESS_LOOPBACK, pid, _INCLUDE_TREE)
    prop = _PROPVARIANT()
    prop.vt = _VT_BLOB
    prop.blob.cbSize = ctypes.sizeof(params)
    prop.blob.pBlobData = ctypes.cast(ctypes.pointer(params), c_void_p)
    handler = _ActivationHandler()
    operation = POINTER(IActivateAudioInterfaceAsyncOperation)()
    _activate("VAD\\Process_Loopback", byref(IAudioClient._iid_), byref(prop),
              handler.QueryInterface(IActivateAudioInterfaceCompletionHandler), byref(operation))
    if not handler.done.wait(5):
        raise OSError("Windows didn't answer the capture request")
    if handler.error:
        raise OSError(handler.error)
    client = handler.client
    fmt = WAVEFORMATEX(1, CHANNELS, RATE, RATE * CHANNELS * 2, CHANNELS * 2, 16, 0)
    client.Initialize(0, _LOOPBACK | _EVENTCALLBACK | _AUTOCONVERTPCM, 2_000_000, 0, byref(fmt), None)
    event = _kernel32.CreateEventW(None, False, False, None)
    client.SetEventHandle(event)
    capture = client.GetService(byref(IAudioCaptureClient._iid_)).QueryInterface(IAudioCaptureClient)
    return client, capture, event


def find_app_pid(exe):
    procs = ((p.info["pid"], p.info["ppid"], p.info["name"]) for p in psutil.process_iter(["pid", "ppid", "name"]))
    return pick_root_pid(procs, exe)


def process_alive(pid, exe):
    try:
        return psutil.Process(pid).name().lower() == exe.lower()
    except psutil.Error:
        return False


def probe_app_capture():
    """(True, "") if per-app capture works on this PC, else (False, reason)."""
    result = [False, "the check didn't finish"]

    def check():
        initialised = coinit()
        try:
            client, capture, event = open_process_loopback(os.getpid())
            _kernel32.CloseHandle(event)
            del client, capture
            result[:] = [True, ""]
        except Exception as e:
            result[:] = [False, f"per-app capture isn't supported on this PC ({e})"]
        finally:
            if initialised:
                comtypes.CoUninitialize()

    thread = threading.Thread(target=check, name="probe-app-capture", daemon=True)
    thread.start()
    thread.join(10)
    return tuple(result)


class AppLoopbackSource(PcmSource):
    """Streams one program's sound. Waits for it to start, and follows it if it restarts."""

    def __init__(self, exe, find_pid=None):
        super().__init__()
        self.exe = exe.lower()
        self.label = label_for(self.exe)
        self.name = f"app-capture-{self.exe}"
        self._find_pid = find_pid or find_app_pid

    def run(self, stop):
        initialised = coinit()
        try:
            self.publish_format(RATE, CHANNELS)
            while not stop.is_set():
                pid = self._find_pid(self.exe)
                if pid is None:
                    self.status = f"Waiting for {self.label} to start"
                    stop.wait(RETRY_SECONDS)
                    continue
                try:
                    self._capture(pid, stop)
                except Exception as e:
                    self.status = f"Error: {e} (retrying)"
                    log.error("Capturing %s failed: %s. Retrying in %d s...", self.label, e, RETRY_SECONDS)
                    stop.wait(RETRY_SECONDS)
        finally:
            if initialised:
                comtypes.CoUninitialize()

    def _capture(self, pid, stop):
        client, capture, event = open_process_loopback(pid)
        chunker = Rechunker(CHUNK_FRAMES, CHANNELS)
        frame_bytes = CHANNELS * 2
        try:
            client.Start()
            self.status = f"Capturing {self.label}"
            log.info("Capturing %s (pid %d)", self.label, pid)
            next_check = time.monotonic() + RETRY_SECONDS
            while not stop.is_set():
                _kernel32.WaitForSingleObject(event, 200)
                while capture.GetNextPacketSize():
                    data, frames, flags, _, _ = capture.GetBuffer()
                    try:
                        if frames:
                            if flags & _BUFFER_SILENT or not data:
                                raw = bytes(frames * frame_bytes)
                            else:
                                raw = ctypes.string_at(data, frames * frame_bytes)
                            for chunk in chunker.feed(raw):
                                if not is_silent(chunk):    # quiet app: send nothing, like Everything does
                                    self.emit(stop, chunk)
                    finally:
                        capture.ReleaseBuffer(frames)
                if time.monotonic() >= next_check:
                    next_check = time.monotonic() + RETRY_SECONDS
                    if not process_alive(pid, self.exe):
                        log.info("%s closed; waiting for it to start again", self.label)
                        return
        finally:
            try:
                client.Stop()
            except Exception:
                pass
            _kernel32.CloseHandle(event)
