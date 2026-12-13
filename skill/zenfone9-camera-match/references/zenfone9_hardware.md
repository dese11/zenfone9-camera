# Zenfone 9: hardware de cámara

Datos de la ficha técnica de ASUS y de reseñas. Lo marcado "verificar" depende del firmware y conviene
leerlo del propio dispositivo (`adb shell dumpsys media.camera`) o del driver.

| | Principal | Ultra gran angular | Frontal |
|---|---|---|---|
| Sensor | Sony IMX766, 50 MP Quad Bayer (salida 12.5 MP por binning) | Sony IMX363, 12 MP | Sony IMX663, 12 MP |
| Formato / píxel | 1/1.56", 1.0 µm (2.0 µm efectivo en binning) | 1/2.55", 1.4 µm | 1/2.93", ≈1.22 µm |
| Apertura | f/1.9 | f/2.2 | f/2.45 |
| Focal equivalente 35 mm | 23.8 mm (2x sin pérdida por recorte ≈ 47.6 mm) | 14.4 mm, 113° | 27.5 mm |
| Enfoque | PDAF 2x2 OCL | Dual PDAF, macro a 4 cm | Dual PDAF |
| Estabilización | Gimbal híbrido de 6 ejes + EIS | EIS | EIS |
| Particularidades | Modo Pro con RAW y exposiciones de hasta 32 s | Corrección de distorsión en tiempo real | Vídeo 4K30 |

- **SoC:** Snapdragon 8+ Gen 1 (SM8475), ISP Qualcomm Spectra triple de 18 bits (tres cámaras a la vez).
- **Modelo / nombre interno:** AI2202, "DaVinci".
- **Software:** ASUS liberó la herramienta de desbloqueo del bootloader y las fuentes del kernel; existen
  kernels personalizados (p. ej. Kirisakura, CleanSlate) que sirven de referencia para compilar módulos
  GKI/QGKI.
- **IDs de cámara:** el id lógico trasero agrupa principal y ultra gran angular; los ids físicos aparecen en
  `dumpsys media.camera`. Anótalos en `camera_id` del perfil.

## Qué rellenar en tu perfil (por cámara)

| Campo | De dónde sacarlo |
|---|---|
| `iso_range`, `exposure_time_range_s`, `ae_compensation_step_ev` | `dumpsys media.camera` (`android.sensor.info.*`, `android.control.aeCompensationStep`) |
| `timing.line_length_pck`, `vt_pixel_clk_hz` | XML/librería del sensor del modo en uso, o logs de `cam_sensor` |
| `timing.frame_length_margin_lines` | hoja de datos o XML del sensor |
| `gain.base_iso`, `max_analog_gain`, fórmula | XML del sensor (conversión de ganancia) o hoja de datos; después pon `formula_verified: true` |

## Implicaciones para replicar fotos

- La principal en modo binning (12.5 MP) tiene mejor ruido y rango dinámico que en 50 MP; la referencia
  debe compararse con el modo que vayas a usar.
- La diferencia de apertura con la cámara de referencia se compensa con exposición (`build_config.py` la
  calcula), pero la **profundidad de campo** no: un sensor 1/1.56" a f/1.9 desenfoca mucho menos que una
  cámara grande a f/2.8. No es un parámetro de tuning.
- Con distinta focal equivalente cambian perspectiva y encuadre; elige la cámara con la focal más cercana.
