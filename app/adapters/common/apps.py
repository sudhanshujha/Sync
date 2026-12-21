"""Pure helpers about desktop programs: readable names and finding an app's main process."""

_FRIENDLY_NAMES = {
    "chrome.exe": "Google Chrome",
    "firefox.exe": "Firefox",
    "msedge.exe": "Microsoft Edge",
    "spotify.exe": "Spotify",
    "vlc.exe": "VLC",
}


def pick_root_pid(procs, exe):
    """procs: iterable of (pid, ppid, name). Returns the lowest pid named `exe` whose parent is not
    also `exe` (the app's main process; capturing its tree covers browser child processes), or None."""
    exe = exe.lower()
    matching = {pid: ppid for pid, ppid, name in procs if (name or "").lower() == exe}
    roots = sorted(pid for pid, ppid in matching.items() if ppid not in matching)
    return roots[0] if roots else None


def label_for(exe: str) -> str:
    """A readable name for a program: 'spotify.exe' -> 'Spotify'."""
    exe = exe.lower()
    if exe in _FRIENDLY_NAMES:
        return _FRIENDLY_NAMES[exe]
    stem = exe[:-4] if exe.endswith(".exe") else exe
    return stem[:1].upper() + stem[1:]
