"""Parse the output of `cam --metadata` (cam.log) into per-frame metadata."""
from __future__ import annotations

import re
from pathlib import Path

_FRAME_RE = re.compile(r"cam\d+-stream\d+ seq: (\d+)")
_KV_RE = re.compile(r"^\t(\w+) = (.*)$")
_STREAMS_RE = re.compile(r"configuring streams: (.*)$")
_STREAM_RE = re.compile(r"\((\d+)\) (\d+)x(\d+)-(\w+)")
_TUNING_RE = re.compile(r"Using tuning file (\S+)")
_ADDING_RE = re.compile(r"Adding camera '([^']+)'")
_USING_RE = re.compile(r"^Using camera (\S+) as cam0")


def _value(text: str):
    text = text.strip()
    if text.startswith("["):
        return [_value(v) for v in text.strip("[] ").split(",") if v.strip()]
    if text in ("true", "false"):
        return text == "true"
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


class CamLog:
    """Metadata of every frame in a cam.log, indexed by sequence number."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.frames: dict[int, dict] = {}
        self.streams: list[dict] = []
        self.tuning_by_camera: dict[str, str] = {}
        self.camera: str | None = None
        cur = None
        last_tuning = None
        for line in self.path.read_text(errors="replace").splitlines():
            m = _TUNING_RE.search(line)
            if m:
                last_tuning = m.group(1)
                continue
            m = _ADDING_RE.search(line)
            if m and last_tuning:
                self.tuning_by_camera[m.group(1)] = last_tuning
                continue
            m = _USING_RE.match(line)
            if m:
                self.camera = m.group(1)
                continue
            m = _STREAMS_RE.search(line)
            if m:
                self.streams = [
                    {"index": int(s[0]), "width": int(s[1]), "height": int(s[2]), "format": s[3]}
                    for s in _STREAM_RE.findall(m.group(1))
                ]
                continue
            m = _FRAME_RE.search(line)
            if m and not line.startswith("\t"):
                cur = self.frames.setdefault(int(m.group(1)), {})
                continue
            m = _KV_RE.match(line)
            if m and cur is not None:
                cur[m.group(1)] = _value(m.group(2))

    @property
    def sensor(self) -> str | None:
        """Sensor name (tuning file stem) of the camera used, e.g. 'imx766'."""
        t = self.tuning_by_camera.get(self.camera or "")
        return Path(t).stem if t else None

    def __getitem__(self, seq: int) -> dict:
        return self.frames[seq]

    def last_with(self, key: str, before: int) -> tuple[int, object] | None:
        """Most recent (seq, value) of `key` reported at a sequence < `before`."""
        best = None
        for seq in sorted(self.frames):
            if seq >= before:
                break
            if key in self.frames[seq]:
                best = (seq, self.frames[seq][key])
        return best

    def history(self, key: str, upto: int) -> list[tuple[int, object]]:
        return [(s, f[key]) for s, f in sorted(self.frames.items()) if s <= upto and key in f]

    def stream_size(self, fmt_prefix: str) -> tuple[int, int] | None:
        for s in self.streams:
            if s["format"].startswith(fmt_prefix):
                return s["width"], s["height"]
        return None
