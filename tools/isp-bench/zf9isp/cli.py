"""Command line front ends: replay and validate (metrics lives in metrics.py)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

from .camlog import CamLog
from .color import compare
from .frames import RawFrame, list_pairs, load_processed
from .params import build_params, gains_settled
from .tuning import Tuning, find_tuning



def _project_root() -> Path:
    """Main project checkout (holds .local/), also when run from a worktree."""
    if os.environ.get("ZF9_ROOT"):
        return Path(os.environ["ZF9_ROOT"])
    root = Path(__file__).resolve().parents[3]
    if (root / ".local/isp-bench").exists():
        return root
    import subprocess
    try:
        common = subprocess.run(["git", "-C", str(root), "rev-parse", "--path-format=absolute",
                                 "--git-common-dir"], capture_output=True, text=True,
                                check=True).stdout.strip()
        return Path(common).parent
    except (OSError, subprocess.CalledProcessError):
        return root


ROOT = _project_root()
DEFAULT_TREE = os.environ.get("ZF9_LIBCAMERA", str(ROOT / ".local/src/libcamera"))
DEFAULT_DATA = Path(os.environ.get("ZF9_ISP_BENCH", str(ROOT / ".local/isp-bench")))


def _floats(s: str) -> list[float]:
    return [float(x) for x in s.replace(";", ",").replace(" ", ",").split(",") if x]


def add_param_args(ap: argparse.ArgumentParser):
    g = ap.add_argument_group("libcamera / shader")
    g.add_argument("--libcamera", default=DEFAULT_TREE,
                   help="libcamera tree: shaders and tuning are read from it at run time "
                        "(default $ZF9_LIBCAMERA or .local/src/libcamera)")
    g.add_argument("--tuning", help="tuning yaml (default <tree>/src/ipa/softisp/data/<sensor>.yaml)")
    g.add_argument("--frag", help="fragment shader file (default <tree>/.../bayer_1x_packed.frag)")
    g.add_argument("--vert", help="vertex shader file (default <tree>/.../identity.vert)")
    g.add_argument("--define", action="append", default=[], metavar="NAME[=VAL]",
                   help="extra '#define NAME VAL' prepended to both shaders (repeatable)")
    g.add_argument("--uniform", action="append", default=[], metavar="NAME=V[,V...]",
                   help="extra float uniform: 1-4 values, 9 = mat3 (row-major), 16 = mat4")
    g.add_argument("--texture", action="append", default=[], metavar="NAME=FILE[:linear]",
                   help="extra sampler2D from a .npy (uint8 HxW[xC]) or image file, units 3+")
    p = ap.add_argument_group("parameter overrides (default: from cam.log + tuning)")
    p.add_argument("--gamma", type=float, help="Gamma control value (uniform = 1/gamma)")
    p.add_argument("--contrast", type=float)
    p.add_argument("--saturation", type=float)
    p.add_argument("--ccm", type=_floats, help="9 values, row-major, pre-saturation")
    p.add_argument("--combined", type=_floats, help="9 values: final matrix sent to the shader")
    p.add_argument("--ct", type=int, help="colour temperature: CCM (and LSC) from the tuning at ct")
    p.add_argument("--gains", type=_floats, help="AWB gains R,B (or R,G,B)")
    p.add_argument("--gains-mode", default="auto",
                   choices=["auto", "model", "extrap", "hold", "fit"],
                   help="how to recover AWB gains missing from the metadata (see README); "
                        "auto: hold once they settled, else fit to the phone frame")
    p.add_argument("--lsc", default="auto", choices=["auto", "on", "off", "nodefine"],
                   help="off = identity LUT (APPLY_LSC still defined); nodefine = no APPLY_LSC")
    p.add_argument("--black-level", type=int, help="8-bit black level")
    p.add_argument("--black-truncation", default="auto", choices=["auto", "on", "off"],
                   help="lower the black level by the mean truncation of the dropped RAW10 LSBs "
                        "(0.375 of an 8-bit step), as libcamera does since \"blc: Compensate the "
                        "truncation of the pixel LSBs\"; auto: when the libcamera tree does it")
    p.add_argument("--sharpness", type=float, help="Sharpness (default: metadata, then tuning)")
    p.add_argument("--denoise", type=float,
                   help="denoise strength 0..1 (default: tuning Adjust.denoise at the gain)")
    p.add_argument("--denoise-threshold", type=float,
                   help="denoise threshold at gain 1 (default: tuning Adjust.denoiseThreshold)")
    p.add_argument("--digital-gain", type=float,
                   help="digital gain folded into the awb uniform (default: DigitalGain metadata)")
    p.add_argument("--sharpness-threshold", type=float,
                   help="coring threshold at unity gain (default: tuning sharpnessThreshold)")
    p.add_argument("--stats-window", choices=["native", "output"],
                   help="SwStatsCpu window of the libcamera build that recorded the data: "
                        "native (since a047afcf) or output (before); default: the "
                        "session's 'stats-window' note file, else native")


def black_truncation(args, bits: int = 10) -> float:
    """Black level reduction (8-bit units) for the truncated LSBs of `bits` RAW data."""
    mode = getattr(args, "black_truncation", "auto")
    if mode == "auto":
        blc = Path(args.libcamera) / "src/ipa/softisp/algorithms/blc.cpp"
        mode = "on" if blc.exists() and "effectiveLevel" in blc.read_text() else "off"
    if mode == "off" or bits <= 8:
        return 0.0
    step = 1 << (bits - 8)
    return (step - 1) / (2 * step)


def overrides_from(args) -> dict:
    o = {k: getattr(args, k) for k in ("gamma", "contrast", "saturation", "ccm", "combined",
                                       "ct", "gains", "lsc", "sharpness",
                                       "sharpness_threshold", "stats_window", "denoise", "denoise_threshold",
                                       "digital_gain")}
    o["black_level_8bit"] = args.black_level
    o["black_truncation"] = black_truncation(args)
    o = {k: v for k, v in o.items() if v is not None}
    o["defines"] = args.define
    u = {}
    for s in args.uniform:
        name, val = s.split("=", 1)
        v = np.array(_floats(val), dtype=np.float32)
        u[name] = v.reshape(3, 3) if v.size == 9 else v.reshape(4, 4) if v.size == 16 else v
    o["uniforms"] = u
    t = {}
    for s in args.texture:
        name, spec = s.split("=", 1)
        filt = "nearest"
        if spec.endswith(":linear"):
            spec, filt = spec[:-7], "linear"
        arr = np.load(spec) if spec.endswith(".npy") else np.asarray(Image.open(spec))
        t[name] = (arr, filt)
    o["textures"] = t
    return o


class Frame:
    """One dataset pair (or a lone RAW) with its metadata."""

    def __init__(self, cfg_dir: Path, seq: int, raw_path: Path | None = None,
                 log_path: Path | None = None, proc_path: Path | None = None):
        self.dir = cfg_dir
        self.seq = seq
        self.log = CamLog(log_path or cfg_dir / "cam.log")
        if self.log.stream_size("SRGGB10") is None:
            raise SystemExit("cam.log has no SRGGB10 stream configuration")
        w, h = self.log.stream_size("SRGGB10")
        self.raw_path = raw_path or cfg_dir / f"f-cam0-stream1-{seq:06d}.bin"
        self.raw = RawFrame.load(self.raw_path, w, h)
        pp = proc_path or cfg_dir / f"f-cam0-stream0-{seq:06d}.bin"
        self.proc_path = pp if pp.exists() else None
        self.out_size = self.log.stream_size("XRGB8888") or (1024, 768)

    def processed(self) -> np.ndarray | None:
        if not self.proc_path:
            return None
        return load_processed(self.proc_path, *self.out_size)


def needs_fit(frame: Frame, args) -> bool:
    """Fit the gains to the phone frame: in fit mode, or in auto mode while
    the gains are still moving (when the phone frame is there)."""
    if "gains" in overrides_from(args):
        return False
    if args.gains_mode == "fit":
        return True
    return (args.gains_mode == "auto" and frame.proc_path is not None
            and not gains_settled(frame.log, frame.seq))


def make_params(frame: Frame, args, tuning: Tuning, debayer=None):
    o = overrides_from(args)
    mode = args.gains_mode
    p = build_params(frame.log, frame.seq, tuning, frame.raw,
                     gains_mode="model" if mode == "fit" else mode, overrides=o)
    if needs_fit(frame, args):
        ref = frame.processed()
        if ref is None:
            raise SystemExit("--gains-mode fit needs the phone's processed frame")
        p = fit_gains(frame, p, ref, debayer)
    return p


def fit_gains(frame: Frame, p, ref: np.ndarray, debayer):
    """Fit the R and B AWB gains so the replay matches the phone frame."""
    from scipy.optimize import minimize
    import dataclasses
    reff = ref.astype(np.float32)

    g = p.gains[1]      # the digital gain, if any: only R and B are fitted

    def cost(x):
        q = dataclasses.replace(p, gains=(float(x[0]), g, float(x[1])))
        out = debayer.render(frame.raw, q, frame.out_size)
        return float(np.mean((out.astype(np.float32) - reff) ** 2))

    x0 = np.array([p.gains[0], p.gains[2]])
    res = minimize(cost, x0, method="Nelder-Mead",
                   options={"xatol": 2e-4, "fatol": 1e-5, "initial_simplex":
                            [x0, x0 + [0.05, 0], x0 + [0, 0.05]]})
    q = dataclasses.replace(p, gains=(float(res.x[0]), g, float(res.x[1])))
    q.notes = p.notes + [f"gains fitted to the phone frame: {res.x[0]:.4f}, {res.x[1]:.4f} "
                         f"(start {x0[0]:.4f}, {x0[1]:.4f}; {res.nfev} renders)"]
    return q


def load_tuning(args, frame: Frame) -> Tuning:
    if args.tuning:
        return Tuning(args.tuning)
    if not frame.log.sensor:
        raise SystemExit("cannot tell the sensor from cam.log: pass --tuning")
    return Tuning(find_tuning(args.libcamera, frame.log.sensor))


def make_debayer(args, p, bits=10):
    from .gl import Debayer
    return Debayer(args.libcamera, bits=bits, lsc=p.lsc_enabled, defines=p.defines,
                   frag=args.frag, vert=args.vert)


def save(img: np.ndarray, path: str | Path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(img).save(path)


# ---------------------------------------------------------------------------
def cmd_replay(argv=None):
    ap = argparse.ArgumentParser(
        prog="replay", description="Replay one RAW frame through the softisp GPU debayer.")
    ap.add_argument("dir", nargs="?", help="dataset dir with cam.log and f-cam0-stream*-NNNNNN.bin")
    ap.add_argument("--seq", type=int, help="frame sequence (default: last pair in dir)")
    ap.add_argument("--raw", help="RAW file (default <dir>/f-cam0-stream1-<seq>.bin)")
    ap.add_argument("--log", help="cam.log (default <dir>/cam.log)")
    ap.add_argument("-o", "--out", required=True, help="output image (.png/.ppm/...)")
    ap.add_argument("--full", help="also write the full-resolution output here")
    ap.add_argument("--params-json", help="write the parameters used as JSON")
    ap.add_argument("--compare", action="store_true", help="print ΔE2000 vs the phone's frame")
    add_param_args(ap)
    args = ap.parse_args(argv)

    d = Path(args.dir) if args.dir else Path(args.raw).parent
    seq = args.seq
    if seq is None:
        pairs = list_pairs(d)
        if not pairs:
            raise SystemExit(f"no RAW/processed pairs in {d}: pass --seq")
        seq = pairs[-1][0]
    t0 = time.time()
    frame = Frame(d, seq, Path(args.raw) if args.raw else None, Path(args.log) if args.log else None)
    tuning = load_tuning(args, frame)
    p0 = build_params(frame.log, seq, tuning, frame.raw, overrides=overrides_from(args))
    db = make_debayer(args, p0)
    p = make_params(frame, args, tuning, db)
    out = db.render(frame.raw, p, frame.out_size)
    save(out, args.out)
    info = {"dir": str(d), "seq": seq, "sensor": frame.log.sensor, "tuning": str(tuning.path),
            "frag": str(db.frag_path), "shader_env": db.env, "params": p.summary(),
            "out": args.out}
    if args.full:
        from .gl import native_output_size
        size = native_output_size(frame.raw.width, frame.raw.height)
        save(db.render(frame.raw, p, size), args.full)
        info["full"] = args.full
    if args.compare:
        ref = frame.processed()
        if ref is None:
            print("no processed frame to compare with")
        else:
            info["vs_phone"], _ = compare(out, ref)
    info["seconds"] = round(time.time() - t0, 3)
    if args.params_json:
        Path(args.params_json).write_text(json.dumps(info, indent=1, default=float))
    print(json.dumps(info, indent=1, default=float))


# ---------------------------------------------------------------------------
def heatmap(de: np.ndarray, vmax: float = 5.0) -> np.ndarray:
    import cv2
    v = np.clip(de / vmax * 255, 0, 255).astype(np.uint8)
    return cv2.applyColorMap(v, cv2.COLORMAP_INFERNO)[:, :, ::-1]


def cmd_validate(argv=None):
    ap = argparse.ArgumentParser(
        prog="validate",
        description="Replay every RAW of a dataset session with the logged parameters and "
                    "compare with the phone's processed frames.")
    ap.add_argument("session", help="session name under $ZF9_ISP_BENCH/data or a path")
    ap.add_argument("--only", action="append", default=[], help="cam or cam/cfg filter (repeatable)")
    ap.add_argument("--out-dir", help="default <isp-bench>/validate/<session>")
    ap.add_argument("--save-images", action="store_true", help="also save the replayed frames")
    ap.add_argument("--also-fit", action="store_true",
                    help="also fit the AWB gains to the phone frame and report both")
    add_param_args(ap)
    args = ap.parse_args(argv)

    sdir = Path(args.session)
    if not sdir.exists():
        sdir = DEFAULT_DATA / "data" / args.session
    out_dir = Path(args.out_dir) if args.out_dir else DEFAULT_DATA / "validate" / sdir.name
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg_dirs = sorted({p.parent for p in sdir.glob("*/*/cam.log")})
    if args.only:
        cfg_dirs = [c for c in cfg_dirs if any(
            f == c.parent.name or f == f"{c.parent.name}/{c.name}" for f in args.only)]
    rows, debayers = [], {}
    t0 = time.time()
    for cdir in cfg_dirs:
        for seq, _, _ in list_pairs(cdir):
            frame = Frame(cdir, seq)
            tuning = load_tuning(args, frame)
            p = build_params(frame.log, seq, tuning, frame.raw,
                             gains_mode="model" if args.gains_mode == "fit" else args.gains_mode,
                             overrides=overrides_from(args))
            key = p.lsc_enabled
            if key not in debayers:
                debayers[key] = make_debayer(args, p)
            db = debayers[key]
            ref = frame.processed()
            # Gains are not in the metadata of this capture after seq 0
            # (see README): the model cannot recover them, fit instead.
            hist = frame.log.history("ColourGains", seq - 1)
            stale = bool(hist) and hist[-1][0] < seq - 8 and "gains" not in overrides_from(args)
            fitted = stale or needs_fit(frame, args)
            if fitted:
                p = fit_gains(frame, p, ref, db)
            out = db.render(frame.raw, p, frame.out_size)
            m, de = compare(out, ref)
            name = f"{cdir.parent.name}/{cdir.name}"
            row = {"case": name, "seq": seq, **{k: round(v, 4) if isinstance(v, float) else v
                                               for k, v in m.items()},
                   "gains": [round(g, 4) for g in p.gains], "gains_fitted": fitted,
                   "notes": p.notes}
            if args.also_fit and not row["gains_fitted"]:
                pf = fit_gains(frame, p, ref, db)
                mf, _ = compare(db.render(frame.raw, pf, frame.out_size), ref)
                row["fit"] = {"gains": [round(g, 4) for g in pf.gains],
                              "de_mean": round(mf["de_mean"], 4), "de_p95": round(mf["de_p95"], 4)}
            rows.append(row)
            hm = out_dir / f"{cdir.parent.name}-{cdir.name}-{seq:06d}-de.png"
            save(heatmap(de), hm)
            if args.save_images:
                save(out, out_dir / f"{cdir.parent.name}-{cdir.name}-{seq:06d}-replay.png")
            print(f"{name:13s} {seq:4d}  dE mean {m['de_mean']:.3f} p95 {m['de_p95']:.3f} "
                  f"max {m['de_max']:.2f}  |d|max {m['max_abs']:3d}  exact {m['exact_frac']:.3f}"
                  + ("  [gains fitted]" if row["gains_fitted"] else "")
                  + (f"  fit: {row['fit']['de_mean']:.3f}/{row['fit']['de_p95']:.3f}"
                     if "fit" in row else ""), flush=True)
    summary = {"session": str(sdir), "libcamera": args.libcamera, "rows": rows,
               "seconds": round(time.time() - t0, 1)}
    (out_dir / "validate.json").write_text(json.dumps(summary, indent=1))
    bad = [r for r in rows if r["de_mean"] > 1.0 or r["de_p95"] > 2.5]
    print(f"\n{len(rows)} frames, {len(bad)} above dE mean 1.0 / p95 2.5; "
          f"heatmaps + validate.json in {out_dir}")
    return 0 if not bad else 1


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "replay":
        return cmd_replay(sys.argv[2:])
    if cmd == "validate":
        return cmd_validate(sys.argv[2:])
    if cmd == "metrics":
        from .metrics import main as m
        return m(sys.argv[2:])
    print("usage: python -m zf9isp {replay|validate|metrics} ...", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
