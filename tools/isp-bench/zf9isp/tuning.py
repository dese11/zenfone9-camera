"""SoftISP tuning file (src/ipa/softisp/data/<sensor>.yaml) access.

Mirrors what the softisp IPA algorithms read from the tuning file; see
src/ipa/softisp/algorithms/{blc,lsc,ccm,adjust}.cpp in the libcamera tree.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import yaml

LSC_GRID = 17          # DebayerParams::kLscGridSize
DEFAULT_GAMMA = 2.2    # algorithms::kDefaultGamma


class Tuning:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        data = yaml.safe_load(self.path.read_text())
        # Ordered list of (name, params) as the IPA instantiates them.
        self.algorithms: list[tuple[str, dict]] = []
        for entry in data.get("algorithms", []):
            for name, params in entry.items():
                self.algorithms.append((name, params or {}))
        self.by_name = {n: p for n, p in self.algorithms}

    def has(self, name: str) -> bool:
        return name in self.by_name

    def order(self) -> list[str]:
        return [n for n, _ in self.algorithms]

    # BlackLevel: 16-bit value >> 8 -> 8-bit level (blc.cpp), default 16.
    def black_level_8bit(self) -> int:
        bl = self.by_name.get("BlackLevel", {}).get("blackLevel")
        return (int(bl) >> 8) if bl is not None else 16

    # Adjust defaults.
    def adjust_defaults(self) -> dict:
        p = self.by_name.get("Adjust", {})
        return {"gamma": float(p.get("gamma", DEFAULT_GAMMA)),
                "contrast": p.get("contrast"),
                "saturation": p.get("saturation"),
                "sharpness": float(p.get("sharpness", 0.0)),
                "sharpnessThreshold": float(p.get("sharpnessThreshold", 0.0)),
                "denoise": p.get("denoise"),
                "denoiseThreshold": float(p.get("denoiseThreshold", 0.0))}

    # Ccm: list of (ct, 3x3).
    def ccms(self) -> list[tuple[int, np.ndarray]]:
        p = self.by_name.get("Ccm", {})
        out = [(int(c["ct"]), np.array(c["ccm"], dtype=np.float64).reshape(3, 3))
               for c in p.get("ccms", [])]
        return sorted(out, key=lambda x: x[0])

    def ccm_at(self, ct: int) -> np.ndarray:
        return _interp(self.ccms(), ct)

    def ct_from_ccm(self, ccm: np.ndarray, lo: int = 2000, hi: int = 12000) -> tuple[int, float]:
        """Invert the CCM interpolation: the integer ct whose interpolated CCM
        is closest to `ccm` (e.g. the ColourCorrectionMatrix metadata)."""
        sets = self.ccms()
        if not sets:
            return 0, float("inf")
        cts = np.arange(lo, hi + 1)
        errs = np.array([np.abs(_interp(sets, int(c)) - ccm).max() for c in cts])
        i = int(np.argmin(errs))
        return int(cts[i]), float(errs[i])

    # Lsc: tables (type: table only) as (ct, {r,g,b: 17x17 uint8-range float}).
    def lsc_sets(self) -> list[tuple[int, dict]]:
        p = self.by_name.get("Lsc")
        if p is None:
            return []
        if p.get("type", "table") != "table":
            raise NotImplementedError("only 'type: table' LSC is supported by isp-bench")
        out = []
        for s in p.get("sets", []):
            out.append((int(s["ct"]), {k: np.array(s[k], dtype=np.float64).reshape(LSC_GRID, LSC_GRID)
                                       for k in ("r", "g", "b")}))
        return sorted(out, key=lambda x: x[0])

    def lsc_lut(self, ct: int) -> np.ndarray:
        """17x17x4 uint8 LUT as Lsc::prepare() writes it (UQ2.6, 64 = 1.0).

        Interpolation between sets is linear in ct (libipa Interpolator);
        the values are then truncated to uint8 like the IPA's assignment.
        """
        sets = self.lsc_sets()
        lut = np.zeros((LSC_GRID, LSC_GRID, 4), dtype=np.uint8)
        if not sets:
            lut[..., :3] = 64
            return lut
        comps = {k: _interp([(c, s[k]) for c, s in sets], ct) for k in ("r", "g", "b")}
        for i, k in enumerate(("r", "g", "b")):
            lut[..., i] = np.clip(comps[k], 0, 255).astype(np.uint8)
        return lut


def identity_lsc_lut() -> np.ndarray:
    lut = np.zeros((LSC_GRID, LSC_GRID, 4), dtype=np.uint8)
    lut[..., :3] = 64
    return lut


def _interp(sets, key: int):
    """libipa Interpolator::getInterpolated(): linear, clamped at the ends."""
    keys = [k for k, _ in sets]
    if key <= keys[0]:
        return sets[0][1]
    if key >= keys[-1]:
        return sets[-1][1]
    for (k0, v0), (k1, v1) in zip(sets, sets[1:]):
        if k0 <= key <= k1:
            if key == k1:
                return v1
            lam = (key - k0) / float(k1 - k0)
            return v0 * (1.0 - lam) + v1 * lam
    return sets[-1][1]


def find_tuning(libcamera_tree: str | Path, sensor: str) -> Path:
    return Path(libcamera_tree) / "src/ipa/softisp/data" / f"{sensor}.yaml"
