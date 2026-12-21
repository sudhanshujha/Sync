"""Move the pointer, click, scroll, type and press media keys on a Mac, for the phone remote.

Uses Apple's CoreGraphics (and AppKit for media keys) straight through ctypes, so nothing extra is installed.
macOS only lets an app do this once the person allows it in System Settings → Privacy & Security →
Accessibility; until then the events are silently dropped, so `allowed()` checks first.
"""

import ctypes
import ctypes.util
import time

_cg = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreGraphics") or
                              "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
_as = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")


class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class CGRect(ctypes.Structure):
    _fields_ = [("origin", CGPoint), ("size", CGSize)]


_p = ctypes.c_void_p
_cg.CGEventCreate.restype, _cg.CGEventCreate.argtypes = _p, [_p]
_cg.CGEventGetLocation.restype, _cg.CGEventGetLocation.argtypes = CGPoint, [_p]
_cg.CGEventCreateMouseEvent.restype = _p
_cg.CGEventCreateMouseEvent.argtypes = [_p, ctypes.c_uint32, CGPoint, ctypes.c_uint32]
_cg.CGEventCreateKeyboardEvent.restype = _p
_cg.CGEventCreateKeyboardEvent.argtypes = [_p, ctypes.c_uint16, ctypes.c_bool]
_cg.CGEventCreateScrollWheelEvent2.restype = _p            # the non-variadic one: safe to call from ctypes
_cg.CGEventCreateScrollWheelEvent2.argtypes = [_p, ctypes.c_uint32, ctypes.c_uint32,
                                               ctypes.c_int32, ctypes.c_int32, ctypes.c_int32]
_cg.CGEventKeyboardSetUnicodeString.argtypes = [_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_uint16)]
_cg.CGEventSetIntegerValueField.argtypes = [_p, ctypes.c_uint32, ctypes.c_int64]
_cg.CGEventSetFlags.argtypes = [_p, ctypes.c_uint64]
_cg.CGEventPost.argtypes = [ctypes.c_uint32, _p]
_cg.CGGetActiveDisplayList.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32)]
_cg.CGDisplayBounds.restype, _cg.CGDisplayBounds.argtypes = CGRect, [ctypes.c_uint32]
_cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
_cf.CFRelease.argtypes = [_p]
_as.AXIsProcessTrusted.restype = ctypes.c_bool

HID = 0                                   # kCGHIDEventTap
MOVED, LDOWN, LUP, RDOWN, RUP, LDRAG = 5, 1, 2, 3, 4, 6
CLICK_STATE = 1                           # kCGMouseEventClickState
PIXEL = 0                                 # kCGScrollEventUnitPixel
FLAGS = {"shift": 0x20000, "ctrl": 0x40000, "alt": 0x80000, "cmd": 0x100000}
KEYS = {"enter": 36, "tab": 48, "space": 49, "backspace": 51, "esc": 53, "delete": 117, "home": 115, "end": 119,
        "pageup": 116, "pagedown": 121, "left": 123, "right": 124, "down": 125, "up": 126,
        "f": 3, "k": 40, "m": 46, "j": 38, "l": 37, "c": 8, "v": 9, "z": 6, "a": 0, "w": 13, "q": 12, "t": 17,
        "r": 15, "n": 45, "s": 1, "x": 7}
MEDIA = {"volup": 0, "voldown": 1, "mute": 7, "playpause": 16, "next": 17, "prev": 18}   # NX_KEYTYPE_*


def _post(event):
    if event:
        _cg.CGEventPost(HID, event)
        _cf.CFRelease(event)


class MacInput:
    name = "macOS"

    def __init__(self):
        self.held = False

    def allowed(self):
        return bool(_as.AXIsProcessTrusted())

    def how_to_allow(self):
        return ("On this Mac, open System Settings → Privacy & Security → Accessibility and turn on the app that runs "
                "Wavelength (Terminal, or Wavelength). Then turn the phone remote off and on again.")

    def _where(self):
        ev = _cg.CGEventCreate(None)
        pt = _cg.CGEventGetLocation(ev)
        _cf.CFRelease(ev)
        return pt

    def _bounds(self):
        ids, n = (ctypes.c_uint32 * 16)(), ctypes.c_uint32()
        _cg.CGGetActiveDisplayList(16, ids, ctypes.byref(n))
        rects = [_cg.CGDisplayBounds(ids[i]) for i in range(n.value)] or [CGRect(CGPoint(0, 0), CGSize(1440, 900))]
        return (min(r.origin.x for r in rects), min(r.origin.y for r in rects),
                max(r.origin.x + r.size.width for r in rects) - 1, max(r.origin.y + r.size.height for r in rects) - 1)

    def move(self, dx, dy):
        pt = self._where()
        x0, y0, x1, y1 = self._bounds()
        pt = CGPoint(min(max(pt.x + dx, x0), x1), min(max(pt.y + dy, y0), y1))
        _post(_cg.CGEventCreateMouseEvent(None, LDRAG if self.held else MOVED, pt, 0))

    def button(self, which, down):
        pt = self._where()
        kind = (LDOWN if down else LUP) if which == "left" else (RDOWN if down else RUP)
        if which == "left":
            self.held = down
        _post(_cg.CGEventCreateMouseEvent(None, kind, pt, 0 if which == "left" else 1))

    def click(self, which="left", count=1):
        """count=2: the second click of a double-click (the first was its own click a moment ago)."""
        pt = self._where()
        down, up = (LDOWN, LUP) if which == "left" else (RDOWN, RUP)
        for kind in (down, up):
            ev = _cg.CGEventCreateMouseEvent(None, kind, pt, 0 if which == "left" else 1)
            _cg.CGEventSetIntegerValueField(ev, CLICK_STATE, count)
            _post(ev)

    def scroll(self, dx, dy):
        _post(_cg.CGEventCreateScrollWheelEvent2(None, PIXEL, 2, int(-dy), int(-dx), 0))

    def text(self, s):
        for ch in s:
            units = ch.encode("utf-16-le")
            buf = (ctypes.c_uint16 * (len(units) // 2)).from_buffer_copy(units)
            for down in (True, False):
                ev = _cg.CGEventCreateKeyboardEvent(None, 0, down)
                _cg.CGEventKeyboardSetUnicodeString(ev, len(buf), buf)
                _post(ev)

    def key(self, name, mods=()):
        code = KEYS[name]
        flags = sum(FLAGS[m] for m in mods)
        for down in (True, False):
            ev = _cg.CGEventCreateKeyboardEvent(None, code, down)
            if flags:
                _cg.CGEventSetFlags(ev, flags)
            _post(ev)

    def media(self, name):
        """Media keys aren't keyboard events on a Mac: they're NSEvent "system defined" events, made via AppKit."""
        objc = ctypes.cdll.LoadLibrary("/usr/lib/libobjc.dylib")
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/AppKit.framework/AppKit")
        objc.objc_getClass.restype, objc.objc_getClass.argtypes = _p, [ctypes.c_char_p]
        objc.sel_registerName.restype, objc.sel_registerName.argtypes = _p, [ctypes.c_char_p]
        make = ctypes.CFUNCTYPE(_p, _p, _p, ctypes.c_uint64, CGPoint, ctypes.c_uint64, ctypes.c_double,
                                ctypes.c_int64, _p, ctypes.c_int16, ctypes.c_int64, ctypes.c_int64)(
            ctypes.cast(objc.objc_msgSend, _p).value)
        get = ctypes.CFUNCTYPE(_p, _p, _p)(ctypes.cast(objc.objc_msgSend, _p).value)
        cls = objc.objc_getClass(b"NSEvent")
        sel = objc.sel_registerName(b"otherEventWithType:location:modifierFlags:timestamp:windowNumber:"
                                    b"context:subtype:data1:data2:")
        to_cg = objc.sel_registerName(b"CGEvent")
        code = MEDIA[name]
        for state in (0xA, 0xB):                  # key down, key up
            ev = make(cls, sel, 14, CGPoint(0, 0), state << 8, time.monotonic(), 0, None, 8,
                      (code << 16) | (state << 8), -1)
            cg = get(ev, to_cg)
            if cg:
                _cg.CGEventPost(HID, cg)          # owned by the NSEvent: not released here
