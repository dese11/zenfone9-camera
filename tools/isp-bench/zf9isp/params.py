"""Rebuild the DebayerParams the softisp IPA used for one frame.

Sources (libcamera tree, src/ipa/softisp/):
- softisp.cpp computeParams(): combinedMatrix starts as identity, then
  every algorithm's prepare() runs in tuning-file order.
- blc.cpp: blackLevel = level8 / 255 (level8 = tuning blackLevel >> 8), less
  0.375 for the truncated RAW10 LSBs in newer builds (effectiveLevel).
- awb.cpp / libipa awb.cpp: gains = state.automatic.gains (separate
  uniform, NOT folded into the CCM). They change only when process()
  runs on a statistics frame (every 4th frame), smoothed with speed 0.2.
  The ColourGains metadata of a stats frame N is the gain used FOR frame N.
- ccm.cpp: combinedMatrix = ccm(ct) * combinedMatrix. The
  ColourCorrectionMatrix metadata is that ccm (before saturation).
- adjust.cpp: combinedMatrix = YCbCr^-1 * diag(1, s, s) * YCbCr * combined;
  gamma uniform = 1 / Gamma; contrastExp = tan(clamp(contrast * pi/4)).
- agc.cpp: gains *= DigitalGain (the digital gain beyond the sensor limits,
  reported as DigitalGain metadata of the same frame).
- adjust.cpp: sharpness = Sharpness control (tuning default), threshold =
  tuning sharpnessThreshold * sqrt(analogue x digital gain of the last
  processed frame); denoise = tuning denoise curve (gain -> strength, a
  number or a flat [g0, s0, g1, s1, ...] list) at the same gain, and
  denoise_threshold = tuning denoiseThreshold * sqrt(same gain).
- lsc.cpp: LUT interpolated at ct, updated when ct moved >= 100 K.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .camlog import CamLog
from .frames import RawFrame, session_stats_window_mode, softisp_stats, stats_window
from .tuning import Tuning, identity_lsc_lut

RGB2YCBCR = np.array([[0.256788235294, 0.504129411765, 0.0979058823529],
                      [-0.148223529412, -0.290992156863, 0.439215686275],
                      [0.439215686275, -0.367788235294, -0.0714274509804]], dtype=np.float32)
YCBCR2RGB = np.array([[1.16438356164, 0, 1.59602678571],
                      [1.16438356164, -0.391762290094, -0.812967647235],
                      [1.16438356164, 2.01723214285, 0]], dtype=np.float32)

STATS_PERIOD = 4      # SwStatsCpu::kStatPerNumFrames
AWB_SPEED = 0.2       # libipa AwbAlgorithmBase::process()


def saturation_matrix(s: float) -> np.ndarray:
    return (YCBCR2RGB @ np.diag(np.array([1, s, s], dtype=np.float32)) @ RGB2YCBCR).astype(np.float32)


def contrast_exp(contrast: float) -> float:
    return math.tan(min(max(contrast * math.pi / 4, 0.0), math.pi / 2 - 0.00001))


@dataclass
class DebayerParams:
    black_level: float
    gains: tuple[float, float, float]
    ccm: np.ndarray                 # metadata-style CCM (pre-saturation)
    saturation: float | None
    combined: np.ndarray            # what goes into the 'ccm' uniform
    gamma: float                    # the Gamma control value (uniform = 1/gamma)
    contrast: float
    lsc_enabled: bool               # tuning has Lsc -> APPLY_LSC define
    lsc_lut: np.ndarray             # 17x17x4 uint8
    ct: int | None = None
    sharpness: float = 0.0
    sharpness_threshold: float = 0.0   # already scaled by sqrt(gain)
    denoise: float = 0.0
    denoise_threshold: float = 0.0     # already scaled by sqrt(gain)
    digital_gain: float = 1.0          # already folded into gains
    notes: list[str] = field(default_factory=list)
    defines: list[str] = field(default_factory=list)
    uniforms: dict = field(default_factory=dict)
    textures: dict = field(default_factory=dict)

    def uniform_values(self) -> dict:
        return {
            "blacklevel": (self.black_level,) * 3,
            "awb": tuple(self.gains),
            "ccm": self.combined,
            "gamma": 1.0 / self.gamma,
            "contrastExp": contrast_exp(self.contrast),
            "sharpness": self.sharpness,
            "sharpness_threshold": self.sharpness_threshold,
            "denoise": self.denoise,
            "denoise_threshold": self.denoise_threshold,
        }

    def summary(self) -> dict:
        return {
            "black_level_8bit": round(self.black_level * 255),
            "black_level": self.black_level * 255,
            "gains": [round(float(g), 6) for g in self.gains],
            "ccm": np.round(self.ccm, 6).tolist(),
            "saturation": self.saturation,
            "combined": np.round(self.combined, 6).tolist(),
            "gamma": self.gamma,
            "contrast": self.contrast,
            "contrastExp": contrast_exp(self.contrast),
            "sharpness": self.sharpness,
            "sharpness_threshold": self.sharpness_threshold,
            "denoise": self.denoise,
            "denoise_threshold": self.denoise_threshold,
            "digital_gain": self.digital_gain,
            "lsc_enabled": self.lsc_enabled,
            "lsc_identity": bool((self.lsc_lut[..., :3] == 64).all()),
            "ct": self.ct,
            "notes": self.notes,
            "defines": self.defines,
            "uniforms": {k: np.asarray(v).tolist() for k, v in self.uniforms.items()},
        }


def pwl_eval(curve, x: float) -> float:
    """libipa Pwl from a tuning value (number or flat x, y list), evaluated
    at x clamped to its domain, as Adjust does for the denoise strength."""
    if curve is None:
        return 0.0
    if not isinstance(curve, (list, tuple)):
        return float(curve)
    pts = [(float(curve[i]), float(curve[i + 1])) for i in range(0, len(curve), 2)]
    if len(pts) == 1:
        return pts[0][1]
    x = min(max(x, pts[0][0]), pts[-1][0])
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x <= x1:
            return y0 + (x - x0) * (y1 - y0) / (x1 - x0)
    return pts[-1][1]


def gains_settled(log: CamLog, seq: int, tol: float = 2e-3) -> bool:
    """True when the last two ColourGains reports before `seq` agree within
    tol: the AWB has converged and holding the last report is exact."""
    f = log.frames.get(seq, {})
    if "ColourGains" in f:
        return True
    hist = log.history("ColourGains", seq - 1)
    if len(hist) < 2:
        return False
    (_, a), (_, b) = hist[-2], hist[-1]
    return max(abs(a[0] - b[0]), abs(a[1] - b[1])) <= tol


def recover_gains(log: CamLog, seq: int, raw: RawFrame | None, black8: float,
                  mode: str = "model", window: str | None = None
                  ) -> tuple[tuple[float, float, float], str]:
    """AWB gains used for frame `seq`.

    ColourGains is only reported on statistics frames (seq % 4 == 0). For
    other frames the gains are those set by process() of the last stats
    frame k < seq:  g = (1 - 0.2) * g_k + 0.2 * clamp(greyworld_k).
    modes:
      model  - greyworld_k from the emulated statistics of THIS raw frame
               (static scene: frame k ~ frame seq).
      extrap - greyworld_k assumed equal to greyworld_{k-4}:
               g = g_k + 0.8 * (g_k - g_{k-4}).
      hold   - g = g_k (no update).
      auto   - hold when the gains have settled (gains_settled()), model
               otherwise (the caller fits them to the phone frame instead
               when it has one).
    """
    f = log.frames.get(seq, {})
    if "ColourGains" in f and f.get("AwbEnable", True) is not False:
        r, b = f["ColourGains"]
        return (r, 1.0, b), f"metadata ColourGains of seq {seq}"
    hist = log.history("ColourGains", seq - 1)
    if not hist:
        return (1.0, 1.0, 1.0), "no ColourGains reported: unity"
    k, (rk, bk) = hist[-1]
    if mode == "auto":
        mode = "hold" if gains_settled(log, seq) else "model"
    if mode == "hold":
        return (rk, 1.0, bk), f"hold ColourGains of seq {k}"
    if mode == "extrap" and len(hist) >= 2:
        _, (rp, bp) = hist[-2]
        a = 1 - AWB_SPEED
        return (rk + a * (rk - rp), 1.0, bk + a * (bk - bp)), \
            f"extrapolated from ColourGains of seq {hist[-2][0]},{k}"
    if raw is None:
        raise ValueError("model gains need the raw frame")
    if window is None:
        window, _ = session_stats_window_mode(log.path.parent)
    out_size = log.stream_size("XRGB8888") or (1024, 768)
    st = softisp_stats(raw, window=stats_window(window, (raw.width, raw.height), out_size),
                       black_level=black8)
    if not any(m > 0.2 for m in st["means"]):
        # SoftIspAwbStats::valid() fails: process() returns, no update.
        return (rk, 1.0, bk), f"hold ColourGains of seq {k} (stats invalid: means {st['means']})"
    gr, gb = (min(max(x, 0.0), 3.999) for x in st["greyworld_gains"])
    a = 1 - AWB_SPEED
    return (a * rk + AWB_SPEED * gr, 1.0, a * bk + AWB_SPEED * gb), \
        f"0.8*ColourGains(seq {k}) + 0.2*greyworld(stats of this raw: {gr:.4f}, {gb:.4f})"


def build_params(log: CamLog, seq: int, tuning: Tuning, raw: RawFrame | None = None,
                 gains_mode: str = "auto", overrides: dict | None = None) -> DebayerParams:
    o = overrides or {}
    f = log[seq]
    notes = []

    black8 = int(o.get("black_level_8bit", tuning.black_level_8bit()))
    trunc = float(o.get("black_truncation", 0.0))
    black = black8 - trunc
    if trunc:
        notes.append(f"black level {black8} - {trunc:g} (truncated LSBs)")
    md_bl = f.get("SensorBlackLevels")
    if md_bl and md_bl[0] != black8 * 256:
        notes.append(f"SensorBlackLevels {md_bl[0]} != tuning {black8 * 256}")

    # Gains.
    if o.get("gains") is not None:
        g = o["gains"]
        gains = (g[0], 1.0, g[1]) if len(g) == 2 else tuple(g)
        notes.append("gains: override")
    else:
        window = o.get("stats_window")
        src = "override"
        if window is None:
            window, src = session_stats_window_mode(log.path.parent)
        gains, how = recover_gains(log, seq, raw, black, gains_mode, window)
        notes.append("gains: " + how)
        notes.append(f"stats window: {window} ({src})")

    # CCM (pre-saturation) and ct.
    ct = None
    if o.get("ccm") is not None:
        ccm = np.asarray(o["ccm"], dtype=np.float64).reshape(3, 3)
        notes.append("ccm: override")
    elif o.get("ct") is not None and tuning.has("Ccm"):
        ct = int(o["ct"])
        ccm = tuning.ccm_at(ct)
        notes.append(f"ccm: tuning at ct {ct}")
    elif "ColourCorrectionMatrix" in f:
        ccm = np.asarray(f["ColourCorrectionMatrix"], dtype=np.float64).reshape(3, 3)
    elif tuning.has("Ccm"):
        ct = int(log.last_with("ColourTemperature", seq + 1)[1])
        ccm = tuning.ccm_at(ct)
        notes.append(f"ccm: tuning at last ColourTemperature {ct}")
    else:
        ccm = np.eye(3)
    if ct is None and tuning.has("Ccm") and o.get("ccm") is None:
        ct, err = tuning.ct_from_ccm(ccm)
        notes.append(f"ct {ct} recovered from the CCM (max err {err:.2e})")
    if o.get("ct") is not None:
        ct = int(o["ct"])
    if ct is None:
        rep = log.last_with("ColourTemperature", seq + 1)
        ct = int(rep[1]) if rep else 5000

    adj = tuning.adjust_defaults()
    gamma = float(o["gamma"]) if o.get("gamma") is not None else float(f.get("Gamma", adj["gamma"]))
    contrast = float(o["contrast"]) if o.get("contrast") is not None else \
        float(f.get("Contrast", adj["contrast"] if adj["contrast"] is not None else 1.0))
    sat = o.get("saturation")
    if sat is None:
        sat = f.get("Saturation", adj["saturation"])
    sat = None if sat is None else float(sat)

    # Digital gain beyond the sensor limits, folded into the awb uniform by
    # Agc::prepare(). A gains override is the final uniform.
    dgain = float(f.get("DigitalGain", 1.0))
    if o.get("digital_gain") is not None:
        dgain = float(o["digital_gain"])
    if o.get("gains") is None and dgain != 1.0:
        gains = tuple(g * dgain for g in gains)
        notes.append(f"gains x DigitalGain {dgain:g}")

    sharp = o.get("sharpness")
    if sharp is None:
        sharp = f.get("Sharpness", adj["sharpness"])
    thr = o.get("sharpness_threshold")
    if thr is None:
        thr = adj["sharpnessThreshold"]
    rep = log.last_with("AnalogueGain", seq + 1)
    again = float(rep[1]) if rep else 1.0
    noise_gain = max(again * dgain, 1.0)
    sharp_thr = float(thr) * math.sqrt(noise_gain)
    denoise = o.get("denoise")
    if denoise is None:
        denoise = min(max(pwl_eval(adj["denoise"], again * dgain), 0.0), 1.0)
    dthr = o.get("denoise_threshold")
    if dthr is None:
        dthr = adj["denoiseThreshold"]
    denoise_thr = float(dthr) * math.sqrt(noise_gain)

    # combinedMatrix in tuning-file algorithm order (float32, like Matrix<float>).
    combined = np.eye(3, dtype=np.float32)
    has_ccm = tuning.has("Ccm") or o.get("ccm") is not None
    for name in tuning.order():
        if name == "Ccm":
            combined = ccm.astype(np.float32) @ combined
        elif name == "Adjust" and has_ccm and sat is not None:
            combined = saturation_matrix(sat) @ combined
    if o.get("combined") is not None:
        combined = np.asarray(o["combined"], dtype=np.float32).reshape(3, 3)
        notes.append("combined matrix: override")

    # LSC.
    lsc_enabled = tuning.has("Lsc") and o.get("lsc", "auto") != "nodefine"
    lsc_on = f.get("LensShadingCorrectionEnable", True)
    if o.get("lsc") in ("off", "nodefine"):
        lsc_on = False
    elif o.get("lsc") == "on":
        lsc_on = True
    lut = tuning.lsc_lut(ct) if (lsc_enabled and lsc_on) else identity_lsc_lut()
    if len(tuning.lsc_sets()) > 1:
        notes.append(f"LSC interpolated at ct {ct} (phone: last ct that moved >= 100 K)")

    return DebayerParams(black_level=np.float32(black / 255.0).item(), gains=tuple(gains),
                         ccm=ccm, saturation=sat, combined=combined, gamma=gamma,
                         contrast=contrast, lsc_enabled=lsc_enabled, lsc_lut=lut, ct=ct,
                         sharpness=float(sharp), sharpness_threshold=sharp_thr,
                         denoise=float(denoise), denoise_threshold=denoise_thr,
                         digital_gain=dgain,
                         notes=notes, defines=list(o.get("defines", [])),
                         uniforms=dict(o.get("uniforms", {})),
                         textures=dict(o.get("textures", {})))
