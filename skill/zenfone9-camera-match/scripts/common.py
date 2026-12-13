"""Utilidades compartidas: carga de JPEG + EXIF, espacios de color y métricas de color.

Solo depende de numpy, Pillow y OpenCV (cv2).
"""
from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageOps

# ---------------------------------------------------------------------------
# Espacios de color (primarias -> XYZ, blanco D65)
# ---------------------------------------------------------------------------
RGB_TO_XYZ = {
    "sRGB": np.array([[0.4124564, 0.3575761, 0.1804375],
                      [0.2126729, 0.7151522, 0.0721750],
                      [0.0193339, 0.1191920, 0.9503041]], dtype=np.float64),
    "Display P3": np.array([[0.4865709, 0.2656677, 0.1982173],
                            [0.2289746, 0.6917385, 0.0792869],
                            [0.0000000, 0.0451134, 1.0439444]], dtype=np.float64),
    "Adobe RGB": np.array([[0.5767309, 0.1855540, 0.1881852],
                           [0.2973769, 0.6273491, 0.0752741],
                           [0.0270343, 0.0706872, 0.9911085]], dtype=np.float64),
}
XYZ_TO_SRGB = np.linalg.inv(RGB_TO_XYZ["sRGB"])
D65 = np.array([0.95047, 1.0, 1.08883])


def srgb_decode(x: np.ndarray) -> np.ndarray:
    """Valores codificados [0,1] -> lineales (curva sRGB, también usada por Display P3)."""
    x = np.clip(x, 0.0, 1.0)
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)


def srgb_encode(x: np.ndarray) -> np.ndarray:
    x = np.clip(x, 0.0, 1.0)
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1 / 2.4) - 0.055)


def decode_lut(space: str) -> np.ndarray:
    """LUT de 256 entradas uint8 -> lineal float32 para el espacio dado."""
    v = np.arange(256, dtype=np.float64) / 255.0
    if space == "Adobe RGB":
        return (v ** 2.19921875).astype(np.float32)
    return srgb_decode(v).astype(np.float32)


def to_linear(rgb_u8: np.ndarray, space: str) -> np.ndarray:
    return decode_lut(space)[rgb_u8]


def linear_to_linear_srgb(lin: np.ndarray, space: str) -> np.ndarray:
    """Convierte RGB lineal de `space` a RGB lineal con primarias sRGB."""
    if space == "sRGB":
        return lin
    m = (XYZ_TO_SRGB @ RGB_TO_XYZ[space]).astype(np.float32)
    return lin @ m.T


def rgb_lin_to_xyz(lin: np.ndarray, space: str) -> np.ndarray:
    return lin @ RGB_TO_XYZ[space].astype(np.float32).T


def xyz_to_lab(xyz: np.ndarray) -> np.ndarray:
    r = xyz / D65.astype(np.float32)
    eps = 216 / 24389
    kappa = 24389 / 27
    f = np.where(r > eps, np.cbrt(r), (kappa * r + 16) / 116)
    L = 116 * f[..., 1] - 16
    a = 500 * (f[..., 0] - f[..., 1])
    b = 200 * (f[..., 1] - f[..., 2])
    return np.stack([L, a, b], axis=-1)


def xyz_to_xy(xyz: np.ndarray) -> tuple[float, float]:
    s = float(np.sum(xyz))
    if s <= 0:
        return (0.3127, 0.3290)
    return (float(xyz[0] / s), float(xyz[1] / s))


def cct_mccamy(x: float, y: float) -> float | None:
    """CCT aproximada (K) por McCamy. Válida aprox. 2000-12500 K cerca del locus."""
    if not (0.2 < x < 0.6 and 0.2 < y < 0.5):
        return None
    n = (x - 0.3320) / (0.1858 - y)
    cct = 449 * n ** 3 + 3525 * n ** 2 + 6823.3 * n + 5520.33
    if not (1500 < cct < 25000):
        return None
    return float(cct)


def delta_e2000(lab1: np.ndarray, lab2: np.ndarray) -> np.ndarray:
    """CIEDE2000 vectorizado. lab1, lab2: (..., 3)."""
    L1, a1, b1 = lab1[..., 0], lab1[..., 1], lab1[..., 2]
    L2, a2, b2 = lab2[..., 0], lab2[..., 1], lab2[..., 2]
    C1 = np.hypot(a1, b1)
    C2 = np.hypot(a2, b2)
    Cb = (C1 + C2) / 2
    G = 0.5 * (1 - np.sqrt(Cb ** 7 / (Cb ** 7 + 25.0 ** 7)))
    a1p = (1 + G) * a1
    a2p = (1 + G) * a2
    C1p = np.hypot(a1p, b1)
    C2p = np.hypot(a2p, b2)
    h1p = np.degrees(np.arctan2(b1, a1p)) % 360
    h2p = np.degrees(np.arctan2(b2, a2p)) % 360
    dLp = L2 - L1
    dCp = C2p - C1p
    dhp = h2p - h1p
    dhp = np.where(dhp > 180, dhp - 360, dhp)
    dhp = np.where(dhp < -180, dhp + 360, dhp)
    dhp = np.where(C1p * C2p == 0, 0, dhp)
    dHp = 2 * np.sqrt(C1p * C2p) * np.sin(np.radians(dhp) / 2)
    Lbp = (L1 + L2) / 2
    Cbp = (C1p + C2p) / 2
    hsum = h1p + h2p
    hbp = np.where(np.abs(h1p - h2p) > 180, (hsum + 360) / 2, hsum / 2)
    hbp = np.where(C1p * C2p == 0, hsum, hbp)
    T = (1 - 0.17 * np.cos(np.radians(hbp - 30)) + 0.24 * np.cos(np.radians(2 * hbp))
         + 0.32 * np.cos(np.radians(3 * hbp + 6)) - 0.20 * np.cos(np.radians(4 * hbp - 63)))
    dtheta = 30 * np.exp(-(((hbp - 275) / 25) ** 2))
    Rc = 2 * np.sqrt(Cbp ** 7 / (Cbp ** 7 + 25.0 ** 7))
    Sl = 1 + 0.015 * (Lbp - 50) ** 2 / np.sqrt(20 + (Lbp - 50) ** 2)
    Sc = 1 + 0.045 * Cbp
    Sh = 1 + 0.015 * Cbp * T
    Rt = -np.sin(np.radians(2 * dtheta)) * Rc
    return np.sqrt((dLp / Sl) ** 2 + (dCp / Sc) ** 2 + (dHp / Sh) ** 2
                   + Rt * (dCp / Sc) * (dHp / Sh))


def rgb_u8_to_lab(rgb_u8: np.ndarray, space: str) -> np.ndarray:
    lin = to_linear(rgb_u8, space)
    return xyz_to_lab(rgb_lin_to_xyz(lin, space))


# ---------------------------------------------------------------------------
# Carga de imagen y metadatos
# ---------------------------------------------------------------------------
_ENUMS = {
    "metering_mode": {0: "desconocido", 1: "promedio", 2: "ponderado al centro", 3: "puntual",
                      4: "multipunto", 5: "matricial/patrón", 6: "parcial"},
    "white_balance": {0: "auto", 1: "manual"},
    "exposure_mode": {0: "auto", 1: "manual", 2: "auto bracket"},
    "exposure_program": {0: "no definido", 1: "manual", 2: "programa normal", 3: "prioridad apertura",
                         4: "prioridad obturación", 5: "creativo", 6: "acción", 7: "retrato", 8: "paisaje"},
    "color_space": {1: "sRGB", 2: "Adobe RGB", 65535: "sin calibrar"},
    "scene_capture_type": {0: "estándar", 1: "paisaje", 2: "retrato", 3: "nocturna"},
}


def _num(v: Any) -> float | None:
    try:
        if isinstance(v, (tuple, list)):
            if len(v) == 2 and not isinstance(v[0], (tuple, list)):
                return float(v[0]) / float(v[1]) if float(v[1]) else None
            return _num(v[0])
        return float(v)
    except Exception:
        return None


def read_exif(img: Image.Image) -> dict:
    out: dict[str, Any] = {}
    ex = img.getexif()
    for tag, name in {0x010F: "make", 0x0110: "model", 0x0131: "software"}.items():
        if tag in ex:
            out[name] = str(ex[tag]).replace("\x00", "").strip()
    try:
        sub = ex.get_ifd(0x8769)
    except Exception:
        sub = {}
    numeric = {0x829A: "exposure_time_s", 0x829D: "f_number", 0x8827: "iso", 0x8833: "iso_rei",
               0x9204: "exposure_bias_ev", 0x920A: "focal_length_mm", 0xA405: "focal_length_35mm",
               0x9203: "brightness_apex", 0xA404: "digital_zoom_ratio"}
    for tag, name in numeric.items():
        if tag in sub:
            val = _num(sub[tag])
            if val is not None and math.isfinite(val):
                out[name] = val
    if out.get("iso") in (None, 65535.0) and out.get("iso_rei"):
        out["iso"] = out["iso_rei"]
    out.pop("iso_rei", None)
    enums = {0x9207: "metering_mode", 0xA403: "white_balance", 0xA402: "exposure_mode",
             0x8822: "exposure_program", 0xA001: "color_space", 0xA406: "scene_capture_type"}
    for tag, name in enums.items():
        if tag in sub:
            code = int(_num(sub[tag]) or 0)
            out[name] = _ENUMS[name].get(code, str(code))
    if 0x9209 in sub:
        code = int(_num(sub[0x9209]) or 0)
        out["flash_fired"] = bool(code & 1)
    for tag, name in {0x9003: "datetime_original", 0xA433: "lens_make", 0xA434: "lens_model"}.items():
        if tag in sub:
            out[name] = str(sub[tag]).replace("\x00", "").strip()
    return out


def detect_color_space(img: Image.Image, exif: dict) -> dict:
    icc = img.info.get("icc_profile")
    if icc:
        def has(s: str) -> bool:
            return s.encode("ascii").lower() in icc.lower() or s.encode("utf-16-be") in icc
        for key, name in (("Display P3", "Display P3"), ("DCI-P3", "Display P3"), ("P3 D65", "Display P3"),
                          ("Adobe RGB", "Adobe RGB"), ("sRGB", "sRGB")):
            if has(key):
                return {"name": name, "source": "icc"}
        return {"name": "sRGB", "source": "icc-desconocido (se asume sRGB)"}
    if exif.get("color_space") == "Adobe RGB":
        return {"name": "Adobe RGB", "source": "exif"}
    return {"name": "sRGB", "source": "exif" if exif.get("color_space") == "sRGB" else "por defecto"}


_STD_LUMA_QT = np.array([16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55,
                         14, 13, 16, 24, 40, 57, 69, 56, 14, 17, 22, 29, 51, 87, 80, 62,
                         18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113, 92,
                         49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99])


def jpeg_quality_estimate(qtables: dict | None) -> float | None:
    """Calidad JPEG aproximada (escala libjpeg) a partir de la tabla de luminancia."""
    if not qtables or 0 not in qtables:
        return None
    q = np.array(list(qtables[0]), dtype=np.float64)
    if q.size != 64:
        return None
    s = 100.0 * q.sum() / _STD_LUMA_QT.sum()
    quality = (200 - s) / 2 if s <= 100 else 5000 / s
    return float(np.clip(quality, 1, 100))


def load_photo(path: str) -> tuple[np.ndarray, dict, dict, float | None]:
    """Devuelve (rgb uint8 HxWx3 ya orientado, exif, espacio de color, calidad JPEG)."""
    img = Image.open(path)
    exif = read_exif(img)
    cs = detect_color_space(img, exif)
    quality = jpeg_quality_estimate(getattr(img, "quantization", None))
    img = ImageOps.exif_transpose(img)
    if img.mode != "RGB":
        img = img.convert("RGB")
    return np.ascontiguousarray(np.asarray(img)), exif, cs, quality


def resize_max(rgb: np.ndarray, max_side: int) -> np.ndarray:
    h, w = rgb.shape[:2]
    s = max_side / max(h, w)
    if s >= 1:
        return rgb
    return cv2.resize(rgb, (max(1, round(w * s)), max(1, round(h * s))), interpolation=cv2.INTER_AREA)


def r(x: Any, nd: int = 3) -> Any:
    """Redondeo seguro para JSON."""
    if x is None:
        return None
    if isinstance(x, (np.floating, float)):
        if not math.isfinite(float(x)):
            return None
        return round(float(x), nd)
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, np.ndarray):
        return [r(v, nd) for v in x.tolist()]
    if isinstance(x, (list, tuple)):
        return [r(v, nd) for v in x]
    if isinstance(x, dict):
        return {k: r(v, nd) for k, v in x.items()}
    return x
