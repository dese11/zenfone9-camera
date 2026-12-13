"""A/B metrics for replayed frames.

metrics --a out_a.png [--b out_b.png] [--ref ref.jpg] [--json out.json]

- sharpness: Laplacian variance of luma, MTF50 (cycles/pixel) from
  slanted-edge style ESF/LSF on the strongest straight edges;
- noise: high-pass residual std (8-bit units) on flat, mid-grey blocks
  (the floor), per channel and for luma/chroma;
- A vs B: ΔE2000 between the two variants (same geometry);
- vs --ref: the zenfone9-camera-match skill (analyze_photo / compare_photos
  --paired, ORB/SIFT alignment) for each variant.

The edge patches and flat blocks are chosen on A and reused for B, so the
A/B numbers measure the same image areas.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from .color import compare

from .cli import ROOT  # noqa: E402

SKILL = Path(os.environ.get("ZF9_CAMERA_SKILL", str(
    ROOT / ".local/runs/T22/skill/zenfone9-camera-match/scripts")))


def load(path: str) -> np.ndarray:
    img = Image.open(path)
    return np.ascontiguousarray(np.asarray(img.convert("RGB")))


def luma(rgb: np.ndarray) -> np.ndarray:
    f = rgb.astype(np.float32) / 255.0
    return f[..., 0] * 0.299 + f[..., 1] * 0.587 + f[..., 2] * 0.114


# --------------------------------------------------------------------------- sharpness
def laplacian_var(y: np.ndarray) -> float:
    return float(cv2.Laplacian((y * 255.0).astype(np.float32), cv2.CV_32F).var())


def find_edge_patches(y: np.ndarray, half: int = 12, max_n: int = 40) -> list[tuple[int, int]]:
    """Centres of patches holding one straight, high-contrast edge."""
    yb = cv2.GaussianBlur(y, (0, 0), 1.0)
    gx = cv2.Sobel(yb, cv2.CV_32F, 1, 0)
    gy = cv2.Sobel(yb, cv2.CV_32F, 0, 1)
    k = (2 * half + 1, 2 * half + 1)
    jxx = cv2.boxFilter(gx * gx, -1, k)
    jyy = cv2.boxFilter(gy * gy, -1, k)
    jxy = cv2.boxFilter(gx * gy, -1, k)
    tr = jxx + jyy
    coh = np.sqrt((jxx - jyy) ** 2 + 4 * jxy ** 2) / (tr + 1e-9)
    score = np.where(coh > 0.85, tr, 0)
    h, w = y.shape
    score[:2 * half, :] = 0
    score[-2 * half:, :] = 0
    score[:, :2 * half] = 0
    score[:, -2 * half:] = 0
    pts = []
    s = score.copy()
    for _ in range(max_n):
        i = int(np.argmax(s))
        cy, cx = divmod(i, w)
        if s[cy, cx] <= 0:
            break
        patch = y[cy - half:cy + half + 1, cx - half:cx + half + 1]
        if np.percentile(patch, 95) - np.percentile(patch, 5) > 0.15:
            pts.append((cy, cx))
        s[max(0, cy - 2 * half):cy + 2 * half + 1, max(0, cx - 2 * half):cx + 2 * half + 1] = 0
    return pts


def mtf50_patch(y: np.ndarray, cy: int, cx: int, half: int = 12, os_: int = 4) -> float | None:
    p = y[cy - half:cy + half + 1, cx - half:cx + half + 1].astype(np.float64)
    gx = cv2.Sobel(p, cv2.CV_64F, 1, 0)
    gy = cv2.Sobel(p, cv2.CV_64F, 0, 1)
    jxx, jyy, jxy = (gx * gx).sum(), (gy * gy).sum(), (gx * gy).sum()
    ang = 0.5 * np.arctan2(2 * jxy, jxx - jyy)
    n = np.array([np.cos(ang), np.sin(ang)])           # edge normal (x, y)
    mag = np.hypot(gx, gy)
    yy, xx = np.mgrid[0:p.shape[0], 0:p.shape[1]].astype(np.float64)
    wsum = mag.sum()
    if wsum <= 0:
        return None
    c = np.array([(xx * mag).sum() / wsum, (yy * mag).sum() / wsum])
    d = (xx - c[0]) * n[0] + (yy - c[1]) * n[1]
    rng = half - 2
    sel = np.abs(d) < rng
    bins = np.floor((d[sel] + rng) * os_).astype(int)
    nb = 2 * rng * os_
    cnt = np.bincount(bins, minlength=nb)[:nb]
    if (cnt == 0).any():
        return None
    esf = np.bincount(bins, weights=p[sel], minlength=nb)[:nb] / cnt
    if esf[-1] < esf[0]:
        esf = esf[::-1]
    lsf = np.diff(esf) * np.hamming(nb - 1)
    if lsf.sum() <= 0:
        return None
    mtf = np.abs(np.fft.rfft(lsf))
    mtf /= mtf[0]
    freqs = np.fft.rfftfreq(nb - 1, d=1.0 / os_)       # cycles/pixel
    below = np.where(mtf < 0.5)[0]
    if not len(below) or below[0] == 0:
        return None
    i = below[0]
    f0, f1, m0, m1 = freqs[i - 1], freqs[i], mtf[i - 1], mtf[i]
    return float(f0 + (m0 - 0.5) * (f1 - f0) / (m0 - m1))


def mtf50(y: np.ndarray, pts) -> dict:
    vals = [v for v in (mtf50_patch(y, cy, cx) for cy, cx in pts) if v is not None]
    if not vals:
        return {"mtf50": None, "n_edges": 0}
    return {"mtf50": float(np.median(vals)), "mtf50_p25": float(np.percentile(vals, 25)),
            "mtf50_p75": float(np.percentile(vals, 75)), "n_edges": len(vals)}


# --------------------------------------------------------------------------- noise
def flat_blocks(y: np.ndarray, bs: int = 16, frac: float = 0.1, roi=None) -> list[tuple[int, int]]:
    if roi is not None:
        x0, y0, w0, h0 = roi
        return [(by, bx) for by in range(y0, y0 + h0 - bs + 1, bs)
                for bx in range(x0, x0 + w0 - bs + 1, bs)]
    yb = cv2.GaussianBlur(y, (0, 0), 2.0)
    g = np.hypot(cv2.Sobel(yb, cv2.CV_32F, 1, 0), cv2.Sobel(yb, cv2.CV_32F, 0, 1))
    h, w = y.shape
    cand = []
    for by in range(0, h - bs + 1, bs):
        for bx in range(0, w - bs + 1, bs):
            m = float(yb[by:by + bs, bx:bx + bs].mean())
            if 0.2 < m < 0.85:
                cand.append((float(g[by:by + bs, bx:bx + bs].mean()), by, bx))
    cand.sort()
    return [(by, bx) for _, by, bx in cand[:max(1, int(len(cand) * frac))]]


def noise(rgb: np.ndarray, blocks, bs: int = 16) -> dict:
    f = rgb.astype(np.float32)
    ycc = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb).astype(np.float32)
    chans = {"R": f[..., 0], "G": f[..., 1], "B": f[..., 2],
             "Y": ycc[..., 0], "Cr": ycc[..., 1], "Cb": ycc[..., 2]}
    out = {}
    for k, c in chans.items():
        hp = c - cv2.GaussianBlur(c, (0, 0), 2.0)
        out[k] = float(np.median([hp[by:by + bs, bx:bx + bs].std() for by, bx in blocks]))
    out["luma_mean"] = float(np.median([chans["Y"][by:by + bs, bx:bx + bs].mean() for by, bx in blocks]))
    out["n_blocks"] = len(blocks)
    return out


# --------------------------------------------------------------------------- skill
def skill_vs_ref(test: str, ref: str) -> dict:
    if not (SKILL / "compare_photos.py").exists():
        return {"error": f"skill scripts not found in {SKILL} (set ZF9_CAMERA_SKILL)"}
    sys.path.insert(0, str(SKILL))
    import compare_photos  # noqa: E402
    c = compare_photos.compare(ref, test, True, None, None)
    pm = c.get("paired_model") or {}
    de = pm.get("deltaE2000", {})
    sd = c.get("stat_deltas", {})
    return {
        "alignment": c.get("alignment", {}).get("method"),
        "inliers": c.get("alignment", {}).get("inliers"),
        "de_mean": de.get("antes", {}).get("media"),
        "de_p95": de.get("antes", {}).get("p95"),
        "de_after_model_M_T": de.get("modelo_M_mas_T", {}).get("media"),
        "exposure_ev_ref_minus_test": pm.get("exposure_delta_stops_ref_minus_zenfone"),
        "chroma_ratio_ref_over_test": pm.get("chroma_ratio_ref_over_zenfone"),
        "laplacian_ratio_ref_over_test": (c.get("detail_pair") or {}).get("laplacian_var_ratio_ref_over_test"),
        "noise_ratio_ref_over_test": (c.get("detail_pair") or {}).get("noise_ratio_ref_over_test"),
        "stat_deltas": {k: v.get("delta_ref_minus_zenfone") for k, v in sd.items()},
        "warnings": c.get("warnings"),
    }


# --------------------------------------------------------------------------- main
def measure(rgb: np.ndarray, pts, blocks) -> dict:
    y = luma(rgb)
    return {"laplacian_var": laplacian_var(y), **mtf50(y, pts), "noise": noise(rgb, blocks)}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="metrics", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--a", required=True, help="variant A image")
    ap.add_argument("--b", help="variant B image (same geometry as A)")
    ap.add_argument("--ref", help="reference photo of the same scene (e.g. a Pixel JPEG)")
    ap.add_argument("--json", help="write all results here")
    ap.add_argument("--flat-roi", help="x,y,w,h of a flat area (e.g. floor) for noise, in A's "
                    "pixels; default: the flattest 10%% of mid-grey 16x16 blocks")
    ap.add_argument("--no-skill", action="store_true", help="skip the skill's paired comparison")
    args = ap.parse_args(argv)

    a = load(args.a)
    ya = luma(a)
    pts = find_edge_patches(ya)
    roi = [int(v) for v in args.flat_roi.split(",")] if args.flat_roi else None
    blocks = flat_blocks(ya, roi=roi)
    res = {"a": {"path": args.a, **measure(a, pts, blocks)}}
    if args.b:
        b = load(args.b)
        if b.shape != a.shape:
            raise SystemExit(f"A {a.shape} and B {b.shape} differ in size")
        res["b"] = {"path": args.b, **measure(b, pts, blocks)}
        res["a_vs_b"], _ = compare(a, b)
    if args.ref:
        r = load(args.ref)
        yr = luma(r)
        res["ref"] = {"path": args.ref, **measure(r, find_edge_patches(yr), flat_blocks(yr))}
        if not args.no_skill:
            for k in ("a", "b"):
                if k in res:
                    res[k]["vs_ref"] = skill_vs_ref(res[k]["path"], args.ref)

    cols = [k for k in ("a", "b", "ref") if k in res]
    rows = [
        ("Laplacian var", lambda d: d["laplacian_var"], "{:.1f}"),
        ("MTF50 c/px", lambda d: d["mtf50"], "{:.3f}"),
        ("edges used", lambda d: d["n_edges"], "{}"),
        ("noise Y", lambda d: d["noise"]["Y"], "{:.2f}"),
        ("noise R/G/B", lambda d: "/".join(f"{d['noise'][c]:.2f}" for c in "RGB"), "{}"),
        ("noise Cr/Cb", lambda d: f"{d['noise']['Cr']:.2f}/{d['noise']['Cb']:.2f}", "{}"),
        ("flat Y mean", lambda d: d["noise"]["luma_mean"], "{:.1f}"),
        ("dE vs ref mean", lambda d: d.get("vs_ref", {}).get("de_mean"), "{:.2f}"),
        ("dE vs ref p95", lambda d: d.get("vs_ref", {}).get("de_p95"), "{:.2f}"),
        ("EV ref-test", lambda d: d.get("vs_ref", {}).get("exposure_ev_ref_minus_test"), "{:+.2f}"),
        ("chroma ref/test", lambda d: d.get("vs_ref", {}).get("chroma_ratio_ref_over_test"), "{:.3f}"),
    ]
    print(f"{'metric':18s}" + "".join(f"{c:>16s}" for c in cols))
    for name, fn, fmt in rows:
        vals = []
        for c in cols:
            try:
                v = fn(res[c])
                vals.append("-" if v is None else fmt.format(v))
            except (KeyError, TypeError):
                vals.append("-")
        if any(v != "-" for v in vals):
            print(f"{name:18s}" + "".join(f"{v:>16s}" for v in vals))
    if "a_vs_b" in res:
        m = res["a_vs_b"]
        print(f"A vs B: dE2000 mean {m['de_mean']:.3f} p95 {m['de_p95']:.3f} max {m['de_max']:.2f}, "
              f"|d|max {m['max_abs']}")
    if args.json:
        Path(args.json).write_text(json.dumps(res, indent=1, default=float))
    return 0
