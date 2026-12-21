"""Find anything on the home drive: file names, the device a file came from, and the words inside text files and
Word, Excel and PowerPoint files. Text is read once per version of a file and kept in memory, so the next search
is quick. Nothing leaves the host."""

import html
import os
import re
import time
import zipfile

TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log", ".xml", ".yml", ".yaml", ".ini", ".cfg",
            ".srt", ".vtt", ".html", ".htm", ".py", ".js", ".ts", ".css", ".java", ".c", ".cpp", ".h", ".sh", ".tex"}
OFFICE = {".docx": ("word/document.xml",), ".xlsx": ("xl/sharedStrings.xml",), ".pptx": ("ppt/slides/",)}
MAX_TEXT_FILE = 4 * 1024 * 1024
MAX_KEPT = 200_000              # characters of text kept per file
MAX_RESULTS = 60
TIME_BUDGET_S = 3.0             # a first search over a big drive stops here and says so


def words_of(query):
    return [w for w in re.split(r"\s+", str(query or "").lower().strip()) if w][:8]


def _office_text(path, ext):
    out = []
    with zipfile.ZipFile(path) as z:
        for name in sorted(z.namelist()):
            if any(name == p or (p.endswith("/") and name.startswith(p) and name.endswith(".xml")) for p in OFFICE[ext]):
                info = z.getinfo(name)
                if info.file_size > MAX_TEXT_FILE:
                    continue
                xml = z.read(name).decode("utf-8", "replace")
                xml = re.sub(r"</(w:p|a:p|si)>", "\n", xml)
                out.append(html.unescape(re.sub(r"<[^>]+>", "", xml)))
    return "\n".join(out)


def read_text(path):
    """The searchable text of a file, or '' if it has none we can read."""
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in TEXT_EXT:
            if os.path.getsize(path) > MAX_TEXT_FILE:
                return ""
            with open(path, "rb") as f:
                text = f.read().decode("utf-8", "replace")
            if ext in (".html", ".htm", ".xml"):
                text = html.unescape(re.sub(r"<[^>]+>", " ", text))
            return text[:MAX_KEPT]
        if ext in OFFICE and os.path.getsize(path) <= 8 * MAX_TEXT_FILE:
            return _office_text(path, ext)[:MAX_KEPT]
    except (OSError, zipfile.BadZipFile, KeyError, ValueError):
        pass
    return ""


def snippet(text, word, width=70):
    i = text.lower().find(word)
    if i < 0:
        return ""
    start, end = max(0, i - width), min(len(text), i + len(word) + width)
    piece = re.sub(r"\s+", " ", text[start:end]).strip()
    return ("…" if start else "") + piece + ("…" if end < len(text) else "")


class Index:
    def __init__(self, clock=time.monotonic):
        self._text = {}             # (path, size, mtime) -> text
        self.clock = clock

    def text_of(self, folder, item):
        path = os.path.join(folder, *item["path"].split("/"))
        key = (item["path"], item["size"], item["modified"])
        if key not in self._text:
            if len(self._text) > 20000:
                self._text.clear()
            self._text[key] = read_text(path)
        return self._text[key]

    def search(self, folder, items, query):
        """Matches, best first: every word in the name ranks above words found only inside."""
        words = words_of(query)
        if not words:
            return {"results": [], "complete": True}
        started, complete, found = self.clock(), True, []
        for item in items:
            label = (item["name"] + " " + item["path"] + " " + (item.get("from") or "")).lower()
            if all(w in label for w in words):
                found.append((0, item, ""))
                continue
            if item["kind"] != "file":
                continue
            if self.clock() - started > TIME_BUDGET_S:
                complete = False
                continue
            text = self.text_of(folder, item)
            low = text.lower()
            if text and all(w in low or w in label for w in words):
                inside = next((w for w in words if w in low), words[0])
                found.append((1, item, snippet(text, inside)))
        found.sort(key=lambda f: f[0])
        return {"results": [{**item, "snippet": snip, "inName": rank == 0} for rank, item, snip in found[:MAX_RESULTS]],
                "total": len(found), "complete": complete}
