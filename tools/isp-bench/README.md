# zf9-isp-bench: offline softISP replay

Replays RAW frames captured on the phone through the libcamera Software ISP
GPU debayer (`bayer_1x_packed.frag` + `identity.vert`) on the host, with the
parameters the IPA used for that frame. You can then change the shader or
the tuning and see the result in a couple of seconds, without a libcamera
build, a phone install, or waiting for the same daylight.

The shaders and the tuning yaml are read from a libcamera tree at run
time, unmodified, so an edit in any libcamera worktree is picked up on the
next run.

## Setup

```sh
tools/isp-bench/setup-venv.sh      # creates .local/venv-isp-bench (numpy, opencv, PyOpenGL, ...)
```

The host needs Mesa's `libEGL.so.1` and `libGLESv2.so.2` and a render node.
No GL headers or build are needed. The tool opens a surfaceless EGL
display (`EGL_PLATFORM=surfaceless`) with a GLES 2 context, as
`egl.cpp` does on the phone. (Tested with radeonsi on an AMD Renoir iGPU.)

Defaults, which environment variables override:

| variable | default |
| --- | --- |
| `ZF9_LIBCAMERA` | `<project>/.local/src/libcamera` |
| `ZF9_ISP_BENCH` | `<project>/.local/isp-bench` (datasets in `data/`, validate output in `validate/`) |
| `ZF9_CAMERA_SKILL` | `<project>/.local/runs/T22/skill/zenfone9-camera-match/scripts` |
| `ZF9_ROOT` | the main checkout (found through `git --git-common-dir`, also from a worktree) |

## Datasets

Set `ZF9_PHONE` to the phone's address on your network or to an SSH host alias:

```sh
ZF9_PHONE=192.0.2.10 tools/isp-bench/capture-dataset.sh camera-test
```

Replace `192.0.2.10` with your device's address and `camera-test` with a session name. The example address is reserved for documentation. The capture
script connects as `root` using your SSH configuration. Set `ZF9_SSH_KEY`
to a local identity file if you need to select one explicitly. If your phone
allows password authentication, SSH prompts for the password.

The script writes `.local/isp-bench/data/<session>/<cam>/<cfg>/`. `cam` is one of main,
uw, front and `cfg` one of auto, e4g1, e10g1, e20g1, e40g1, e5g8 (fixed
exposure in ms and analogue gain). Each directory holds `cam.log`
(`cam --metadata` output) and the last two request pairs:
`f-cam0-stream0-NNNNNN.bin` (the phone's 1024x768 XRGB8888 output) and
`f-cam0-stream1-NNNNNN.bin` (the RAW SRGGB10_CSI2P; the stride comes from
the file size). To add a session, run the capture script with a new
name (`STATS_WINDOW=output` for a libcamera build older than a047afcf; the
script writes it to the session's `stats-window` note, see "AWB gains"
below). Every tool finds the sensor (and so the tuning file) from the
`Using tuning file` / `Adding camera` / `Using camera` lines of cam.log.

The scenes contain personal documents: keep images under `.local/` and out of git.

## replay

```sh
tools/isp-bench/replay .local/isp-bench/data/<session>/main/auto -o /tmp/x.png [--seq 38] \
    [--full /tmp/x-full.png] [--compare] [--params-json p.json] \
    [--libcamera <tree>] [--tuning my.yaml] [--frag my.frag] \
    [--gamma 2.4] [--contrast 1.2] [--saturation 1.0] [--ccm 9 values] [--combined 9 values] \
    [--ct 5000] [--gains R,B] [--gains-mode auto|model|extrap|hold|fit] [--lsc auto|on|off|nodefine] \
    [--black-truncation auto|on|off] [--digital-gain 3] [--sharpness 1.5] [--sharpness-threshold 0.02] [--denoise 0.8] [--denoise-threshold 0.04] \
    [--define NAME[=VAL]] [--uniform name=v[,v..]] [--texture name=file.npy[:linear]]
```

- By default it uses the last pair in the directory. You can also pass
  `--raw`/`--log` for a RAW outside the dataset layout.
- `--full` also renders the native size (for example 4088x3072 on main):
  the same shader with scale 1.0.
- `--compare` prints ΔE2000 against the phone's processed frame.
- Shader experiments: `--define FOO` adds `#define FOO` to both shaders,
  after the libcamera environment lines (`#version 100`,
  `#extension GL_OES_EGL_image_external`, `APPLY_LSC`, `RAW10P`).
  `--uniform` sets any float, vec2-4, mat3 (9 values, row-major, same
  convention as `ccm`) or mat4 uniform. `--texture` binds an extra
  sampler2D (texture units 3 and up).
  A new uniform the shader does not use is reported as a warning: the GLSL
  compiler drops unused uniforms.
- The output geometry is the phone's. Output pixel (i, j) samples RAW
  pixel `floor((i + 0.5) / scale)`, where `scale = max(out/native)`
  and native is 4088x3072 on main and 4024x3024 on uw/front. This is
  nearest decimation anchored at the top-left of the sensor, with no
  filtering. The right and bottom edges of the sensor are cropped: about
  8 columns and 6 rows on main.

## validate

```sh
tools/isp-bench/validate <session> [--only main/auto] [--also-fit] [--save-images] [any replay override]
```

This replays every pair with the logged parameters and compares the
result with the phone frame. It reports ΔE2000 mean, p95 and max, max
abs diff and the fraction of exact pixels, and writes ΔE heatmaps
(0..5 inferno) and `validate.json` to `.local/isp-bench/validate/<session>/`.
`--also-fit` also fits the AWB gains to the phone frame, which shows how
well the gain model works. With overrides, validate becomes a regression
check: how far does a change move every frame?

## metrics

```sh
tools/isp-bench/metrics --a a.png [--b b.png] [--ref ref2.jpg] [--flat-roi x,y,w,h] [--json m.json]
```

This prints a table and, with `--json`, writes JSON. It covers:

- Laplacian variance and MTF50 (cycles/pixel, median over up to 40 straight
  high-contrast edges; ESF binned at 1/4 px along the edge normal).
- Noise: the std of the high-pass residual (8-bit units, R/G/B/Y/Cr/Cb)
  on the flattest 10 % of mid-grey 16x16 blocks, or on `--flat-roi`. The
  terrazzo floor of the 2026-12-11 scene has texture, so this is "noise +
  fine texture". Compare variants, not absolute values.
- A vs B: ΔE2000 between the variants. Edge patches and flat blocks are
  picked on A and reused for B.
- vs `--ref`: the zenfone9-camera-match skill's `compare_photos.compare(...,
  paired=True)` (alignment, ΔE before the model fit, EV and chroma ratio,
  detail ratios) for A and for B. The ref's own MTF and noise are in its
  own pixel scale and are not comparable with A and B in absolute terms.

## How the parameters are rebuilt

See `zf9isp/params.py`. Per frame N:

- **Black level**: tuning `blackLevel >> 8` (= 16), divided by 255.
  libcamera with "blc: Compensate the truncation of the pixel LSBs"
  subtracts 0.375 more (15.625): the shader and the statistics only see
  the 8 MSBs of each RAW10 pixel, which lowers the mean by 0.375 of an
  8-bit step. `--black-truncation auto` (the default) does the same when
  the libcamera tree has that change (`effectiveLevel` in blc.cpp), for
  the black level uniform and for the emulated AWB statistics; `off`
  replays builds without it.
- **CCM**: the `ColourCorrectionMatrix` metadata of frame N. This is
  `frameContext.ccm`, the matrix used for N, before saturation. ct is
  recovered by inverting the CCM interpolation of the tuning file (max
  error ~5e-7). It is only needed for multi-set LSC tables.
- **Saturation, gamma, contrast**: the metadata of N. The combined matrix
  is built in tuning-file algorithm order (`Ccm` then `Adjust`):
  `YCbCr⁻¹·diag(1,s,s)·YCbCr·CCM`, in float32. The uniforms are
  `gamma = 1/Gamma` and `contrastExp = tan(clamp(contrast·π/4))`.
- **LSC**: the tuning table at ct, 17x17 RGBA texture, GL_LINEAR. As on
  the phone, the grid nodes sit at texel centres `(k+0.5)/17` and not at
  `k/16`. The identity LUT is used if `LensShadingCorrectionEnable` is
  false.
- **AWB gains**: these are a separate `awb` uniform and are NOT folded
  into the CCM. `ColourGains` is only reported on statistics frames
  (every 4th), and its value is the gain used for that frame. After
  `process(k)` the gains become `0.8·g_k + 0.2·greyworld_k`. For a
  frame N between stats frames, `--gains-mode model` takes `g_k` from
  the last report and computes `greyworld_k` from an emulation of
  `SwStatsCpu` on the RAW of frame N (the scene is static). `extrap`
  assumes `greyworld_k = greyworld_{k-4}`, and `hold` keeps `g_k`. `fit`
  fits R and B to the phone frame with Nelder-Mead (~60 renders, ~3 s).
  On the 2026-12-11 session, model and fit agree within ~1e-3. `auto`
  (the default) holds `g_k` when the last two reports agree within 2e-3
  (the AWB has converged, hold is exact), and otherwise fits the gains to
  the phone frame, or uses `model` when there is no phone frame. validate
  also fits when the last report is more than 8 frames old.
- **Digital gain** (libcamera with "agc: Apply digital gain beyond the
  sensor limits"): Agc::prepare() multiplies the `awb` uniform, all three
  channels, by the `DigitalGain` metadata of the frame (3.0 on the
  ultrawide indoors). `--digital-gain` overrides it. A `--gains` override
  is the final uniform and is not multiplied. A fit only moves R and B.
- **Statistics window**: the emulation must use the window of the
  libcamera build that recorded the session. Builds before a047afcf
  ("Gather statistics over the whole input") use the output size at
  (0, 0) (`output`); later builds use the whole native output area
  (`native`). Each session records it in a one-word note file
  `stats-window` (`native` or `output`) in its directory (a camera or
  config directory may override it). Without a note, `native` is
  assumed. `--stats-window` overrides it. The 2026-12-11-1645-day session
  was recorded before the fix and has `output`.
- **Sharpening** (libcamera with "debayer_egl: Add sharpening"): the
  `sharpness` uniform is the `Sharpness` metadata or the tuning
  `Adjust.sharpness`, `sharpness_threshold` is the tuning
  `Adjust.sharpnessThreshold` × √(AnalogueGain × DigitalGain), and
  `sharpness_step` is 1/scale (RAW pixels per output pixel).
  `--sharpness` and `--sharpness-threshold` (the threshold at gain 1)
  override them. Shaders without these uniforms ignore them.
  The IPA takes the gain from the sensor controls that the pipeline
  reports for the last processed frame, and not from the AnalogueGain
  metadata (the AGC's request). They only differ while the AGC moves: in
  dual-stream sessions recorded before "pipeline: simple: Drive delayed
  controls from frame completion", main/auto frames replay exactly only
  with another gain (2026-12-12-r4-led main/auto seq 38: 16.06, metadata
  5.41).
- **Denoise** (libcamera with "debayer_egl: Add denoising"): the `denoise`
  uniform is the tuning `Adjust.denoise` curve (a number, or a flat list
  of gain, strength pairs, clamped to its ends) at AnalogueGain ×
  DigitalGain, clamped to 0..1, and `denoise_threshold` is the tuning
  `Adjust.denoiseThreshold` × √(AnalogueGain × DigitalGain).
  `--denoise` and `--denoise-threshold` (at gain 1) override them.

## Known differences from the phone

- About 85-95 % of pixels are bit-exact. The rest differ by 1 LSB
  (rounding in pow/exp2/log2 and the unorm conversion: radeonsi here,
  freedreno FD725 on the phone).
- In a few frames, short runs of 12-16 output pixels in one row differ by
  up to 34 levels (main/e10g1 seq 38: 45 px; front/e20g1 seq 39: about
  200 px). They are aligned to 16 output pixels, and about 13 px matches
  one 64-byte cache line of RAW. So the RAW the GPU read and the RAW that
  `cam` wrote to disk differ in a few cache lines (a dmabuf
  coherency/timing effect on the phone). This is not a replay error.
- uw/e4g1: AWB never reports again after seq 0, because the AWB
  statistics are invalid. See below. validate therefore fits the gains
  for those frames.

## Observations about the softisp itself (from building this tool)

- **The statistics only covered the top-left corner** (fixed in a047afcf). `DebayerEGL::configure()`
  calls `stats_->setWindow(Rectangle(window_.size()))`, which is the
  output size at (0, 0). With a 1024x768 viewfinder, AWB, AGC (histogram)
  and AF only see RAW pixels (1..1020, 0..767), about 1/16 of the sensor
  in its top-left corner. The GPU output covers the whole frame, so the
  window should be the full input (or the region the output samples).
- When that corner is dark, AWB gives up. If no channel mean (8-bit MSBs
  minus black 16) exceeds 0.2, `SoftIspAwbStats::valid()` fails and the
  gains freeze. uw/e4g1 stayed at the gains of one early update
  (1.26/1.23 instead of ~2.3/2.0).
- The GPU debayer only uses the 8 MSBs of each RAW10 pixel. The LS byte
  is skipped.
