#!/usr/bin/env python3
"""Analiza una foto (JPEG con EXIF) y mide su "firma" de cámara.

Uso:
    python analyze_photo.py foto.jpg --out analisis.json [--md medidas.md]

Mide: exposición (EXIF + histograma), curva tonal, contraste global/local,
dominante de color en neutros (balance de blancos de render), saturación por tono,
nitidez, ruido, viñeteo y calidad JPEG. Todas las métricas y umbrales están
documentados en references/metrics.md.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import (cct_mccamy, load_photo, r, resize_max, rgb_lin_to_xyz,  # noqa: E402
                    to_linear, xyz_to_lab, xyz_to_xy)

# Sectores de tono en CIELAB (ángulo h en grados)
HUE_SECTORS = [
    ("rojo", 345, 30), ("naranja_piel", 30, 75), ("amarillo", 75, 105), ("verde", 105, 165),
    ("cian", 165, 235), ("azul", 235, 300), ("magenta", 300, 345),
]


def _hue_mask(h: np.ndarray, lo: float, hi: float) -> np.ndarray:
    return (h >= lo) | (h < hi) if lo > hi else (h >= lo) & (h < hi)


def exposure_from_exif(exif: dict) -> dict:
    t, n, iso = exif.get("exposure_time_s"), exif.get("f_number"), exif.get("iso")
    out: dict = {"available": bool(t and n and iso)}
    if out["available"]:
        ev100 = math.log2(n * n / t) - math.log2(iso / 100)
        out["ev100"] = ev100
        # Ecuación del fotómetro de luz reflejada (K = 12.5 cd/m2)
        out["scene_luminance_cd_m2_approx"] = 12.5 * (2 ** ev100) / 100
        if ev100 < 3:
            cond = "muy poca luz (noche, interior oscuro)"
        elif ev100 < 7:
            cond = "poca luz (interior, atardecer tardío)"
        elif ev100 < 11:
            cond = "luz media (interior luminoso, sombra profunda)"
        elif ev100 < 14:
            cond = "exterior nublado o sombra"
        else:
            cond = "exterior con sol"
        out["light_condition"] = cond
    f35 = exif.get("focal_length_35mm")
    if f35:
        out["focal_35mm"] = f35
        out["diagonal_fov_deg"] = math.degrees(2 * math.atan(43.27 / (2 * f35)))
    return out


def tone_and_exposure(L: np.ndarray, Y: np.ndarray, rgb_full: np.ndarray) -> tuple[dict, dict]:
    pct = [1, 5, 25, 50, 75, 95, 99]
    Lp = np.percentile(L, pct)
    hist, _ = np.histogram(L, bins=20, range=(0, 100))
    hist = hist / max(1, L.size)
    mx = rgb_full.max(axis=2)
    mn = rgb_full.min(axis=2)
    y_lo, y_hi = np.percentile(Y, [0.5, 99.5])
    log_avg = float(np.exp(np.mean(np.log(Y + 1e-4))))
    exposure = {
        "L_percentiles": {f"p{p}": v for p, v in zip(pct, Lp)},
        "L_mean": float(L.mean()),
        "Y_mean_linear": float(Y.mean()),
        "Y_log_average": log_avg,
        "key_stops_vs_18pct": math.log2(max(log_avg, 1e-6) / 0.18),
        "highlight_clip_any_channel_pct": 100 * float(np.mean(mx >= 250)),
        "highlight_clip_all_channels_pct": 100 * float(np.mean(mn >= 250)),
        "shadow_crush_pct": 100 * float(np.mean(mx <= 5)),
        "channel_clip_pct": {c: 100 * float(np.mean(rgb_full[..., i] >= 250)) for i, c in enumerate("RGB")},
        "output_dynamic_range_stops": math.log2(max(y_hi, 1e-6) / max(y_lo, 1e-6)),
        "L_histogram_20bins": hist,
    }
    sigma = 0.02 * max(L.shape)
    Lb = cv2.GaussianBlur(L.astype(np.float32), (0, 0), sigmaX=sigma)
    local = float(np.std(L - Lb))
    glob = float(np.std(L))
    tone = {
        "contrast_rms_L": glob,
        "contrast_p95_p5": float(Lp[5] - Lp[1]),
        "shadow_level_L_p1": float(Lp[0]),
        "highlight_level_L_p99": float(Lp[6]),
        "midtone_L_p50": float(Lp[3]),
        "local_contrast_std": local,
        "local_to_global_contrast_ratio": local / glob if glob > 0 else None,
        "highlight_rolloff_ratio": float(np.mean((L > 90) & (L <= 99)) / max(1e-6, np.mean(L > 99)))
        if np.mean(L > 99) > 1e-4 else None,
    }
    return exposure, tone


def white_balance(lin: np.ndarray, xyz: np.ndarray, L: np.ndarray, a: np.ndarray, b: np.ndarray,
                  C: np.ndarray, rgb_small: np.ndarray) -> dict:
    notclip = rgb_small.max(axis=2) < 250
    gw_xyz = xyz.reshape(-1, 3).mean(axis=0)
    gx, gy = xyz_to_xy(gw_xyz)
    out: dict = {
        "gray_world": {"a_mean": float(a.mean()), "b_mean": float(b.mean()), "xy": [gx, gy],
                       "cct_k": cct_mccamy(gx, gy)},
    }
    neutral = (C < 8) & (L > 20) & (L < 95) & notclip
    frac = float(neutral.mean())
    out["neutral_pixels_pct"] = 100 * frac
    if neutral.sum() > 200:
        nl = lin[neutral].mean(axis=0)
        nx, ny = xyz_to_xy(xyz[neutral].mean(axis=0))
        out["neutral"] = {
            "a_mean": float(a[neutral].mean()), "b_mean": float(b[neutral].mean()),
            "rgb_linear_mean": nl, "R_over_G": float(nl[0] / nl[1]), "B_over_G": float(nl[2] / nl[1]),
            "xy": [nx, ny], "cct_k": cct_mccamy(nx, ny),
        }
        out["reliability"] = "media" if frac > 0.02 else "baja (pocos neutros)"
    else:
        out["neutral"] = None
        out["reliability"] = "muy baja (sin neutros; se usa gray-world)"
    zones = {}
    low_c = (C < 12) & notclip
    for name, lo, hi in (("sombras", 0, 35), ("medios", 35, 70), ("luces", 70, 101)):
        m = low_c & (L >= lo) & (L < hi)
        zones[name] = {"a_mean": float(a[m].mean()), "b_mean": float(b[m].mean()), "n": int(m.sum())} \
            if m.sum() > 200 else None
    out["cast_by_zone"] = zones
    ref = out["neutral"] or out["gray_world"]
    da, db = ref["a_mean"], ref["b_mean"]
    temp = "cálida" if db > 2.5 else ("fría" if db < -2.5 else "neutra")
    tint = "magenta" if da > 2.0 else ("verde" if da < -2.0 else "sin tinte")
    out["rendering_label"] = f"{temp}, {tint}"
    return out


def color(rgb_small: np.ndarray, L: np.ndarray, C: np.ndarray, h: np.ndarray) -> dict:
    valid = (L > 10) & (L < 97)
    Cv = C[valid]
    R, G, B = [rgb_small[..., i].astype(np.float32) for i in range(3)]
    rg = R - G
    yb = 0.5 * (R + G) - B
    colorfulness = float(np.sqrt(rg.std() ** 2 + yb.std() ** 2) + 0.3 * np.sqrt(rg.mean() ** 2 + yb.mean() ** 2))
    sectors = {}
    chromatic = valid & (C > 10)
    total = max(1, int(chromatic.sum()))
    for name, lo, hi in HUE_SECTORS:
        m = chromatic & _hue_mask(h, lo, hi)
        n = int(m.sum())
        if n < 100:
            sectors[name] = {"pct_of_chromatic": 100 * n / total, "C_mean": None, "h_mean": None, "L_mean": None}
            continue
        hh = np.radians(h[m])
        hmean = math.degrees(math.atan2(np.sin(hh).mean(), np.cos(hh).mean())) % 360
        sectors[name] = {"pct_of_chromatic": 100 * n / total, "C_mean": float(C[m].mean()),
                         "C_p90": float(np.percentile(C[m], 90)), "h_mean": hmean, "L_mean": float(L[m].mean())}
    skin = valid & (h > 35) & (h < 70) & (C > 12) & (C < 40) & (L > 35) & (L < 85)
    mx = rgb_small.max(axis=2)
    mn = rgb_small.min(axis=2)
    return {
        "chroma_mean": float(Cv.mean()) if Cv.size else None,
        "chroma_p50": float(np.percentile(Cv, 50)) if Cv.size else None,
        "chroma_p90": float(np.percentile(Cv, 90)) if Cv.size else None,
        "colorfulness_hasler": colorfulness,
        "saturation_clip_pct": 100 * float(np.mean((mx >= 250) & (mn <= 5))),
        "hue_sectors": sectors,
        "skin_candidate": {"pct": 100 * float(skin.mean()),
                           "h_mean": float(h[skin].mean()) if skin.sum() > 200 else None,
                           "C_mean": float(C[skin].mean()) if skin.sum() > 200 else None,
                           "L_mean": float(L[skin].mean()) if skin.sum() > 200 else None},
    }


def detail_and_noise(rgb_full: np.ndarray) -> tuple[dict, dict]:
    """Nitidez y ruido medidos a escala normalizada (lado largo 2048 px)."""
    norm = resize_max(rgb_full, 2048)
    note = None if max(rgb_full.shape[:2]) >= 2048 else "imagen < 2048 px: sin normalizar"
    gray = cv2.cvtColor(norm, cv2.COLOR_RGB2GRAY).astype(np.float32)
    hh, ww = gray.shape
    cs = min(1024, hh, ww)
    y0, x0 = (hh - cs) // 2, (ww - cs) // 2
    crop = gray[y0:y0 + cs, x0:x0 + cs]
    lap = cv2.Laplacian(crop, cv2.CV_32F, ksize=3)
    gx = cv2.Sobel(crop, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(crop, cv2.CV_32F, 0, 1, ksize=3)
    mag = np.hypot(gx, gy)
    fs = min(512, cs)
    f0 = (cs - fs) // 2
    patch = crop[f0:f0 + fs, f0:f0 + fs]
    win = np.outer(np.hanning(fs), np.hanning(fs)).astype(np.float32)
    spec = np.abs(np.fft.fftshift(np.fft.fft2((patch - patch.mean()) * win))) ** 2
    fy, fx = np.meshgrid(np.fft.fftshift(np.fft.fftfreq(fs)), np.fft.fftshift(np.fft.fftfreq(fs)), indexing="ij")
    rad = np.hypot(fx, fy)
    band = rad > 0.01
    hf = float(spec[rad > 0.25].sum() / max(spec[band].sum(), 1e-9))
    detail = {
        "laplacian_var": float(lap.var()),
        "gradient_p90": float(np.percentile(mag, 90)),
        "gradient_p99": float(np.percentile(mag, 99)),
        "hf_energy_ratio": hf,
        "scale_note": note,
    }
    # Ruido: residuo de paso alto en bloques planos
    blur = cv2.GaussianBlur(gray, (0, 0), 1.0)
    resid = gray - blur
    k = 16
    m1 = cv2.blur(resid, (k, k))
    m2 = cv2.blur(resid * resid, (k, k))
    std = np.sqrt(np.maximum(m2 - m1 * m1, 0))
    gb = cv2.GaussianBlur(gray, (0, 0), 2.0)
    grad = cv2.blur(np.abs(cv2.Sobel(gb, cv2.CV_32F, 1, 0)) + np.abs(cv2.Sobel(gb, cv2.CV_32F, 0, 1)), (k, k))
    mean = cv2.blur(gray, (k, k))
    sl = (slice(k // 2, None, k), slice(k // 2, None, k))
    s_std, s_grad, s_mean = std[sl].ravel(), grad[sl].ravel(), mean[sl].ravel()
    ok = (s_mean > 25) & (s_mean < 230)
    noise: dict = {"method": "std del residuo paso-alto en el 15% de bloques más planos (índice relativo)"}
    if ok.sum() > 20:
        thr = np.percentile(s_grad[ok], 15)
        flat = ok & (s_grad <= thr)
        noise["luma_index"] = float(np.median(s_std[flat]))
        lab = cv2.cvtColor(norm.astype(np.float32) / 255.0, cv2.COLOR_RGB2Lab)
        cvals = []
        for ch in (1, 2):
            c = lab[..., ch]
            cr = c - cv2.GaussianBlur(c, (0, 0), 1.0)
            c1 = cv2.blur(cr, (k, k))
            c2 = cv2.blur(cr * cr, (k, k))
            cs_ = np.sqrt(np.maximum(c2 - c1 * c1, 0))[sl].ravel()
            cvals.append(float(np.median(cs_[flat])))
        noise["chroma_index"] = float(np.mean(cvals))
        # ruido por nivel de brillo (para detectar NR dependiente de la luminancia)
        by = {}
        for name, lo, hi in (("sombras", 25, 80), ("medios", 80, 170), ("luces", 170, 230)):
            mm = flat & (s_mean >= lo) & (s_mean < hi)
            by[name] = float(np.median(s_std[mm])) if mm.sum() > 5 else None
        noise["luma_index_by_level"] = by
    else:
        noise["luma_index"] = None
        noise["chroma_index"] = None
    return detail, noise


def vignetting(Y: np.ndarray) -> dict:
    hh, ww = Y.shape
    cy, cx = hh // 2, ww // 2
    c = Y[cy - int(hh * 0.15):cy + int(hh * 0.15), cx - int(ww * 0.15):cx + int(ww * 0.15)].mean()
    ch, cw = int(hh * 0.12), int(ww * 0.12)
    corners = np.mean([Y[:ch, :cw].mean(), Y[:ch, -cw:].mean(), Y[-ch:, :cw].mean(), Y[-ch:, -cw:].mean()])
    return {"corner_vs_center_stops": math.log2(max(corners, 1e-6) / max(c, 1e-6)),
            "note": "depende del contenido de la escena; fiable solo con escenas uniformes o pares"}


def descriptors(an: dict) -> dict:
    L50 = an["tone"]["midtone_L_p50"]
    brillo = ("muy oscura / low-key" if L50 < 30 else "oscura" if L50 < 40 else "media" if L50 < 58
              else "luminosa" if L50 < 70 else "muy luminosa / high-key")
    c = an["tone"]["contrast_p95_p5"]
    contraste = "bajo" if c < 55 else "medio" if c < 75 else "alto"
    lr = an["tone"]["local_to_global_contrast_ratio"] or 0
    local = "realce local fuerte (aspecto HDR/LTM)" if lr > 0.55 else "realce local moderado" if lr > 0.38 else "realce local suave"
    M = an["color"]["colorfulness_hasler"]
    sat = ("casi sin color" if M < 15 else "poco saturada" if M < 33 else "saturación moderada" if M < 45
           else "saturación media-alta" if M < 59 else "muy saturada" if M < 82 else "extremadamente saturada")
    ex = an["exposure"]
    luces = ("altas luces recortadas" if ex["highlight_clip_any_channel_pct"] > 1.0
             else "altas luces protegidas")
    sombras = "sombras empastadas" if ex["shadow_crush_pct"] > 2.0 else "sombras con detalle"
    return {"brillo": brillo, "contraste_global": contraste, "contraste_local": local, "saturacion": sat,
            "balance_render": an["white_balance"]["rendering_label"], "luces": luces, "sombras": sombras}


def analyze(path: str, max_side: int = 1024) -> dict:
    rgb, exif, cs, quality = load_photo(path)
    space = cs["name"]
    small = resize_max(rgb, max_side)
    lin = to_linear(small, space)
    xyz = rgb_lin_to_xyz(lin, space)
    lab = xyz_to_lab(xyz)
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    C = np.hypot(a, b)
    h = np.degrees(np.arctan2(b, a)) % 360
    Y = xyz[..., 1]
    exposure, tone = tone_and_exposure(L, Y, rgb)
    exposure["exif"] = exposure_from_exif(exif)
    an = {
        "file": os.path.basename(path),
        "image": {"width": int(rgb.shape[1]), "height": int(rgb.shape[0]),
                  "megapixels": rgb.shape[0] * rgb.shape[1] / 1e6, "jpeg_quality_est": quality},
        "color_space": cs,
        "exif": exif,
        "exposure": exposure,
        "tone": tone,
        "white_balance": white_balance(lin, xyz, L, a, b, C, small),
        "color": color(small, L, C, h),
    }
    an["detail"], an["noise"] = detail_and_noise(rgb)
    an["vignetting"] = vignetting(Y)
    an["descriptors"] = descriptors(an)
    return r(an, 4)


def _f(v):
    if isinstance(v, float):
        return f"{v:.4f}" if 0 < abs(v) < 0.1 else f"{v:.2f}"
    if isinstance(v, str):
        return re.sub(r"-?\d+\.\d{3,}", lambda m: f"{float(m.group()):.2f}", v)
    return v


def to_markdown(an: dict) -> str:
    ex, tn, wb, co, de, no = (an["exposure"], an["tone"], an["white_balance"], an["color"],
                              an["detail"], an["noise"])
    e = an["exif"]
    lines = [f"## Medidas de `{an['file']}`", ""]
    lines.append(f"- Resolución: {an['image']['width']}×{an['image']['height']} "
                 f"({an['image']['megapixels']:.1f} MP), calidad JPEG ≈ {_f(an['image']['jpeg_quality_est'])}, "
                 f"espacio de color: {an['color_space']['name']} ({an['color_space']['source']})")
    if e:
        lines.append(f"- Cámara: {e.get('make', '?')} {e.get('model', '?')} — "
                     f"t={e.get('exposure_time_s')} s, f/{e.get('f_number')}, ISO {e.get('iso')}, "
                     f"focal 35mm={e.get('focal_length_35mm')}, EV bias={e.get('exposure_bias_ev')}, "
                     f"WB={e.get('white_balance')}, flash={e.get('flash_fired')}")
    ee = ex["exif"]
    if ee.get("available"):
        lines.append(f"- EV100 = {ee['ev100']:.2f} → {ee['light_condition']}")
    lines += ["", "| Aspecto | Medida | Valor |", "|---|---|---|"]
    rows = [
        ("Brillo", "L* mediana (p50)", tn["midtone_L_p50"]),
        ("Brillo", "Clave (stops vs 18 %)", ex["key_stops_vs_18pct"]),
        ("Brillo", "L* p1 / p99", f"{tn['shadow_level_L_p1']} / {tn['highlight_level_L_p99']}"),
        ("Recorte", "Altas luces (algún canal ≥250) %", ex["highlight_clip_any_channel_pct"]),
        ("Recorte", "Sombras (todos ≤5) %", ex["shadow_crush_pct"]),
        ("Contraste", "L* p95−p5", tn["contrast_p95_p5"]),
        ("Contraste", "Local/global", tn["local_to_global_contrast_ratio"]),
        ("Balance", "Neutros a*/b*", f"{(wb['neutral'] or {}).get('a_mean')} / {(wb['neutral'] or {}).get('b_mean')}"),
        ("Balance", "CCT render neutros (K)", (wb["neutral"] or {}).get("cct_k")),
        ("Balance", "Fiabilidad", wb["reliability"]),
        ("Color", "Croma media C*", co["chroma_mean"]),
        ("Color", "Colorfulness (Hasler)", co["colorfulness_hasler"]),
        ("Detalle", "Energía alta frecuencia", de["hf_energy_ratio"]),
        ("Detalle", "Var. laplaciano", de["laplacian_var"]),
        ("Ruido", "Índice luma / croma", f"{no.get('luma_index')} / {no.get('chroma_index')}"),
        ("Viñeteo", "Esquinas vs centro (stops)", an["vignetting"]["corner_vs_center_stops"]),
    ]
    for asp, k, v in rows:
        lines.append(f"| {asp} | {k} | {_f(v)} |")
    lines += ["", "**Saturación por tono (C* medio, % de píxeles cromáticos):**", ""]
    for name, s in co["hue_sectors"].items():
        if s["C_mean"] is not None:
            lines.append(f"- {name}: C*={s['C_mean']:.1f}, h={s['h_mean']:.0f}°, {s['pct_of_chromatic']:.1f} % de los píxeles con color")
    lines += ["", "**Descriptores:** " + "; ".join(f"{k}: {v}" for k, v in an["descriptors"].items()), ""]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("--out", help="ruta del JSON de análisis (por defecto stdout)")
    ap.add_argument("--md", help="escribe también un resumen de medidas en Markdown")
    args = ap.parse_args()
    an = analyze(args.image)
    js = json.dumps(an, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(js)
    else:
        print(js)
    if args.md:
        with open(args.md, "w", encoding="utf-8") as f:
            f.write(to_markdown(an))


if __name__ == "__main__":
    main()
