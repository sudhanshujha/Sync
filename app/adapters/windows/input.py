"""Move the pointer, click, scroll, type and press media keys on Windows, for the phone remote, with SendInput."""

import ctypes
from ctypes import wintypes

_user32 = ctypes.WinDLL("user32", use_last_error=True)
ULONG_PTR = ctypes.c_size_t
MOUSE, KEYBOARD = 0, 1
MOVE, LDOWN, LUP, RDOWN, RUP, WHEEL, HWHEEL = 0x1, 0x2, 0x4, 0x8, 0x10, 0x800, 0x1000
KEYUP, UNICODE = 0x2, 0x4
VK = {"enter": 0x0D, "tab": 0x09, "space": 0x20, "backspace": 0x08, "esc": 0x1B, "delete": 0x2E, "home": 0x24,
      "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
      **{c: ord(c.upper()) for c in "fkmjlcvzawqtrnsx"}}
MODS = {"shift": 0x10, "ctrl": 0x11, "alt": 0x12, "cmd": 0x11}        # ⌘ on a phone means Ctrl on Windows
MEDIA = {"volup": 0xAF, "voldown": 0xAE, "mute": 0xAD, "playpause": 0xB3, "next": 0xB0, "prev": 0xB1}


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]


def _send(*inputs):
    arr = (INPUT * len(inputs))(*inputs)
    _user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _mouse(flags, dx=0, dy=0, data=0):
    return INPUT(MOUSE, _U(mi=MOUSEINPUT(int(dx), int(dy), ctypes.c_uint32(int(data)).value, flags, 0, 0)))


def _key(vk=0, scan=0, flags=0):
    return INPUT(KEYBOARD, _U(ki=KEYBDINPUT(vk, scan, flags, 0, 0)))


class WindowsInput:
    name = "Windows"

    def allowed(self):
        return True                     # Windows needs no permission (it can't type into apps run as admin)

    def how_to_allow(self):
        return ""

    def move(self, dx, dy):
        _send(_mouse(MOVE, dx, dy))

    def button(self, which, down):
        _send(_mouse((LDOWN if down else LUP) if which == "left" else (RDOWN if down else RUP)))

    def click(self, which="left", count=1):
        """count=2: the second click of a double-click; Windows spots doubles by timing, so it's just a click."""
        down, up = (LDOWN, LUP) if which == "left" else (RDOWN, RUP)
        _send(_mouse(down), _mouse(up))

    def scroll(self, dx, dy):
        if dy:
            _send(_mouse(WHEEL, data=-dy * 2))
        if dx:
            _send(_mouse(HWHEEL, data=dx * 2))

    def text(self, s):
        for unit in memoryview(s.encode("utf-16-le")).cast("H"):
            _send(_key(scan=unit, flags=UNICODE), _key(scan=unit, flags=UNICODE | KEYUP))

    def key(self, name, mods=()):
        mods = [MODS[m] for m in mods]
        _send(*[_key(m) for m in mods], _key(VK[name]), _key(VK[name], flags=KEYUP),
              *[_key(m, flags=KEYUP) for m in reversed(mods)])

    def media(self, name):
        _send(_key(MEDIA[name]), _key(MEDIA[name], flags=KEYUP))
