#!/usr/bin/env python3
"""Construye la configuración por capas para replicar la foto de referencia en el Zenfone 9.

Uso:
    python build_config.py --analysis ref_analisis.json [--comparison comparacion.json] \
        [--camera auto|main|main_2x|ultrawide|front] [--profile mi_perfil.json] \
        [--current-meta zenfone_meta.json] --out config.json [--md informe_borrador.md]

--current-meta (opcional): JSON con los metadatos de la captura actual del Zenfone
(CaptureResult), p. ej. {"colorCorrection.transform": [[...],[...],[...]],
"colorCorrection.gains": [R, Geven, Godd, B]}. Si se da, la CCM nueva se calcula ya compuesta.

Capas generadas (ver references/layer_mapping.md):
  camera2         -> parámetros de captura Android (validación rápida, sin recompilar)
  sensor_kernel   -> tiempo de integración / ganancias en registros del sensor (cam_sensor)
  isp_chromatix   -> AEC, AWB, CCM, gamma/GTM, LTM, saturación por tono, ASF, ANR/TF, LSC
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from common import r  # noqa: E402

DEFAULT_PROFILE = os.path.join(HERE, "..", "assets", "zenfone9_profile.json")

TOL = {"deltaE2000_media": 3.0, "deltaE2000_p95": 7.0, "exposicion_ev": 0.2, "neutros_ab": 1.5,
       "ratio_croma": [0.95, 1.05], "ratio_contraste_local": [0.9, 1.1], "ratio_nitidez": [0.8, 1.25],
       "ratio_ruido": [0.8, 1.25]}


def load(path: str | None) -> dict | None:
    if not path:
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def pick(cam: dict, profile: dict, key: str, warnings: list, label: str):
    v = cam.get(key)
    if v is None or (isinstance(v, list) and any(x is None for x in v)):
        fb = profile["fallbacks"].get(key)
        if isinstance(v, list) and isinstance(fb, list):
            v = [a if a is not None else b for a, b in zip(v, fb)]
        else:
            v = fb
        warnings.append(f"{label}: '{key}' sin verificar, uso valor genérico {v}")
    return v


def choose_camera(an: dict, profile: dict, requested: str) -> tuple[str, str]:
    cams = profile["cameras"]
    if requested != "auto":
        return requested, "elegida por el usuario"
    f35 = an["exif"].get("focal_length_35mm")
    if not f35:
        return "main", "EXIF sin focal equivalente: se usa la principal por defecto"
    cands = {k: v["focal_35mm"] for k, v in cams.items() if k != "front"}
    best = min(cands, key=lambda k: abs(math.log(f35 / cands[k])))
    reason = (f"focal equivalente de la referencia {f35:g} mm → la más cercana es {best} "
              f"({cands[best]:g} mm). Si es un selfie, usa --camera front.")
    if abs(math.log(f35 / cands[best])) > math.log(1.35):
        reason += " Diferencia de encuadre notable: la perspectiva/campo de visión no coincidirá."
    return best, reason


def exposure_plan(an: dict, cam: dict, profile: dict, cmp_: dict | None, warnings: list, label: str) -> dict:
    e = an["exif"]
    t, n, iso = e.get("exposure_time_s"), e.get("f_number"), e.get("iso")
    iso_min, iso_max = pick(cam, profile, "iso_range", warnings, label)
    t_min, t_max = pick(cam, profile, "exposure_time_range_s", warnings, label)
    plan: dict = {"source": None}
    delta = None
    if cmp_ and cmp_.get("paired_model"):
        delta = cmp_["paired_model"]["exposure_delta_stops_ref_minus_zenfone"]
    if t and n and iso:
        product = iso * t * (cam["aperture"] / n) ** 2  # ISO·s necesario con la apertura del Zenfone
        plan["source"] = "EXIF de la referencia (igualando exposición fotométrica, corrige diferencia de apertura)"
        plan["aperture_correction_ev"] = 2 * math.log2(cam["aperture"] / n)
        tz = min(max(t, t_min), t_max)
        isoz = product / tz
        if isoz < iso_min:
            isoz = iso_min
            tz = min(max(product / iso_min, t_min), t_max)
        elif isoz > iso_max:
            isoz = iso_max
            tz = min(max(product / iso_max, t_min), t_max)
        residual = math.log2(product / (isoz * tz))
        plan.update({"exposure_time_s": tz, "iso": isoz, "residual_ev_not_reachable": residual,
                     "ref": {"t": t, "f": n, "iso": iso, "ev100": an["exposure"]["exif"].get("ev100")}})
        if abs(residual) > 0.1:
            warnings.append(f"La exposición de la referencia no cabe en los rangos del sensor ({residual:+.2f} EV); "
                            "compensa con la curva tonal o acepta la diferencia.")
        if tz > 1 / 15:
            plan["handheld_note"] = "Tiempo largo: el gimbal ayuda en la principal, pero usa trípode para validar."
        if e.get("flash_fired"):
            warnings.append("La referencia usó flash: la exposición EXIF no es reproducible con luz ambiente.")
        if delta is not None:
            plan["paired_correction_ev"] = delta
            plan["note_paired"] = ("La comparación pareada mide la diferencia de brillo final; si aplicas la curva T "
                                   "del modelo no sumes además esta corrección (ya está incluida en T).")
    else:
        plan["source"] = "sin EXIF de exposición: usa AE automática y ajusta con compensación"
    if delta is not None:
        step = cam.get("ae_compensation_step_ev")
        plan["ae_compensation_ev"] = delta
        plan["ae_compensation_steps"] = round(delta / step) if step else None
        if not step:
            plan["ae_compensation_steps_note"] = "divide los EV por CONTROL_AE_COMPENSATION_STEP del dispositivo"
    return plan


def sensor_registers(plan: dict, cam: dict, profile: dict, warnings: list, label: str) -> dict:
    out: dict = {"sensor": cam.get("sensor"),
                 "where": ("En CamX el AEC calcula exposición/ganancia por frame y la librería del sensor (userspace, "
                           "XML del sensor module) las convierte a registros; el kernel (camera-kernel, "
                           "cam_sensor_module) solo ejecuta los paquetes I2C/CCI. Forzar valores en el kernel sirve "
                           "para experimentos con exposición fija; para cambios permanentes edita la fórmula/límites en "
                           "el driver del sensor o en el tuning AEC. El color (WB, CCM, saturación), la curva tonal, la nitidez y el ruido "
                           "no se controlan desde el kernel: viven en el tuning Chromatix del ISP o se emulan con Camera2. "
                           "Desde el kernel solo puedes además alterar los datos OTP (ratios AWB, LSC) que lee cam_eeprom.")}
    if "exposure_time_s" not in plan:
        out["status"] = "sin exposición objetivo (no hay EXIF): calcula a partir de la AE una vez validada"
        return out
    tm = cam.get("timing", {})
    llp, pclk, margin = tm.get("line_length_pck"), tm.get("vt_pixel_clk_hz"), tm.get("frame_length_margin_lines")
    exp: dict = {"exposure_time_s": plan["exposure_time_s"],
                 "formula": "line_time = line_length_pck / vt_pixel_clk; coarse_integration = round(t / line_time); "
                            "frame_length_lines >= coarse_integration + margen"}
    if llp and pclk:
        lt = llp / pclk
        lines = max(1, round(plan["exposure_time_s"] / lt))
        exp.update({"line_time_us": lt * 1e6, "coarse_integration_lines": lines})
        if margin is not None:
            exp["min_frame_length_lines"] = lines + margin
    else:
        exp["pending"] = "rellena timing.line_length_pck y vt_pixel_clk_hz del modo en uso (XML del sensor)"
    out["exposure"] = exp
    g = cam.get("gain", {})
    base = g.get("base_iso") or profile["fallbacks"]["base_iso"]
    amax = g.get("max_analog_gain") or profile["fallbacks"]["max_analog_gain"]
    if not g.get("base_iso") or not g.get("max_analog_gain"):
        warnings.append(f"{label}: base_iso / max_analog_gain sin verificar (uso {base} / {amax}x)")
    total = max(1.0, plan["iso"] / base)
    ag = min(total, amax)
    dg = total / ag
    formula = g.get("formula_guess")
    if formula == "sony_1024":
        code, ftxt = round(1024 - 1024 / ag), "code = 1024 − 1024/ganancia (típica en Sony recientes)"
    elif formula == "sony_512":
        code, ftxt = round(512 - 512 / ag), "code = 512 − 512/ganancia (típica en Sony más antiguos)"
    else:
        code, ftxt = None, "desconocida"
    dcode = round(dg * 256)
    out["gain"] = {"total_x": total, "analog_x": ag, "digital_x": dg, "analog_code": code,
                   "analog_formula": ftxt, "formula_verified": bool(g.get("formula_verified")),
                   "digital_code_8p8": dcode}
    if not g.get("formula_verified"):
        warnings.append(f"{label}: la fórmula de ganancia analógica es una suposición; confírmala en el XML del "
                        "sensor (conversión de ganancia) o en la hoja de datos antes de escribir registros.")
    regs = []
    lines = exp.get("coarse_integration_lines")
    if lines is not None:
        regs += [("0x0202", "COARSE_INTEGRATION_TIME[15:8]", (lines >> 8) & 0xFF),
                 ("0x0203", "COARSE_INTEGRATION_TIME[7:0]", lines & 0xFF)]
        if "min_frame_length_lines" in exp:
            fl = exp["min_frame_length_lines"]
            regs = [("0x0340", "FRAME_LENGTH_LINES[15:8]", (fl >> 8) & 0xFF),
                    ("0x0341", "FRAME_LENGTH_LINES[7:0]", fl & 0xFF)] + regs
    if code is not None:
        regs += [("0x0204", "ANA_GAIN_GLOBAL[15:8]", (code >> 8) & 0xFF), ("0x0205", "ANA_GAIN_GLOBAL[7:0]", code & 0xFF)]
    regs += [("0x020E", "DIG_GAIN_GLOBAL[15:8]", (dcode >> 8) & 0xFF), ("0x020F", "DIG_GAIN_GLOBAL[7:0]", dcode & 0xFF)]
    out["ccs_register_writes"] = {
        "note": ("Direcciones estándar MIPI CCS/SMIA usadas por la mayoría de sensores Sony; VERIFICA cada una en "
                 "la hoja de datos/XML del sensor. Envuélvelas con GROUPED_PARAMETER_HOLD (0x0104=1 antes, 0x0104=0 "
                 "después) para que se apliquen en el mismo frame."),
        "sequence": [{"addr": "0x0104", "name": "GROUPED_PARAMETER_HOLD", "value": "0x01"}]
                    + [{"addr": a, "name": nme, "value": f"0x{v:02X}"} for a, nme, v in regs]
                    + [{"addr": "0x0104", "name": "GROUPED_PARAMETER_HOLD", "value": "0x00"}],
    }
    return out


def mat_mul(a, b):
    return (np.array(a, float) @ np.array(b, float)).tolist()


def build(an: dict, cmp_: dict | None, profile: dict, cam_req: str, meta: dict | None) -> dict:
    warnings: list = []
    cam_id, why = choose_camera(an, profile, cam_req)
    cam = dict(profile["cameras"][cam_id])
    if "derived_from" in cam:
        base = profile["cameras"][cam["derived_from"]]
        cam = {**base, **cam}
    label = f"[{cam_id}]"
    plan = exposure_plan(an, cam, profile, cmp_, warnings, label)
    pm = (cmp_ or {}).get("paired_model")
    dp = (cmp_ or {}).get("detail_pair")
    wb = an["white_balance"]
    neutral = wb.get("neutral")
    conf = {}

    # ---------------- Camera2 ----------------
    bias = None
    if neutral:
        bias = [neutral["R_over_G"], 1.0, neutral["B_over_G"]]
    c2_auto = {
        "android.control.mode": "AUTO",
        "android.control.aeExposureCompensation_ev": plan.get("ae_compensation_ev"),
        "android.control.aeExposureCompensation_steps": plan.get("ae_compensation_steps"),
        "awb": ("Camera2 no permite sesgar la AWB automática: bloquea AWB (CONTROL_AWB_LOCK), lee "
                "colorCorrection.gains/transform del CaptureResult y aplica el sesgo en modo manual (estrategia B), "
                "o usa vendor tags de CamX si ASUS los expone (revisa la lista en dumpsys media.camera)."),
    }
    c2_manual: dict = {
        "android.control.mode": "OFF",
        "android.control.aeMode": "OFF",
        "android.control.awbMode": "OFF",
        "android.sensor.exposureTime_ns": round(plan["exposure_time_s"] * 1e9) if "exposure_time_s" in plan else None,
        "android.sensor.sensitivity": round(plan["iso"]) if "iso" in plan else None,
        "android.sensor.frameDuration_ns": (max(round(plan["exposure_time_s"] * 1e9), 33333333)
                                            if "exposure_time_s" in plan else None),
        "android.colorCorrection.mode": "TRANSFORM_MATRIX",
    }
    if pm:
        M = pm["matrix_M"]
        c2_manual["colorCorrection_premultiplier_M"] = M
        if meta and meta.get("colorCorrection.transform"):
            c2_manual["android.colorCorrection.transform"] = mat_mul(M, meta["colorCorrection.transform"])
            c2_manual["android.colorCorrection.gains"] = meta.get("colorCorrection.gains")
            c2_manual["transform_note"] = "transform = M × transform_actual (gains sin cambio)"
        else:
            c2_manual["android.colorCorrection.transform"] = None
            c2_manual["transform_note"] = ("Captura un frame en auto, lee colorCorrection.transform (T_act) y "
                                           "gains del CaptureResult; usa transform = M × T_act con las mismas gains.")
        c2_manual["android.tonemap.mode"] = "CONTRAST_CURVE"
        c2_manual["android.tonemap.curve_points_in_out"] = pm["camera2_tonemap_curve_33"]["points_in_out"]
        c2_manual["tonemap_note"] = pm["camera2_tonemap_curve_33"]["assumes"] + " (misma curva para R, G y B)"
        conf["camera2_color"] = "alta (modelo pareado)"
    else:
        if bias:
            c2_manual["colorCorrection_bias_diag"] = bias
            c2_manual["transform_note"] = ("Sin captura pareada: aplica el sesgo de render de la referencia como "
                                           "transform = diag(bias) × T_act (T_act leído del CaptureResult en auto).")
        c2_manual["android.tonemap.mode"] = "HIGH_QUALITY (hasta tener captura pareada)"
        conf["camera2_color"] = "baja (sin captura pareada)" if bias else "muy baja"
    edge = nr = None
    if dp:
        sr = dp["laplacian_var_ratio_ref_over_test"]
        edge = "HIGH_QUALITY" if sr > 1.15 else ("FAST u OFF" if sr < 0.85 else "mantener")
        nrr = dp.get("noise_ratio_ref_over_test")
        if nrr:
            nr = "HIGH_QUALITY" if nrr < 0.8 else ("MINIMAL o FAST" if nrr > 1.25 else "mantener")
    c2_manual["android.edge.mode"] = edge or "HIGH_QUALITY (ajustar tras comparar nitidez)"
    c2_manual["android.noiseReduction.mode"] = nr or "HIGH_QUALITY (ajustar tras comparar ruido)"

    # ---------------- ISP / Chromatix ----------------
    tn, co = an["tone"], an["color"]
    isp: dict = {
        "targets_from_reference": {
            "L_p50": tn["midtone_L_p50"], "L_p1": tn["shadow_level_L_p1"], "L_p99": tn["highlight_level_L_p99"],
            "highlight_clip_pct": an["exposure"]["highlight_clip_any_channel_pct"],
            "contrast_p95_p5": tn["contrast_p95_p5"], "local_contrast_ratio": tn["local_to_global_contrast_ratio"],
            "neutral_ab": [neutral["a_mean"], neutral["b_mean"]] if neutral else None,
            "neutral_cct_k": neutral["cct_k"] if neutral else None,
            "chroma_mean": co["chroma_mean"], "colorfulness": co["colorfulness_hasler"],
            "hue_sectors": {k: {"C": v["C_mean"], "h": v["h_mean"]} for k, v in co["hue_sectors"].items()
                            if v["C_mean"] is not None},
            "skin": co["skin_candidate"],
        }
    }
    isp["aec"] = {
        "luma_target_scale": 2 ** plan["ae_compensation_ev"] if plan.get("ae_compensation_ev") is not None else None,
        "highlight_protection": None,
    }
    sd = (cmp_ or {}).get("stat_deltas", {})
    clip_d = (sd.get("recorte_luces_pct") or {}).get("delta_ref_minus_zenfone")
    if clip_d is not None:
        isp["aec"]["highlight_protection"] = ("aumentar (la referencia recorta menos)" if clip_d < -0.5 else
                                              "reducir (la referencia acepta más recorte)" if clip_d > 0.5 else "mantener")
    isp["awb"] = {
        "render_bias_gains_RGB": bias,
        "relative_gains_from_pair": pm["neutral_gains_w"] if pm else None,
        "how": ("Aplica el sesgo como desplazamiento del punto blanco objetivo de la AWB (preferencia de "
                "calidez/tinte por CCT) o multiplicando las ganancias de WB de salida; los neutros deben acabar con "
                + (f"a*≈{neutral['a_mean']:.1f}, b*≈{neutral['b_mean']:.1f}." if neutral else "a*, b* ≈ 0 (sin neutros fiables).")),
        "reliability": wb["reliability"],
    }
    isp["color_correction"] = {
        "ccm_premultiplier_rows_sum1": pm["matrix_rows_sum1"] if pm else None,
        "how": "CCM_nueva = M_norm × CCM_actual, en cada tabla de iluminante (las filas de M_norm suman 1: no "
               "cambia el blanco). Repite la medición con iluminantes A/TL84/D65 si la CCM se interpola por CCT.",
        "global_saturation_scale": pm["chroma_ratio_ref_over_zenfone"] if pm else None,
        "saturation_matrix_formula": "S(s) = s·I + (1−s)·[1,1,1]ᵀ·[0.2126, 0.7152, 0.0722] (lineal, conserva luminancia)",
    }
    isp["gamma_gtm"] = {
        "curve_T_encoded_33": pm["tone_curve_T_encoded_33"] if pm else None,
        "how": "gamma_nueva(x) = T(gamma_actual(x)). Si cambias GTM, mide de nuevo: GTM y gamma interactúan.",
    }
    lcr = (dp or {}).get("local_contrast_ratio_ref_over_test")
    isp["ltm"] = {"local_contrast_ratio_ref_over_zenfone": lcr,
                  "direction": None if lcr is None else ("subir fuerza LTM" if lcr > 1.1 else
                                                         "bajar fuerza LTM" if lcr < 0.9 else "mantener")}
    isp["per_hue_color"] = {
        "residual_after_model": pm["per_hue_residual_after_model"] if pm else None,
        "how": "Corrige con 2D LUT de tono/saturación (CV) o 3D LUT (TDL): por sector, multiplica croma por "
               "chroma_ratio_ref_over_pred y gira el tono hue_shift_needed_deg.",
    }
    isp["sharpening_asf"] = {"laplacian_ratio_ref_over_zenfone": (dp or {}).get("laplacian_var_ratio_ref_over_test"),
                             "how": "ratio>1 → más ganancia/menos umbral en ASF; ratio<1 → menos. Ajusta en pasos ±10–20 %."}
    isp["noise_anr_tf"] = {"noise_ratio_ref_over_zenfone": (dp or {}).get("noise_ratio_ref_over_test"),
                           "how": "ratio<1 (ref más limpia) → más ANR/TF; ratio>1 → menos (conserva textura)."}
    vd = (sd.get("vineteo_stops") or {}).get("delta_ref_minus_zenfone")
    isp["lsc"] = {"vignette_delta_stops": vd,
                  "how": "Solo con escenas uniformes: delta<0 → la referencia tiene más viñeteo (reduce la "
                         "compensación de LSC en las esquinas)."}
    conf["isp"] = "alta (modelo pareado)" if pm else "objetivos solamente (falta captura pareada)"

    # ---------------- Validación ----------------
    val = {"tolerances": TOL,
           "loop": ["Aplica la capa más rápida primero (Camera2) para validar dirección y magnitud.",
                    "Captura la misma escena con el Zenfone (trípode, misma hora/luz).",
                    "Ejecuta compare_photos.py --paired y regenera esta config con --comparison.",
                    "Cuando Camera2 cumpla tolerancias, traslada a Chromatix/driver y vuelve a medir."]}
    if pm:
        dE = pm["deltaE2000"]["modelo_M_mas_T"]["media"]
        val["predicted_deltaE_after_model"] = dE
        if dE > TOL["deltaE2000_media"]:
            warnings.append(f"Incluso con M+T queda ΔE medio {dE:.1f}: hace falta corrección por tono (2D/3D LUT) "
                            "o la alineación/iluminación no coincide.")
    return r({
        "schema_version": "1.0",
        "reference": {"file": an["file"], "camera": f"{an['exif'].get('make', '?')} {an['exif'].get('model', '?')}",
                      "descriptors": an["descriptors"]},
        "comparison_used": (cmp_ or {}).get("zenfone"),
        "target_camera": {"id": cam_id, "sensor": cam.get("sensor"), "aperture": cam.get("aperture"),
                          "focal_35mm": cam.get("focal_35mm"), "reason": why},
        "exposure_plan": plan,
        "layers": {
            "camera2": {"A_auto_con_compensacion": c2_auto, "B_manual_completo": c2_manual},
            "sensor_kernel": sensor_registers(plan, cam, profile, warnings, label),
            "isp_chromatix": isp,
        },
        "validation": val,
        "confidence": conf,
        "warnings": warnings + (cmp_ or {}).get("warnings", []),
    }, 4)


def _n(v, nd=2):
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    if isinstance(v, list):
        return "[" + ", ".join(_n(x, nd) for x in v) + "]"
    return str(v)


def to_markdown(cfg: dict, an_md: str | None) -> str:
    tc, ep, L = cfg["target_camera"], cfg["exposure_plan"], cfg["layers"]
    c2a, c2 = L["camera2"]["A_auto_con_compensacion"], L["camera2"]["B_manual_completo"]
    sk, isp = L["sensor_kernel"], L["isp_chromatix"]
    out = [f"# Informe: replicar `{cfg['reference']['file']}` con el Zenfone 9", "",
           "## 1. Descripción de la foto", "", "<<ESCRIBIR tras mirar la imagen: escena, luz, estilo, "
           "y cómo se traducen los descriptores medidos>>", ""]
    if an_md:
        out += ["## 2. Medidas", "", an_md.replace("## Medidas", "### Medidas"), ""]
    out += ["## 3. Cámara recomendada", "", f"**{tc['id']}** — {tc['sensor']}, f/{tc['aperture']}, "
            f"{tc['focal_35mm']} mm eq. {tc['reason']}", "",
            "## 4. Exposición", "", f"- Fuente: {ep.get('source')}"]
    if "exposure_time_s" in ep:
        t = ep["exposure_time_s"]
        out.append(f"- Objetivo: t = {t:.6g} s (≈1/{1 / t:.0f}), ISO {ep['iso']:.0f} "
                   f"(corrección por apertura {ep['aperture_correction_ev']:+.2f} EV; "
                   f"diferencia no alcanzable {ep['residual_ev_not_reachable']:+.2f} EV)")
    if ep.get("ae_compensation_ev") is not None:
        out.append(f"- Compensación AE si trabajas en auto: {ep['ae_compensation_ev']:+.2f} EV")
    if ep.get("note_paired"):
        out.append(f"- {ep['note_paired']}")
    out += ["", "## 5. Configuración por capa", "", "Detalle completo y valores exactos en `config.json`.", "",
            "### 5.1 Camera2 (validar primero, sin recompilar)", "",
            f"- Estrategia A (auto): `aeExposureCompensation` = {_n(c2a.get('android.control.aeExposureCompensation_ev'))} EV. "
            + c2a["awb"],
            f"- Estrategia B (manual): `exposureTime` = {_n(c2.get('android.sensor.exposureTime_ns'))} ns, "
            f"`sensitivity` = {_n(c2.get('android.sensor.sensitivity'))}, `colorCorrection.mode` = TRANSFORM_MATRIX, "
            f"`tonemap.mode` = {c2.get('android.tonemap.mode')}, `edge.mode` = {c2.get('android.edge.mode')}, "
            f"`noiseReduction.mode` = {c2.get('android.noiseReduction.mode')}."]
    if c2.get("colorCorrection_premultiplier_M"):
        out.append(f"- Pre-multiplicador de color M = {_n(c2['colorCorrection_premultiplier_M'], 3)}. {c2.get('transform_note')}")
    elif c2.get("colorCorrection_bias_diag"):
        out.append(f"- Sesgo de render diag = {_n(c2['colorCorrection_bias_diag'], 3)}. {c2.get('transform_note')}")
    if c2.get("android.tonemap.curve_points_in_out"):
        out.append(f"- Curva tonal: 33 puntos en `config.json` → `layers.camera2.B_manual_completo`. {c2.get('tonemap_note')}")
    out += ["", "### 5.2 Sensor / kernel", "", f"- {sk['where']}"]
    if "exposure" in sk:
        ex = sk["exposure"]
        out.append(f"- Exposición: {_n(ex.get('exposure_time_s'), 6)} s → "
                   + (f"{ex['coarse_integration_lines']} líneas (line time {ex['line_time_us']:.3f} µs)"
                      if "coarse_integration_lines" in ex else f"líneas pendientes: {ex.get('pending')}"))
        g = sk["gain"]
        out.append(f"- Ganancia: total {g['total_x']:.2f}x = analógica {g['analog_x']:.2f}x (code {g['analog_code']}, "
                   f"{g['analog_formula']}, verificada: {g['formula_verified']}) × digital {g['digital_x']:.2f}x "
                   f"(code 8.8 = {g['digital_code_8p8']})")
        out += ["", "| Dirección | Registro | Valor |", "|---|---|---|"]
        out += [f"| {w['addr']} | {w['name']} | {w['value']} |" for w in sk["ccs_register_writes"]["sequence"]]
        out += ["", f"> {sk['ccs_register_writes']['note']}"]
    else:
        out.append(f"- {sk.get('status')}")
    aw, cc, gm = isp["awb"], isp["color_correction"], isp["gamma_gtm"]
    out += ["", "### 5.3 ISP CamX / Chromatix", "",
            f"- AEC: escala de luma target {_n(isp['aec']['luma_target_scale'], 3)}; protección de luces: "
            f"{isp['aec']['highlight_protection'] or '—'}.",
            f"- AWB: sesgo de render (R,G,B) {_n(aw['render_bias_gains_RGB'], 3)}; ganancias relativas del par "
            f"{_n(aw['relative_gains_from_pair'], 3)}. {aw['how']}",
            f"- CCM: pre-multiplicador (filas suman 1) {_n(cc['ccm_premultiplier_rows_sum1'], 3)}; escala de saturación "
            f"global {_n(cc['global_saturation_scale'], 3)}. {cc['how']}",
            f"- Gamma/GTM: {'curva T de 33 puntos en config.json' if gm['curve_T_encoded_33'] else 'pendiente de captura pareada'}. {gm['how']}",
            f"- LTM: {isp['ltm']['direction'] or 'pendiente'} (ratio {_n(isp['ltm']['local_contrast_ratio_ref_over_zenfone'])}).",
            f"- Nitidez ASF: ratio {_n(isp['sharpening_asf']['laplacian_ratio_ref_over_zenfone'])}. {isp['sharpening_asf']['how']}",
            f"- Ruido ANR/TF: ratio {_n(isp['noise_anr_tf']['noise_ratio_ref_over_zenfone'])}. {isp['noise_anr_tf']['how']}"]
    ph = isp["per_hue_color"]["residual_after_model"]
    if ph:
        big = {k: v for k, v in ph.items() if v and (abs(v["hue_shift_needed_deg"]) > 2 or abs(v["chroma_ratio_ref_over_pred"] - 1) > 0.05)}
        out.append("- Por tono (2D/3D LUT): " + ("; ".join(f"{k}: croma ×{v['chroma_ratio_ref_over_pred']:.2f}, tono "
                   f"{v['hue_shift_needed_deg']:+.1f}°" for k, v in big.items()) if big else
                   "sin residuos relevantes tras M+T (<2° y <5 % de croma)."))
    t = isp["targets_from_reference"]
    out += [f"- Objetivos medidos en la referencia: L* p50 {_n(t['L_p50'])}, neutros a*/b* {_n(t['neutral_ab'])}, "
            f"C* medio {_n(t['chroma_mean'])}, contraste p95−p5 {_n(t['contrast_p95_p5'])}, contraste local {_n(t['local_contrast_ratio'])}.",
            "", "## 6. Plan de validación", ""]
    out += [f"{i + 1}. {s}" for i, s in enumerate(cfg["validation"]["loop"])]
    tol = cfg["validation"]["tolerances"]
    out.append(f"\nTolerancias: ΔE2000 medio ≤ {tol['deltaE2000_media']}, exposición ±{tol['exposicion_ev']} EV, "
               f"neutros ±{tol['neutros_ab']} a*/b*, croma {tol['ratio_croma']}.")
    if cfg["validation"].get("predicted_deltaE_after_model") is not None:
        out.append(f"ΔE2000 medio previsto tras aplicar M+T: {cfg['validation']['predicted_deltaE_after_model']:.2f}.")
    out += ["", "## 7. Confianza y advertencias", "",
            "- Confianza: " + "; ".join(f"{k}: {v}" for k, v in cfg["confidence"].items())]
    out += [f"- ⚠️ {w}" for w in cfg["warnings"]]
    return "\n".join(out) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--analysis", required=True)
    ap.add_argument("--comparison")
    ap.add_argument("--camera", default="auto", choices=["auto", "main", "main_2x", "ultrawide", "front"])
    ap.add_argument("--profile", default=DEFAULT_PROFILE)
    ap.add_argument("--current-meta")
    ap.add_argument("--out", required=True)
    ap.add_argument("--md")
    ap.add_argument("--analysis-md", help="Markdown de medidas (de analyze_photo --md) para incluir en el informe")
    a = ap.parse_args()
    cfg = build(load(a.analysis), load(a.comparison), load(a.profile), a.camera, load(a.current_meta))
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    if a.md:
        an_md = open(a.analysis_md, encoding="utf-8").read() if a.analysis_md else None
        with open(a.md, "w", encoding="utf-8") as f:
            f.write(to_markdown(cfg, an_md))
    print(json.dumps({"camera": cfg["target_camera"]["id"], "confidence": cfg["confidence"],
                      "warnings": len(cfg["warnings"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
