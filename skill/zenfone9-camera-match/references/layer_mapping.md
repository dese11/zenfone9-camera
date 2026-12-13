# Mapeo entre capas: de una característica medida a un ajuste concreto

Este archivo explica **dónde vive cada perilla** en el Zenfone 9 (Snapdragon 8+ Gen 1, HAL CamX) y cómo
traducir cada métrica de `analyze_photo.py` / `compare_photos.py` a cada capa. Léelo antes de proponer
cambios de kernel: la mayor parte del "look" (color, curva, nitidez) NO está en el kernel.

## Índice
1. Arquitectura y dónde vive cada cosa
2. Tabla de mapeo característica → capa
3. Capa Camera2 (validación rápida)
4. Capa sensor / kernel
5. Capa ISP CamX / Chromatix
6. Consistencia entre las tres cámaras
7. Orden de trabajo recomendado

---

## 1. Arquitectura y dónde vive cada cosa

```
Sensor (IMX766 / IMX363 / IMX663) --MIPI CSI--> IFE (front-end + estadísticas 3A)
        ^  I2C/CCI                                   |
        |                                            v
  kernel: camera-kernel (cam_sensor, cam_eeprom,   BPS / IPE (ruido, color, curvas, nitidez)
          cam_csiphy, cam_isp, cam_actuator, cam_ois) |
        ^  paquetes de comandos                       v
  userspace vendor: CamX/CHI + librería del sensor + tuning Chromatix (.bin)  -->  Camera2 / app
```

| Capa | Qué contiene | Dónde suele estar | Editable |
|---|---|---|---|
| Kernel (GPL, ASUS publica fuentes) | Secuencia de encendido, escrituras I2C/CCI que llegan en paquetes, lectura de EEPROM/OTP del módulo, programación del hardware ISP con buffers que genera userspace, DTS (reguladores, relojes, GPIO) | módulo `camera-kernel` (rutas típicas: `drivers/cam_sensor_module/cam_sensor/`, `.../cam_eeprom/`, `drivers/cam_isp/`); DTS del dispositivo | Sí, con bootloader desbloqueado |
| Librería del sensor (userspace) | Modos (resolución, `lineLengthPclk`, `frameLengthLines`, reloj), conversión exposición→líneas y ganancia→código de registro, límites | `/vendor/lib64/camera/com.qti.sensormodule.*.bin` generado desde XML | Solo con el proyecto fuente/XML |
| Tuning Chromatix | 3A (AEC, AWB, AF) y módulos IQ: BLS, LSC, WB, demosaico, CCM, gamma, GTM, LTM, CV/saturación, 2D/3D LUT, ANR/TF, ASF… | `/vendor/lib64/camera/com.qti.tuned.*.bin` | Con la herramienta Chromatix (licencia Qualcomm) |
| Camera2 | Control por petición: AE/AWB/AF, exposición manual, `colorCorrection`, `tonemap`, modos de NR/nitidez | API pública + vendor tags | Sí, desde una app propia |

Los nombres y versiones exactos de los módulos Chromatix (p. ej. `CC13`, `GTM10`, `LTM14`, `ASF30`, `TDL10`)
cambian con la versión de CamX; trata los nombres de este documento como funcionales y confírmalos en tu
proyecto.

**Consecuencia práctica:** desde el kernel puedes cambiar *qué* exposición/ganancia recibe el sensor y
*qué* datos de calibración (OTP) lee la cadena, pero no la matriz de color, la curva ni la nitidez. Para eso
hace falta Chromatix, o emularlo en Camera2 / postproceso.

## 2. Tabla de mapeo característica → capa

| Característica (métrica) | Camera2 | ISP CamX / Chromatix | Sensor / kernel |
|---|---|---|---|
| Brillo global (`L_p50`, `key_stops`, `exposure_delta_stops`) | `CONTROL_AE_EXPOSURE_COMPENSATION`; manual `SENSOR_EXPOSURE_TIME` + `SENSOR_SENSITIVITY` | AEC: luma target, pesos de medición | Integración (`0x0202-3`) y ganancia (`0x0204-5`) solo para pruebas con exposición fija |
| Recorte de altas luces (`highlight_clip_pct`) | compensación AE negativa; hombro de `TONEMAP_CURVE` | AEC: protección de zonas brillantes; GTM; HDR multiframe | modos HDR del sensor si el driver los expone |
| Nivel de sombras (`L_p1`, `shadow_crush_pct`) | pie de `TONEMAP_CURVE` | gamma (pie), LTM (realce de sombras); BLS solo para calibrar negro | pedestal/negro del sensor: no tocar salvo calibración |
| Contraste global (`contrast_p95_p5`, curva `T`) | `TONEMAP_MODE_CONTRAST_CURVE` | gamma, GTM | — |
| Contraste local (`local_contrast_ratio`) | — | LTM (fuerza, curvas por zona) | — |
| Balance de render (neutros a*/b*, `neutral_gains_w`) | AWB OFF + `COLOR_CORRECTION_GAINS` / `TRANSFORM` | AWB: preferencia de CCT/calidez y tinte, puntos de referencia | datos AWB del OTP (ratios R/G, B/G "golden") leídos por `cam_eeprom`: sesgo global de la AWB |
| Matiz y saturación global (`matrix_rows_sum1`, `chroma_ratio`) | `COLOR_CORRECTION_TRANSFORM` | CCM por iluminante (CC), saturación/chroma enhancement (CV) | — |
| Color por tono: piel, cielo, vegetación (`per_hue_residual`) | — (postproceso en app con LUT 3D) | 2D LUT tono/saturación, 3D LUT (TDL), colores de memoria | — |
| Nitidez (`laplacian_ratio`, `hf_energy_ratio`) | `EDGE_MODE` | ASF (ganancias por nivel, umbrales, halos), upscaler | — |
| Ruido luma/croma (`noise_ratio`) | `NOISE_REDUCTION_MODE` | ANR, TF (temporal), HNR, MFNR | reparto ganancia analógica/digital (más analógica = menos ruido de cuantización) |
| Viñeteo (`vignette_delta_stops`) | `SHADING_MODE` | LSC (tablas por CCT) | LSC del OTP del módulo |
| Aberración cromática | `COLOR_CORRECTION_ABERRATION_MODE` | CAC | — |

## 3. Capa Camera2 (validación rápida, sin recompilar)

Úsala primero: valida dirección y magnitud de cada cambio en minutos.

- **Leer el estado actual:** `adb shell dumpsys media.camera` lista las `CameraCharacteristics` de cada id
  (lógico y físicos): `android.sensor.info.sensitivityRange`, `exposureTimeRange`,
  `android.control.aeCompensationStep`, `colorTransform1/2`, `forwardMatrix1/2`, modos disponibles y vendor
  tags. Rellena con eso `assets/zenfone9_profile.json` (copia propia, pasar con `--profile`).
- **Estrategia A (auto + compensaciones):** `CONTROL_MODE=AUTO`, solo `aeExposureCompensation` (EV / paso).
  Camera2 no expone un sesgo de AWB auto; si ASUS publica vendor tags de CamX (saturación, contraste…)
  aparecen en `dumpsys`.
- **Estrategia B (pipeline manual):** `CONTROL_MODE=OFF` (o AE/AWB OFF), exposición manual,
  `COLOR_CORRECTION_MODE=TRANSFORM_MATRIX`. Para el color:
  1. Captura un frame en auto y lee del `CaptureResult` `colorCorrection.gains` y `colorCorrection.transform`
     (`T_act`).
  2. Aplica `transform = M × T_act` con las mismas gains (`M` sale de `compare_photos.py --paired`; sin
     captura pareada usa `diag(render_bias_gains)` como aproximación). Pásalo con `--current-meta` para que
     `build_config.py` lo componga.
  3. `TONEMAP_MODE=CONTRAST_CURVE` con los puntos `(entrada lineal, salida)` de
     `camera2_tonemap_curve_33` (misma curva para R, G y B).
- Algunas implementaciones ignoran parte de los controles manuales o aplican procesado adicional (HDR, MFNR,
  LTM) en modo auto; compara siempre en el mismo modo.

## 4. Capa sensor / kernel

**Qué hace el kernel aquí.** En CamX, el AEC decide exposición y ganancia por frame; la librería del sensor
convierte esos valores a registros y envía paquetes I2C que `cam_sensor` ejecuta (p. ej. vía
`cam_sensor_apply_settings` / el parseo de paquetes en `cam_sensor_core.c`; confirma nombres en tu árbol).

**Palancas reales a nivel kernel:**
1. **Exposición/ganancia fija para experimentos**: interceptar o sustituir las escrituras de integración y
   ganancia en `cam_sensor`. Útil para medir el sensor sin AEC; rompe la AE, así que hazlo detrás de un
   parámetro de módulo o sysfs y nunca por defecto.
2. **Datos OTP/EEPROM** (`cam_eeprom`): ratios de calibración AWB y LSC del módulo. Alterarlos desplaza la
   AWB o el sombreado de forma global. Es calibración por unidad: guarda el original y documenta el cambio.
3. **Modos del sensor** (binning Quad Bayer 12.5 MP vs 50 MP, recorte 2x): cambian ruido, nitidez y rango
   dinámico. Los modos se definen en la librería del sensor; el kernel solo los aplica.
4. **Registro de depuración**: activa los logs de `cam_sensor` (máscara de depuración del módulo de cámara,
   p. ej. un parámetro tipo `debug_mdl`, según la versión) para ver qué registros escribe la AEC en cada
   frame; así obtienes `line_length_pck`, la fórmula de ganancia real y los rangos.

**Fórmulas** (verificar en hoja de datos/XML; `build_config.py` las marca como no verificadas):
- `line_time = line_length_pck / vt_pixel_clk`, `coarse_integration_lines = round(t / line_time)`.
- `frame_length_lines ≥ coarse_integration_lines + margen` (margen del sensor). Si no, el frame se alarga o
  la imagen se corrompe.
- Ganancia analógica Sony habitual: `code = 1024 − 1024/g` (sensores recientes) o `code = 512 − 512/g`
  (más antiguos). No asumas cuál usa cada sensor del Zenfone sin comprobarlo.
- Ganancia digital global: formato 8.8 (`code = g × 256`), aplicada solo por encima del máximo analógico.

**Registros MIPI CCS/SMIA estándar** (la mayoría de sensores Sony los respetan, pero verifica):
`0x0104` GROUPED_PARAMETER_HOLD, `0x0202-0x0203` COARSE_INTEGRATION_TIME, `0x0204-0x0205` ANA_GAIN_GLOBAL,
`0x020E-0x020F` DIG_GAIN (global/GR), `0x0340-0x0341` FRAME_LENGTH_LINES, `0x0342-0x0343` LINE_LENGTH_PCK,
`0x0600` TEST_PATTERN_MODE.

**Seguridad:** cambia una cosa cada vez, con *group hold*, respetando el margen de `frame_length` y la
ganancia máxima; prueba con el gimbal y la OIS en estado conocido; conserva un `boot.img` original para
volver atrás.

## 5. Capa ISP CamX / Chromatix

Requiere el proyecto Chromatix del sensor (licencia Qualcomm). Si no lo tienes, `build_config.py` sigue
dando *objetivos* medibles y puedes emular los cambios en Camera2 o con la LUT 3D `.cube` de
`compare_photos.py --cube` en la app.

| Módulo (nombre funcional) | Qué ajustar con la config |
|---|---|
| AEC | `aec.luma_target_scale` (multiplicador lineal ≈ 2^EV); protección de luces según `highlight_protection` |
| AWB | Mover el punto blanco objetivo según `render_bias_gains_RGB` / `relative_gains_from_pair`; los neutros deben acabar en los a*/b* objetivo. Comprueba en varias CCT |
| CC (CCM) | `CCM_nueva = M_norm × CCM_actual` en **cada** tabla de iluminante (A, TL84, D65…), filas de `M_norm` suman 1 |
| CV / saturación | `global_saturation_scale` si no usas la matriz completa; fórmula de matriz de saturación en la config |
| Gamma / GTM | `gamma_nueva(x) = T(gamma_actual(x))` con `tone_curve_T_encoded_33`; reajusta GTM después |
| LTM | Subir/bajar fuerza según `local_contrast_ratio` (objetivo ±10 %) |
| 2D LUT / 3D LUT (TDL) | Por sector de tono: escala de croma `chroma_ratio_ref_over_pred` y giro `hue_shift_needed_deg` |
| ASF | Ganancia/umbrales según `laplacian_ratio` (pasos de 10–20 %, vigila halos) |
| ANR / TF | Fuerza según `noise_ratio` (ratio < 1: la referencia está más limpia) |
| LSC | Solo con escenas uniformes: `vignette_delta_stops` |

Los ajustes dependen del caso de uso (preview, vídeo, foto, nocturno, HDR) y del nivel de ganancia (los
módulos IQ suelen interpolar por ganancia/CCT). Indica siempre para qué región de ganancia/CCT es cada
cambio: la referencia tiene un EV100 y una CCT concretos (ver análisis).

## 6. Consistencia entre las tres cámaras

Cada sensor tiene su propio tuning. Para que el "look" se mantenga al cambiar de cámara:
1. Ajusta primero la principal (IMX766) contra la referencia.
2. Fotografía la misma escena con principal y ultra gran angular (o frontal) y ejecuta
   `compare_photos.py --ref principal.jpg --test ultrawide.jpg --paired`: el modelo M+T obtenido alinea la
   secundaria con la principal ya ajustada.
3. La ultra gran angular aplica corrección de distorsión en tiempo real: la alineación ORB lo tolera, pero
   el viñeteo y la nitidez en esquinas no son comparables con la principal.

## 7. Orden de trabajo recomendado

1. Exposición (Camera2 manual) hasta |ΔEV| ≤ 0.2.
2. Balance de neutros (gains/transform) hasta |Δa*|, |Δb*| ≤ 1.5.
3. Curva tonal (tonemap) y después contraste local.
4. CCM / saturación global, luego correcciones por tono.
5. Nitidez y ruido (al final, porque dependen de la ganancia y de la curva).
6. Trasladar a Chromatix / kernel y repetir la medición en las mismas condiciones.
