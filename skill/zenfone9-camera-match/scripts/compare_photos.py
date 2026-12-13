#!/usr/bin/env python3
"""Compara la foto de referencia con una captura del Zenfone 9.

Uso:
    python compare_photos.py --ref referencia.jpg --test zenfone.jpg --out comparacion.json \
        [--paired] [--preview preview.jpg] [--cube modelo.cube] [--md comparacion.md]

Sin --paired: compara solo estadísticas globales (escenas distintas -> orientativo).
Con --paired (misma escena, idealmente trípode y misma hora): alinea las imágenes por
características (ORB + homografía) y ajusta un modelo separable

    salida ≈ T( encode( M · decode(zenfone) ) )

donde M es una matriz 3x3 en RGB lineal (≙ ganancias de WB + CCM) y T una curva tonal
1D monótona (≙ gamma / GTM / TONEMAP_CURVE). Esto coincide con el orden del pipeline
real (CCM en lineal -> curva tonal), así que M y T se pueden trasladar a Camera2 y a
Chromatix. El residuo por tono indica qué falta corregir con 2D/3D LUT (CV / TDL).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from analyze_photo import HUE_SECTORS, _hue_mask, analyze  # noqa: E402
from common import (delta_e2000, linear_to_linear_srgb, load_photo, r, resize_max,  # noqa: E402
                    rgb_lin_to_xyz, srgb_decode, srgb_encode, to_linear, xyz_to_lab)


# ---------------------------------------------------------------------------
def to_srgb_float(rgb_u8: np.ndarray, space: str) -> np.ndarray:
    """uint8 en `space` -> float sRGB codificado [0,1]."""
    lin = linear_to_linear_srgb(to_linear(rgb_u8, space), space)
    return srgb_encode(lin).astype(np.float32)


def align(ref: np.ndarray, test: np.ndarray, size: int = 1024) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict]:
    ref_s = resize_max((ref * 255).astype(np.uint8), size)
    test_s = resize_max((test * 255).astype(np.uint8), size)
    h, w = ref_s.shape[:2]
    info: dict = {"method": None}
    g1 = cv2.cvtColor(ref_s, cv2.COLOR_RGB2GRAY)
    g2 = cv2.cvtColor(test_s, cv2.COLOR_RGB2GRAY)
    # igualar histograma para que ORB empareje aunque el color/brillo difiera
    g1e, g2e = cv2.equalizeHist(g1), cv2.equalizeHist(g2)
    orb = cv2.ORB_create(5000)
    k1, d1 = orb.detectAndCompute(g1e, None)
    k2, d2 = orb.detectAndCompute(g2e, None)
    H = None
    if d1 is not None and d2 is not None and len(k1) > 50 and len(k2) > 50:
        bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
        matches = sorted(bf.match(d2, d1), key=lambda m: m.distance)[:1500]
        if len(matches) >= 30:
            src = np.float32([k2[m.queryIdx].pt for m in matches]).reshape(-1, 1, 2)
            dst = np.float32([k1[m.trainIdx].pt for m in matches]).reshape(-1, 1, 2)
            H, inl = cv2.findHomography(src, dst, cv2.RANSAC, 3.0)
            n_in = int(inl.sum()) if inl is not None else 0
            info.update({"matches": len(matches), "inliers": n_in})
            if H is None or n_in < 40:
                H = None
    if H is not None:
        warped = cv2.warpPerspective(test_s, H, (w, h), flags=cv2.INTER_LINEAR)
        mask = cv2.warpPerspective(np.full(test_s.shape[:2], 255, np.uint8), H, (w, h), flags=cv2.INTER_NEAREST)
        info["method"] = "ORB + homografía RANSAC"
    else:
        ar_r, ar_t = w / h, test_s.shape[1] / test_s.shape[0]
        warped = cv2.resize(test_s, (w, h), interpolation=cv2.INTER_AREA)
        mask = np.full((h, w), 255, np.uint8)
        info["method"] = "redimensionado directo (sin puntos de control fiables)"
        if abs(ar_r / ar_t - 1) > 0.02:
            info["warning"] = "relación de aspecto distinta y sin alineación: el modelo pareado no es fiable"
    mask = cv2.erode(mask, np.ones((15, 15), np.uint8))
    return ref_s.astype(np.float32) / 255, warped.astype(np.float32) / 255, mask > 0, info


def fit_matrix(X: np.ndarray, Y: np.ndarray) -> np.ndarray:
    keep = np.ones(len(X), bool)
    M = np.eye(3)
    for _ in range(3):
        sol, *_ = np.linalg.lstsq(X[keep], Y[keep], rcond=None)
        M = sol.T
        res = np.linalg.norm(X @ M.T - Y, axis=1)
        keep = res <= np.percentile(res, 85)
    return M


def fit_monotone(x: np.ndarray, y: np.ndarray, nbins: int = 48) -> tuple[np.ndarray, np.ndarray]:
    edges = np.linspace(0, 1, nbins + 1)
    idx = np.clip(np.digitize(x, edges) - 1, 0, nbins - 1)
    cnt = np.bincount(idx, minlength=nbins)
    sm = np.bincount(idx, weights=y, minlength=nbins)
    centers = (edges[:-1] + edges[1:]) / 2
    good = cnt >= 20
    if good.sum() < 4:
        return np.linspace(0, 1, 257), np.linspace(0, 1, 257)
    gi = np.where(good)[0]
    span = slice(gi[0], gi[-1] + 1)  # solo el rango con datos; fuera de él se ancla negro→0 y blanco→1
    c = centers[span]
    vals = np.interp(c, centers[good], sm[good] / cnt[good])
    if len(vals) >= 5:
        vals = np.convolve(np.pad(vals, 2, mode="edge"), np.ones(5) / 5, mode="valid")
    vals = np.clip(np.maximum.accumulate(vals), 0, 1)
    xs = np.linspace(0, 1, 257)
    ys = np.interp(xs, np.concatenate([[0.0], c, [1.0]]), np.concatenate([[0.0], vals, [1.0]]))
    ys = np.maximum.accumulate(np.clip(ys, 0, 1))
    return xs, ys


class Model:
    def __init__(self, M: np.ndarray, xs: np.ndarray, ys: np.ndarray):
        self.M, self.xs, self.ys = M, xs, ys

    def apply(self, enc: np.ndarray) -> np.ndarray:
        lin = srgb_decode(enc) @ self.M.T
        return np.interp(srgb_encode(lin), self.xs, self.ys).astype(np.float32)


def fit_model(ref_e: np.ndarray, test_e: np.ndarray) -> tuple[Model, dict]:
    sel = (np.all((test_e > 0.01) & (test_e < 0.98), axis=1) & np.all((ref_e > 0.01) & (ref_e < 0.98), axis=1))
    test_lin = srgb_decode(test_e)
    xs, ys = np.linspace(0, 1, 257), np.linspace(0, 1, 257)
    M = np.eye(3)
    for _ in range(4):
        ys_strict = ys + np.linspace(0, 1e-6, len(ys))
        target_lin = srgb_decode(np.interp(ref_e, ys_strict, xs))
        M = fit_matrix(test_lin[sel], target_lin[sel])
        # normalizar: el verde de un neutro queda en 1 (la exposición pasa a la curva T)
        w = M @ np.ones(3)
        if w[1] > 1e-6:
            M = M / w[1]
        z = srgb_encode(np.clip(test_lin @ M.T, 0, 1))
        xs, ys = fit_monotone(z[sel].ravel(), ref_e[sel].ravel())
    w = M @ np.ones(3)
    Mn = np.diag(1 / w) @ M
    info = {"pixels_used": int(sel.sum()), "neutral_gains_w": w, "matrix_M": M, "matrix_rows_sum1": Mn}
    return Model(M, xs, ys), info


def lab_of(enc: np.ndarray) -> np.ndarray:
    return xyz_to_lab(rgb_lin_to_xyz(srgb_decode(enc), "sRGB"))


def hue_residuals(lab_ref: np.ndarray, lab_pred: np.ndarray) -> dict:
    C_r = np.hypot(lab_ref[:, 1], lab_ref[:, 2])
    C_p = np.hypot(lab_pred[:, 1], lab_pred[:, 2])
    h_r = np.degrees(np.arctan2(lab_ref[:, 2], lab_ref[:, 1])) % 360
    h_p = np.degrees(np.arctan2(lab_pred[:, 2], lab_pred[:, 1])) % 360
    out = {}
    for name, lo, hi in HUE_SECTORS:
        m = (C_r > 10) & _hue_mask(h_r, lo, hi)
        if m.sum() < 50:
            out[name] = None
            continue
        dh = (h_p[m] - h_r[m] + 180) % 360 - 180
        out[name] = {"n": int(m.sum()), "chroma_ratio_ref_over_pred": float(C_r[m].mean() / max(C_p[m].mean(), 1e-6)),
                     "hue_shift_needed_deg": float(-np.median(dh)),
                     "lightness_diff_ref_minus_pred": float((lab_ref[m, 0] - lab_pred[m, 0]).mean())}
    return out


def flat_noise_index(gray: np.ndarray, valid: np.ndarray) -> float | None:
    k = 16
    resid = gray - cv2.GaussianBlur(gray, (0, 0), 1.0)
    m1 = cv2.blur(resid, (k, k))
    m2 = cv2.blur(resid * resid, (k, k))
    std = np.sqrt(np.maximum(m2 - m1 * m1, 0))
    gb = cv2.GaussianBlur(gray, (0, 0), 2.0)
    grad = cv2.blur(np.abs(cv2.Sobel(gb, cv2.CV_32F, 1, 0)) + np.abs(cv2.Sobel(gb, cv2.CV_32F, 0, 1)), (k, k))
    sl = (slice(k // 2, None, k), slice(k // 2, None, k))
    s, g, v = std[sl].ravel(), grad[sl].ravel(), valid[sl].ravel()
    if v.sum() < 20:
        return None
    flat = v & (g <= np.percentile(g[v], 15))
    return float(np.median(s[flat]))


def detail_pair(ref_a: np.ndarray, test_a: np.ndarray, mask: np.ndarray) -> dict:
    g1 = cv2.cvtColor((ref_a * 255).astype(np.uint8), cv2.COLOR_RGB2GRAY).astype(np.float32)
    g2 = cv2.cvtColor((test_a * 255).astype(np.uint8), cv2.COLOR_RGB2GRAY).astype(np.float32)
    ys, xs = np.where(mask)
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    c1, c2, cm = g1[y0:y1, x0:x1], g2[y0:y1, x0:x1], mask[y0:y1, x0:x1]
    l1 = cv2.Laplacian(c1, cv2.CV_32F)[cm].var()
    l2 = cv2.Laplacian(c2, cv2.CV_32F)[cm].var()
    n1, n2 = flat_noise_index(c1, cm), flat_noise_index(c2, cm)
    lc = []
    for g in (c1, c2):
        b = cv2.GaussianBlur(g, (0, 0), 0.02 * max(g.shape))
        lc.append(float(np.std((g - b)[cm]) / max(np.std(g[cm]), 1e-6)))
    return {"laplacian_var_ratio_ref_over_test": float(l1 / max(l2, 1e-6)),
            "noise_index_ref": n1, "noise_index_test": n2,
            "noise_ratio_ref_over_test": (n1 / n2) if (n1 and n2) else None,
            "local_contrast_ratio_ref_over_test": lc[0] / max(lc[1], 1e-6),
            "note": "medido en el mismo encuadre y escala tras alinear (más fiable que el análisis individual)"}


def write_cube(model: Model, path: str, n: int = 33) -> None:
    g = np.linspace(0, 1, n)
    bb, gg, rr = np.meshgrid(g, g, g, indexing="ij")
    grid = np.stack([rr.ravel(), gg.ravel(), bb.ravel()], axis=1)  # R varía más rápido
    out = np.clip(model.apply(grid), 0, 1)
    with open(path, "w") as f:
        f.write("TITLE \"zenfone9 -> referencia (modelo M + T)\"\nLUT_3D_SIZE %d\n" % n)
        for row in out:
            f.write("%.6f %.6f %.6f\n" % tuple(row))


def write_preview(ref_full: np.ndarray, test_full: np.ndarray, model: Model, path: str) -> None:
    hgt = 600
    def fit(img):
        hh, ww = img.shape[:2]
        return cv2.resize(img, (round(ww * hgt / hh), hgt), interpolation=cv2.INTER_AREA)
    t = fit(test_full)
    panels = [fit(ref_full), t, np.clip(model.apply(t.reshape(-1, 3)).reshape(t.shape), 0, 1)]
    labels = ["Referencia", "Zenfone 9 (actual)", "Zenfone 9 + modelo M+T"]
    out = []
    for p, lab in zip(panels, labels):
        u8 = (p * 255).astype(np.uint8).copy()
        cv2.putText(u8, lab, (12, 34), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(u8, lab, (12, 34), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2, cv2.LINE_AA)
        out.append(u8)
    cv2.imwrite(path, cv2.cvtColor(np.hstack(out), cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 90])


def stat_deltas(a_ref: dict, a_test: dict) -> dict:
    def g(an, *keys):
        v = an
        for k in keys:
            if v is None:
                return None
            v = v.get(k) if isinstance(v, dict) else None
        return v
    items = {
        "L_mediana": ("tone", "midtone_L_p50"),
        "clave_stops": ("exposure", "key_stops_vs_18pct"),
        "recorte_luces_pct": ("exposure", "highlight_clip_any_channel_pct"),
        "sombras_empastadas_pct": ("exposure", "shadow_crush_pct"),
        "contraste_p95_p5": ("tone", "contrast_p95_p5"),
        "contraste_local_ratio": ("tone", "local_to_global_contrast_ratio"),
        "neutros_a": ("white_balance", "neutral", "a_mean"),
        "neutros_b": ("white_balance", "neutral", "b_mean"),
        "grayworld_a": ("white_balance", "gray_world", "a_mean"),
        "grayworld_b": ("white_balance", "gray_world", "b_mean"),
        "croma_media": ("color", "chroma_mean"),
        "colorfulness": ("color", "colorfulness_hasler"),
        "energia_alta_frec": ("detail", "hf_energy_ratio"),
        "ruido_luma": ("noise", "luma_index"),
        "ruido_croma": ("noise", "chroma_index"),
        "vineteo_stops": ("vignetting", "corner_vs_center_stops"),
    }
    out = {}
    for name, path in items.items():
        vr, vt = g(a_ref, *path), g(a_test, *path)
        out[name] = {"ref": vr, "zenfone": vt,
                     "delta_ref_minus_zenfone": (vr - vt) if (vr is not None and vt is not None) else None}
    return out


def compare(ref_path: str, test_path: str, paired: bool, preview: str | None, cube: str | None) -> dict:
    a_ref, a_test = analyze(ref_path), analyze(test_path)
    res: dict = {"ref": os.path.basename(ref_path), "zenfone": os.path.basename(test_path),
                 "mode": "pareado (misma escena)" if paired else "no pareado (estadísticas globales)",
                 "stat_deltas": stat_deltas(a_ref, a_test), "warnings": []}
    if not paired:
        res["warnings"].append("Escenas distintas: las diferencias mezclan contenido y procesado; "
                               "úsalas solo como dirección orientativa.")
        return r(res, 4)
    ref_u8, _, cs_r, _ = load_photo(ref_path)
    test_u8, _, cs_t, _ = load_photo(test_path)
    ref_f = to_srgb_float(resize_max(ref_u8, 2048), cs_r["name"])
    test_f = to_srgb_float(resize_max(test_u8, 2048), cs_t["name"])
    ref_a, test_a, mask, ainfo = align(ref_f, test_f)
    res["alignment"] = ainfo
    if "warning" in ainfo:
        res["warnings"].append(ainfo["warning"])
    # versión suavizada y reducida para ajustar color (tolerante a pequeñas desalineaciones y ruido)
    s = 256 / max(mask.shape)
    size = (max(1, round(mask.shape[1] * s)), max(1, round(mask.shape[0] * s)))
    rb = cv2.resize(cv2.GaussianBlur(ref_a, (0, 0), 2), size, interpolation=cv2.INTER_AREA)
    tb = cv2.resize(cv2.GaussianBlur(test_a, (0, 0), 2), size, interpolation=cv2.INTER_AREA)
    mb = cv2.resize(mask.astype(np.uint8), size, interpolation=cv2.INTER_NEAREST) > 0
    ref_e, test_e = rb[mb].reshape(-1, 3), tb[mb].reshape(-1, 3)
    if len(ref_e) < 500:
        res["warnings"].append("Zona común demasiado pequeña tras alinear: no se ajusta modelo.")
        return r(res, 4)
    model, minfo = fit_model(ref_e, test_e)
    lab_r, lab_t = lab_of(ref_e), lab_of(test_e)
    pred = model.apply(test_e)
    lab_p = lab_of(pred)
    # solo curva tonal (sin matriz) como referencia de cuánto explica cada parte
    xs0, ys0 = fit_monotone(test_e.ravel(), ref_e.ravel())
    lab_tone = lab_of(np.interp(test_e, xs0, ys0))
    de0, de_tone, de_full = (delta_e2000(lab_r, lab_t), delta_e2000(lab_r, lab_tone), delta_e2000(lab_r, lab_p))
    Yr = rgb_lin_to_xyz(srgb_decode(ref_e), "sRGB")[:, 1]
    Yt = rgb_lin_to_xyz(srgb_decode(test_e), "sRGB")[:, 1]
    enc33 = np.linspace(0, 1, 33)
    T33 = np.interp(enc33, model.xs, model.ys)
    C_r = np.hypot(lab_r[:, 1], lab_r[:, 2])
    C_t = np.hypot(lab_t[:, 1], lab_t[:, 2])
    cm = (C_r > 5) | (C_t > 5)
    res["paired_model"] = {
        **minfo,
        "exposure_delta_stops_ref_minus_zenfone": math.log2(np.median(Yr) / max(np.median(Yt), 1e-6)),
        "chroma_ratio_ref_over_zenfone": float(C_r[cm].mean() / max(C_t[cm].mean(), 1e-6)),
        "deltaE2000": {
            "antes": {"media": float(de0.mean()), "mediana": float(np.median(de0)), "p95": float(np.percentile(de0, 95))},
            "solo_curva_tonal": {"media": float(de_tone.mean()), "p95": float(np.percentile(de_tone, 95))},
            "modelo_M_mas_T": {"media": float(de_full.mean()), "mediana": float(np.median(de_full)),
                               "p95": float(np.percentile(de_full, 95))},
        },
        "tone_curve_T_encoded_33": {"x": enc33, "y": T33},
        "camera2_tonemap_curve_33": {
            "assumes": "curva tonal actual del Zenfone ≈ sRGB; valida con TONEMAP_MODE_CONTRAST_CURVE",
            "points_in_out": [[float(srgb_decode(np.array(x))), float(y)] for x, y in zip(enc33, T33)]},
        "per_hue_residual_after_model": hue_residuals(lab_r, lab_p),
    }
    res["detail_pair"] = detail_pair(ref_a, test_a, mask)
    if preview:
        write_preview(ref_f, test_f, model, preview)
        res["preview"] = preview
    if cube:
        write_cube(model, cube)
        res["cube"] = cube
    return r(res, 4)


def to_markdown(c: dict) -> str:
    L = [f"## Comparación `{c['ref']}` (ref) vs `{c['zenfone']}` (Zenfone 9) — {c['mode']}", "",
         "| Métrica | Ref | Zenfone | Ref − Zenfone |", "|---|---|---|---|"]
    f = lambda v: f"{v:.2f}" if isinstance(v, float) else v  # noqa: E731
    for k, v in c["stat_deltas"].items():
        L.append(f"| {k} | {f(v['ref'])} | {f(v['zenfone'])} | {f(v['delta_ref_minus_zenfone'])} |")
    pm = c.get("paired_model")
    if pm:
        d = pm["deltaE2000"]
        L += ["", f"- Alineación: {c['alignment']['method']} (inliers: {c['alignment'].get('inliers')})",
              f"- ΔE2000 medio: antes {d['antes']['media']:.2f} → solo curva {d['solo_curva_tonal']['media']:.2f} "
              f"→ modelo M+T {d['modelo_M_mas_T']['media']:.2f} (p95 {d['modelo_M_mas_T']['p95']:.2f})",
              f"- Diferencia de exposición (ref − Zenfone): {pm['exposure_delta_stops_ref_minus_zenfone']:+.2f} EV",
              f"- Ganancias de neutro w (R,G,B): {pm['neutral_gains_w']}",
              f"- Matriz M (filas suman w): {pm['matrix_M']}",
              f"- Relación de croma ref/Zenfone: {pm['chroma_ratio_ref_over_zenfone']:.3f}", ""]
        dp = c["detail_pair"]
        L.append(f"- Nitidez (var. laplaciano ref/Zenfone): {dp['laplacian_var_ratio_ref_over_test']:.2f}; "
                 f"ruido ref/Zenfone: {dp['noise_ratio_ref_over_test']}; "
                 f"contraste local ref/Zenfone: {dp['local_contrast_ratio_ref_over_test']:.2f}")
    for w in c["warnings"]:
        L.append(f"- ⚠️ {w}")
    return "\n".join(L) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ref", required=True)
    ap.add_argument("--test", required=True, help="captura del Zenfone 9")
    ap.add_argument("--paired", action="store_true", help="misma escena: alinea y ajusta modelo M+T")
    ap.add_argument("--out", required=True)
    ap.add_argument("--preview", help="JPEG lado a lado: ref | Zenfone | Zenfone+modelo")
    ap.add_argument("--cube", help="exporta el modelo como LUT 3D .cube (33³) para previsualizar")
    ap.add_argument("--md", help="resumen en Markdown")
    a = ap.parse_args()
    c = compare(a.ref, a.test, a.paired, a.preview, a.cube)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=2)
    if a.md:
        with open(a.md, "w", encoding="utf-8") as f:
            f.write(to_markdown(c))
    print(json.dumps({k: c.get(k) for k in ("mode", "alignment", "warnings")}, ensure_ascii=False))
    if c.get("paired_model"):
        print("deltaE2000:", json.dumps(c["paired_model"]["deltaE2000"], ensure_ascii=False))


if __name__ == "__main__":
    main()
