# Estructura de `config.json` (schema_version 1.0)

Generado por `build_config.py`. Todas las claves existen siempre; valen `null` cuando faltan datos (sin
EXIF, sin captura pareada, perfil sin rellenar).

```text
schema_version            "1.0"
reference                 file, camera (make model), descriptors (brillo, contraste, saturación, balance…)
comparison_used           nombre de la captura del Zenfone usada o null
target_camera             id (main | main_2x | ultrawide | front), sensor, aperture, focal_35mm, reason
exposure_plan             source, aperture_correction_ev, exposure_time_s, iso, residual_ev_not_reachable,
                          ref{t,f,iso,ev100}, paired_correction_ev, ae_compensation_ev, ae_compensation_steps
layers
  camera2
    A_auto_con_compensacion   control.mode AUTO, aeExposureCompensation (EV y pasos), nota AWB
    B_manual_completo         ae/awb OFF, exposureTime_ns, sensitivity, frameDuration_ns,
                              colorCorrection (premultiplier M o bias diag, transform compuesta si hay meta),
                              tonemap (CONTRAST_CURVE + puntos), edge.mode, noiseReduction.mode
  sensor_kernel           sensor, where (explicación de capas), exposure{líneas, line_time_us, fórmula},
                          gain{total/analog/digital, analog_code, fórmula, verified, digital_code_8p8},
                          ccs_register_writes{note, sequence[{addr,name,value}]}
  isp_chromatix           targets_from_reference, aec, awb, color_correction, gamma_gtm, ltm,
                          per_hue_color, sharpening_asf, noise_anr_tf, lsc
validation                tolerances, loop[pasos], predicted_deltaE_after_model
confidence                camera2_color, isp ("alta (modelo pareado)" / "baja" / "objetivos solamente")
warnings                  lista de avisos (valores sin verificar, flash, escenas no pareadas…)
```

## Tolerancias por defecto

| Medida | Objetivo |
|---|---|
| ΔE2000 medio / p95 | ≤ 3 / ≤ 7 |
| Exposición | ±0.2 EV |
| Neutros a*, b* | ±1.5 |
| Ratio de croma | 0.95–1.05 |
| Ratio de contraste local | 0.90–1.10 |
| Ratio de nitidez (var. laplaciano) | 0.80–1.25 |
| Ratio de ruido | 0.80–1.25 |

## Archivo `--current-meta` (opcional)

```json
{"colorCorrection.transform": [[1.71, -0.55, -0.16], [-0.21, 1.44, -0.23], [0.02, -0.62, 1.60]],
 "colorCorrection.gains": [2.05, 1.0, 1.0, 1.62]}
```
Valores leídos del `CaptureResult` de una captura en auto en la misma escena. Con ellos `build_config.py`
calcula `android.colorCorrection.transform = M × transform_actual`.
