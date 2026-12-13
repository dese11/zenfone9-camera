"""RAW / processed frame I/O and a CPU emulation of the softisp statistics."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

KSAT = int(0.95 * 256)   # swstats_cpu.cpp kSaturationThreshold (= 243)


@dataclass
class RawFrame:
    data: np.ndarray      # uint8 (height, stride), the buffer as the GPU sees it
    width: int
    height: int
    stride: int
    order: str = "RGGB"   # SRGGB10_CSI2P

    @classmethod
    def load(cls, path: str | Path, width: int, height: int, order: str = "RGGB") -> "RawFrame":
        buf = np.fromfile(path, dtype=np.uint8)
        if buf.size % height:
            raise ValueError(f"{path}: size {buf.size} is not a multiple of height {height}")
        stride = buf.size // height
        if stride < width * 5 // 4:
            raise ValueError(f"{path}: stride {stride} too small for {width} px RAW10P")
        return cls(buf.reshape(height, stride), width, height, stride, order)

    def msb(self) -> np.ndarray:
        """8 MSBs of every pixel (height, width): what the GPU shader reads."""
        g = self.data[:, : self.width * 5 // 4].reshape(self.height, -1, 5)[:, :, :4]
        return g.reshape(self.height, self.width)

    def unpack10(self) -> np.ndarray:
        """Full 10-bit values (height, width) uint16."""
        g = self.data[:, : self.width * 5 // 4].reshape(self.height, -1, 5).astype(np.uint16)
        lsb = g[:, :, 4]
        out = np.empty((self.height, self.width // 4, 4), np.uint16)
        for i in range(4):
            out[:, :, i] = (g[:, :, i] << 2) | ((lsb >> (2 * i)) & 3)
        return out.reshape(self.height, self.width)


def load_processed(path: str | Path, width: int = 1024, height: int = 768) -> np.ndarray:
    """XRGB8888 (little endian: B, G, R, X bytes) -> RGB uint8 (h, w, 3)."""
    buf = np.fromfile(path, dtype=np.uint8)
    stride = buf.size // height
    img = buf.reshape(height, stride)[:, : width * 4].reshape(height, width, 4)
    return np.ascontiguousarray(img[:, :, 2::-1])


STATS_WINDOW_MODES = ("native", "output")
STATS_WINDOW_NOTE = "stats-window"


def native_output_size(width: int, height: int) -> tuple[int, int]:
    """DebayerEGL::sizes() max for a 4x2 pattern (RAW10 CSI2P)."""
    return (width - 2 * 4) & ~3, height & ~1


def stats_window(mode: str, raw_size: tuple[int, int],
                 out_size: tuple[int, int] = (1024, 768)) -> tuple[int, int, int, int]:
    """Statistics window of DebayerEGL for a given libcamera build.

    native - since a047afcf ("Gather statistics over the whole input"):
             Rectangle(nativeOutputSize_), the whole valid input.
    output - before that fix: Rectangle(output size) at (0, 0), i.e. the
             top-left output-size corner of the RAW frame.
    """
    if mode == "native":
        return (0, 0, *native_output_size(*raw_size))
    if mode == "output":
        return (0, 0, *out_size)
    raise ValueError(f"unknown stats window mode {mode!r}")


def session_stats_window_mode(cfg_dir: str | Path, default: str = "native") -> tuple[str, str]:
    """Stats window mode for the libcamera build that recorded a dataset.

    Looks for a one-word note file 'stats-window' ('native' or 'output')
    in the config directory and up to two levels above it (camera and
    session directories). Without a note the current libcamera ('native')
    is assumed. Returns (mode, where it came from).
    """
    d = Path(cfg_dir)
    for cand in (d, d.parent, d.parent.parent):
        note = cand / STATS_WINDOW_NOTE
        if note.is_file():
            words = note.read_text().split()
            mode = words[0].lower() if words else ""
            if mode not in STATS_WINDOW_MODES:
                raise ValueError(f"{note}: expected one of {STATS_WINDOW_MODES}, got {mode!r}")
            return mode, str(note)
    return default, "default (no stats-window note)"


def softisp_stats(raw: RawFrame, window=(0, 0, 1024, 768), black_level: float = 16) -> dict:
    """Emulate SwStatsCpu (GPU path) for RGGB 10-bit CSI2P.

    `window` is the SwStatsCpu window (see stats_window()): with libcamera
    builds before a047afcf it is the output size at (0, 0), since then the
    whole native output area. One 2x2 block every 4 pixels, line pairs with
    (y & 2) skipped, 8-bit MSBs, blocks with any channel >= 243 skipped
    from the sums. Returns the black-subtracted RGB means as the AWB sees
    them (awb.cpp calculateRgbMeans) and the grey world result.
    """
    if raw.order != "RGGB":
        raise NotImplementedError("stats emulation only for RGGB")
    x0, y0, w, h = window
    x0 = (x0 & ~3) + 1                    # xShift_ = 1 for RGGB
    w = ((w - 1) & ~3)
    h &= ~1
    m = raw.msb().astype(np.int64)
    rows = [y for y in range(y0, y0 + h, 2) if not ((y - y0) & 2)]
    xs = np.arange(x0, x0 + w, 4)
    # swapLines_: src0 = odd line (G B), src1 = even line (R G); pixels x, x+1
    ev = m[rows][:, :]
    od = m[[y + 1 for y in rows]]
    b = od[:, xs]
    g = od[:, xs + 1]
    g2 = ev[:, xs]
    r = ev[:, xs + 1]
    g = (g + g2) // 2
    ok = (r < KSAT) & (g < KSAT) & (b < KSAT)
    n = int(ok.sum())
    sums = np.array([r[ok].sum(), g[ok].sum(), b[ok].sum()], dtype=np.int64)
    means = np.maximum(sums / max(n, 1) - black_level, 1.0 / max(n, 1))
    gains = (means[1] / max(means[0], 1e-3), means[1] / max(means[2], 1e-3))
    return {"means": means.tolist(), "n": n, "greyworld_gains": gains,
            "cct": estimate_cct(means)}


def estimate_cct(rgb) -> int:
    """libipa estimateCCT()."""
    m = np.array([[-0.14282, 1.54924, -0.95641],
                  [-0.32466, 1.57837, -0.73191],
                  [-0.68202, 0.77073, 0.56332]])
    xyz = m @ np.asarray(rgb, dtype=np.float64)
    xyz /= xyz.sum()
    n = (xyz[0] - 0.3320) / (0.1858 - xyz[1])
    return int(449 * n ** 3 + 3525 * n ** 2 + 6823.3 * n + 5520.33)


_SEQ_RE = re.compile(r"f-cam0-stream(\d)-(\d+)\.bin$")


def list_pairs(cfg_dir: str | Path) -> list[tuple[int, Path, Path]]:
    """(seq, processed path, raw path) for every complete pair in a dataset dir."""
    d = Path(cfg_dir)
    found: dict[int, dict[int, Path]] = {}
    for p in d.glob("f-cam0-stream*-*.bin"):
        m = _SEQ_RE.search(p.name)
        if m:
            found.setdefault(int(m.group(2)), {})[int(m.group(1))] = p
    return [(s, v[0], v[1]) for s, v in sorted(found.items()) if 0 in v and 1 in v]
