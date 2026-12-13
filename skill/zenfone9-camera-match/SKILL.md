---
name: zenfone9-camera-match
description: Analiza una foto de referencia (JPEG con EXIF) para medir y describir su color, brillo, curva tonal, contraste, balance de blancos, saturación, nitidez y ruido, y genera un informe más una configuración JSON por capas (Camera2, registros del sensor / kernel cam_sensor, tuning ISP CamX/Chromatix) para replicar ese look con las cámaras del ASUS Zenfone 9 (IMX766 principal, IMX363 ultra gran angular, IMX663 frontal). Úsala siempre que el usuario quiera igualar, clonar o imitar los colores o el estilo de una foto o de otra cámara en el Zenfone 9, ajustar el tuning o el driver de su cámara, comparar una captura del Zenfone con una referencia, calcular exposición, ganancia, CCM o curva tonal a partir de una foto, o mencione camera tuning, color matching, Chromatix, CamX o cam_sensor en un Snapdragon, aunque no nombre esta skill.
---

# Replicar una foto de referencia en el Zenfone 9

El usuario desarrolla la cámara del Zenfone 9 a bajo nivel (kernel, driver del sensor, tuning del ISP) y
quiere que sus fotos se parezcan a una referencia. Tu trabajo es convertir "esta foto se ve así" en
**números medibles** y luego en **ajustes concretos por capa**, con su nivel de confianza, y cerrar el
ciclo midiendo de nuevo.

Dos ideas guían todo:
1. **Medir antes de opinar.** Cada adjetivo de la descripción ("cálida", "contraste suave") debe apoyarse
   en una métrica del análisis. Mira la imagen, pero no adivines valores.
2. **Cada perilla en su capa.** En CamX el kernel solo ejecuta escrituras I2C y lee la calibración OTP;
   color, curva y nitidez viven en Chromatix. Si recomiendas tocar el kernel para cambiar el color, el
   usuario perderá días. Lee `references/layer_mapping.md` antes de proponer cambios de kernel o ISP.

## Archivos de la skill

| Archivo | Para qué |
|---|---|
| `scripts/analyze_photo.py` | Mide una foto → `analisis.json` (+ `--md` tabla de medidas) |
| `scripts/compare_photos.py` | Referencia vs captura del Zenfone; con `--paired` ajusta el modelo M+T, preview y LUT `.cube` |
| `scripts/build_config.py` | Análisis (+ comparación) → `config.json` por capas (+ `--md` borrador de informe) |
| `assets/zenfone9_profile.json` | Datos de las tres cámaras; los `null` se rellenan desde el dispositivo |
| `references/layer_mapping.md` | Dónde vive cada ajuste (Camera2 / kernel / Chromatix) y cómo aplicarlo |
| `references/metrics.md` | Definición, umbrales y límites de cada métrica |
| `references/zenfone9_hardware.md` | Sensores, aperturas, focales, qué rellenar en el perfil |
| `references/config_schema.md` | Estructura del JSON de salida y tolerancias |

Dependencias: Python 3 con `numpy`, `Pillow` y `opencv-python` (instala con pip si faltan). HEIC no se lee
directamente: conviértelo antes a JPEG conservando el EXIF.

## Antes de empezar

Averigua (de la conversación o preguntando una sola vez lo que falte):
- **La foto de referencia** (JPEG con EXIF idealmente). Trabaja sobre una copia; no modifiques el original.
- **Qué cámara del Zenfone** quiere igualar. Si no lo dice, `build_config.py` elige por focal equivalente.
- **Si tiene una captura del Zenfone de la misma escena.** Es lo que más sube la confianza; si no la tiene,
  haz el análisis igualmente y explícale cómo hacerla (trípode, misma luz, misma hora, mismo encuadre).
- **Su perfil del dispositivo** (rangos ISO/exposición, timing del sensor, fórmula de ganancia). Si no lo
  tiene, usa el perfil incluido y deja claro qué valores están sin verificar.

## Flujo

### 1. Mira la foto

Abre la imagen con Read. Anota lo que una medida no da: tipo de escena, fuente de luz probable (sol, sombra,
tungsteno, LED, mixta), hora, sujetos (piel, cielo, vegetación), estilo de procesado (HDR marcado, aspecto
película, look "natural" de móvil, retoque), defectos visibles (halos, ruido de color, aberraciones).

### 2. Mide

```bash
python <skill>/scripts/analyze_photo.py referencia.jpg --out ref_analisis.json --md ref_medidas.md
```

Revisa `descriptors`, `white_balance.reliability` y los avisos. Si la escena casi no tiene neutros, la
dominante es poco fiable: dilo.

### 3. Compara con el Zenfone (si hay captura)

```bash
python <skill>/scripts/compare_photos.py --ref referencia.jpg --test zenfone.jpg --paired \
  --out comparacion.json --md comparacion.md --preview preview.jpg --cube modelo.cube
```

- Sin `--paired` (escenas distintas) solo hay diferencias estadísticas orientativas.
- Mira `alignment` (inliers) y `deltaE2000`: si el modelo M+T no baja el ΔE medio de ~3, revisa si la luz
  cambió o la alineación falló antes de culpar al tuning.
- Enseña `preview.jpg` (referencia | Zenfone | Zenfone+modelo): es la forma más rápida de que el usuario
  vea si el modelo va en la dirección correcta.

### 4. Genera la configuración

```bash
python <skill>/scripts/build_config.py --analysis ref_analisis.json [--comparison comparacion.json] \
  [--camera main|main_2x|ultrawide|front] [--profile mi_perfil.json] [--current-meta meta.json] \
  --out config.json --md informe.md --analysis-md ref_medidas.md
```

El borrador `informe.md` deja la sección 1 con un marcador: sustitúyelo por tu descripción (paso 5) y
revisa el resto para que se lea bien, en lugar de entregar el borrador tal cual.

### 5. Redacta el informe

Usa esta estructura (es la del borrador):

```
# Informe: replicar <foto> con el Zenfone 9
## 1. Descripción de la foto
## 2. Medidas
## 3. Cámara recomendada
## 4. Exposición
## 5. Configuración por capa (Camera2 / sensor-kernel / ISP CamX-Chromatix)
## 6. Plan de validación
## 7. Confianza y advertencias
```

Para la **descripción** (sección 1), en 1–3 párrafos:
- Qué es la escena y con qué luz, según lo que viste.
- Cómo está "revelada": brillo y clave, contraste global y local, cómo trata luces y sombras, temperatura y
  tinte del render, saturación global y por tono (piel, cielo, verdes), nitidez y ruido.
- Cada rasgo con su número entre paréntesis, p. ej. "render cálido (neutros b* = +5.1, ≈5800 K)".
- Qué rasgos son del procesado (reproducibles con tuning) y cuáles de la óptica o la escena (profundidad de
  campo, perspectiva, flash, luz que ya no está): eso evita prometer lo imposible.

Para la **configuración** (sección 5), resume en lenguaje claro lo importante de cada capa y remite a
`config.json` para el detalle. Conserva los nombres de claves Camera2, registros y módulos tal cual (en
inglés). Ordena los pasos como en `references/layer_mapping.md` §7: exposición → neutros → curva → color
→ nitidez/ruido.

### 6. Entrega

Entrega `informe.md` y `config.json` (y `preview.jpg` / `modelo.cube` si los hay). En el mensaje: la
conclusión principal (qué define el look y qué capa lo controla), el nivel de confianza y el siguiente
paso concreto (normalmente: hacer la captura pareada o rellenar el perfil).

### 7. Itera

Cuando el usuario traiga una nueva captura tras aplicar cambios: compara de nuevo, regenera la config con
`--comparison` y reporta cómo evolucionaron ΔE, exposición, neutros, croma y ratios frente a las
tolerancias de `references/config_schema.md`. Para las tres cámaras, sigue
`references/layer_mapping.md` §6 (primero la principal, luego alinear las demás con ella).

## Criterio

- **Confianza honesta.** Sin captura pareada, las recomendaciones de ISP son objetivos, no deltas. Sin
  perfil verificado, los códigos de registro son plantillas. Dilo en el informe, no en letra pequeña.
- **Nunca inventes registros ni fórmulas.** Las direcciones CCS y las fórmulas de ganancia de la config son
  estándar/típicas y vienen marcadas como no verificadas; pide que se confirmen en la hoja de datos, el XML
  del sensor o los logs de `cam_sensor` antes de escribir en el hardware.
- **Seguridad del hardware.** Al proponer cambios en el sensor: group hold, `frame_length ≥ integración +
  margen`, no superar la ganancia analógica máxima, un cambio cada vez y un `boot.img` original a mano.
- **Separa la referencia de la escena.** Un JPEG mezcla escena y procesado; dos fotos de escenas distintas
  no dicen cuánto difieren las cámaras. Si el usuario quiere precisión, la carta de color o la escena
  pareada son el camino.
- **El modelo pareado tiene un orden.** `M` (lineal, ≙ ganancias + CCM) va antes que `T` (curva). Si se
  aplica `T`, no se suma además la compensación de exposición medida: ya está dentro de `T`.
- **Idioma.** Responde e informa en el idioma del usuario (por defecto español); claves, registros, menús
  y nombres de API en inglés tal como aparecen.

## Problemas frecuentes

| Síntoma | Qué hacer |
|---|---|
| `alignment.method` = redimensionado directo, aviso de aspecto | Encuadres demasiado distintos: pide otra captura o recorta ambas al mismo encuadre |
| ΔE con modelo > 3 | Revisa `per_hue_residual_after_model`; si un sector domina, es trabajo de LUT por tono; si todo está alto, la luz cambió |
| `neutral` = null | No hay grises en la escena: usa gray-world con cautela o pide una foto con carta gris |
| Exposición "no alcanzable" | El sensor no llega a esa combinación (ISO mínimo, tiempo máximo): compénsalo en la curva o acepta la diferencia |
| JPEG en Display P3 | Se detecta por el perfil ICC y se convierte; menciónalo en el informe |
| Foto con flash | La exposición del EXIF no se puede reproducir con luz ambiente; trabaja solo color y curva |
