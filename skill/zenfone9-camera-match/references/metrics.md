# Métricas: qué mide cada una, cómo leerla y sus límites

Todas se calculan en CIELAB (D65) tras linealizar según el espacio de color del JPEG (sRGB, Display P3 o
Adobe RGB, detectado por ICC/EXIF). Las estadísticas globales usan la imagen reducida a 1024 px; nitidez y
ruido usan una versión normalizada a 2048 px de lado largo para que cámaras de distinta resolución sean
comparables.

## Límite fundamental

Un JPEG ya está procesado (AWB, CCM, curva, LTM, NR, nitidez). Lo que se mide es la **suma de escena +
procesado**. Con una sola foto no se puede separar del todo qué parte es la cámara:
- La dominante en neutros indica el **sesgo de render** (calidez/tinte intencional), no el iluminante real.
- Contraste, saturación y nitidez dependen del contenido.
- Por eso la confianza alta solo llega con una **captura pareada** (misma escena con el Zenfone) o con una
  carta de color/gris en la escena.

## Exposición

| Métrica | Definición | Lectura |
|---|---|---|
| `ev100` | log2(N²/t) − log2(ISO/100) del EXIF | <3 noche, 3–7 poca luz, 7–11 interior/sombra, 11–14 nublado, >14 sol |
| `scene_luminance_cd_m2_approx` | 12.5·2^EV100/100 (fotómetro de luz reflejada) | luminancia media aproximada de la escena |
| `L_percentiles` | percentiles de L* | p50 es el tono medio de la imagen |
| `key_stops_vs_18pct` | log2(media logarítmica de Y / 0.18) | >0 imagen "alta", <0 "baja" |
| `highlight_clip_any_channel_pct` | % píxeles con algún canal ≥250 | >1 % = luces recortadas |
| `shadow_crush_pct` | % píxeles con todos los canales ≤5 | >2 % = sombras empastadas |
| `output_dynamic_range_stops` | log2(Y p99.5 / Y p0.5) | rango usado en la salida, no el del sensor |

## Curva tonal y contraste

| Métrica | Definición | Lectura |
|---|---|---|
| `contrast_p95_p5` | L* p95 − p5 | <55 bajo, 55–75 medio, >75 alto |
| `local_to_global_contrast_ratio` | std(L − desenfoque σ=2 % del ancho) / std(L) | >0.55 aspecto HDR/LTM fuerte, <0.38 suave |
| `shadow_level_L_p1`, `highlight_level_L_p99` | extremos | negro levantado si p1 alto en escena con negros |
| `highlight_rolloff_ratio` | píxeles 90<L*≤99 frente a L*>99 | alto = hombro suave (luces comprimidas) |

## Balance de blancos de render

- **Neutros**: píxeles con C*<8, 20<L*<95 y sin recorte. Se reporta a*, b* medios, R/G y B/G lineales y CCT
  (McCamy). Fiabilidad "media" si >2 % de la imagen son neutros.
- **Gray-world**: media de toda la imagen (solo si no hay neutros; muy dependiente de la escena).
- **Por zona** (sombras/medios/luces): detecta virado partido (p. ej. sombras frías y luces cálidas).
- Etiqueta: b*>+2.5 cálida, <−2.5 fría; a*>+2 magenta, <−2 verde.
- `render_bias_gains_RGB` = (R/G, 1, B/G) de los neutros: multiplicador que, aplicado sobre un render
  neutro, reproduce el sesgo.

## Color

| Métrica | Definición | Lectura |
|---|---|---|
| `chroma_mean` / `p90` | C* de píxeles con 10<L*<97 | <12 apagada, 12–20 natural, 20–30 viva, >30 muy saturada (depende de la escena) |
| `colorfulness_hasler` | Hasler & Süsstrunk (2003) | <15 sin color, 15–33 poco, 33–45 moderado, 45–59 medio-alto, 59–82 muy, >82 extremo |
| `hue_sectors` | C*, h y L* medios por sector (rojo, naranja/piel, amarillo, verde, cian, azul, magenta) | comparar sector a sector con el Zenfone |
| `skin_candidate` | h 35–70°, 12<C*<40, 35<L*<85 | posible piel; confirmar mirando la imagen |
| `saturation_clip_pct` | máx≥250 y mín≤5 | colores saturados al límite del gamut |

## Detalle y ruido (índices relativos)

- `laplacian_var`, `gradient_p90/p99`, `hf_energy_ratio` (energía espectral >0.25 ciclos/px sobre el
  total): suben con nitidez/realce **y** con ruido y textura de la escena. Solo son comparables entre
  imágenes de la misma escena y escala → usa `detail_pair` de `compare_photos.py`.
- Ruido: desviación del residuo de paso alto (σ=1) en el 15 % de bloques 16×16 más planos con brillo medio.
  No es σ absoluto; sirve para comparar. Se separa luma/croma y por nivel de brillo (una NR que actúa más
  en sombras se ve aquí).

## Viñeteo

`corner_vs_center_stops`: log2(Y esquinas / Y centro). Fiable solo con escenas uniformes (pared, cielo) o
en pares.

## Modelo pareado (compare_photos.py --paired)

`salida ≈ T(encode(M · decode(zenfone)))`:
- `M` 3×3 en RGB lineal (sRGB) ajustada por mínimos cuadrados robustos; normalizada para que el verde de un
  neutro quede en 1. `neutral_gains_w = M·[1,1,1]` es el cambio de blanco; `matrix_rows_sum1` es la parte de
  mezcla de color (saturación/matiz) que no mueve el blanco.
- `T` curva 1D monótona (48 tramos, extremos anclados 0→0 y 1→1) en valores codificados.
- `deltaE2000`: antes, solo con curva y con el modelo completo. Si el modelo deja ΔE medio >3, el resto
  necesita correcciones por tono (LUT) o la escena no está bien emparejada (luz cambiada, movimiento).
- `per_hue_residual_after_model`: lo que falta por sector de tono.
- `exposure_delta_stops`: log2(mediana Y ref / mediana Y Zenfone).
