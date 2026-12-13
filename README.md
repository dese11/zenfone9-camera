# Zenfone 9 (AI2202) cameras on mainline Linux

Camera support for the ASUS Zenfone 9 (AI2202, Qualcomm SM8475) on a
mainline kernel (Linux 7.3) with libcamera's Software ISP, as used on
postmarketOS with Phosh.

| camera | sensor | link | status |
| --- | --- | --- | --- |
| rear main 50 MP | Sony IMX766 | C-PHY, 3 trios | streams, AE/AWB, AF (LC898262); no OIS yet |
| rear ultrawide 12 MP | Sony IMX363 | D-PHY, 4 lanes | streams, AE/AWB, AF (LC898249) |
| front 12 MP | Sony IMX663 | D-PHY, 4 lanes | streams, AE/AWB |

The device tree also enables the rear flash LED. Not done yet: the gimbal OIS
(Rohm BU63169), EEPROM calibration data, and the hardware ISP (all
processing runs in libcamera's GPU Software ISP).

## Layout

- `kernel/`: patch series for the kernel (CAMSS for SM8475, C-PHY,
  CCI, sensor and VCM drivers, bindings and the AI2202 device tree).
  See `kernel/README.md` for the base.
- `libcamera/`: patch series on libcamera v0.8.0 (Software ISP
  autofocus, sharpening, denoising, AGC frame-length control, sensor
  helpers and tuning files for the three cameras), plus build scripts
  and a WirePlumber snippet.
- `docs/camera-hardware.md`: sensors, CSIPHY/CCI/GPIO/regulator map.
- `tools/camx-sensormodule/`: scripts that decode a QTI camx
  `com.qti.sensormodule.*.bin` file (entry table and register blocks).
- `tools/isp-bench/`: offline replay of RAW frames through the Software
  ISP shaders, to tune without rebuilding or reinstalling libcamera.
- `skill/zenfone9-camera-match/`: an agent skill (in Spanish) that
  measures a reference photo and turns it into tuning targets.

## Provenance

The sensor register sequences, PLL settings, gain formulas and power
sequences were taken from the camera module configuration of the stock
ASUS firmware (camx sensor modules), decoded with
`tools/camx-sensormodule/`, and checked on hardware. No vendor binaries,
Chromatix tuning data or decoded vendor files are included in this
repository. The libcamera tuning files were measured on the phone
(flat-field lens shading, colour charts, grey-world AWB).

The SM8475 CAMSS and camcc work builds on the liuqin SM8475 port
(github.com/yzddmr6/linux-sm8450-liuqin, camera work by reisa).

Several patches were written with AI coding assistants; the
`Assisted-by:` and `Co-Authored-By:` trailers in each patch say which.

## License

The tools, scripts, documentation and skill in this repository are
licensed under the GNU General Public License v2.0 only (`LICENSE`).
The patches keep the licenses of the files they change, as given by
their SPDX headers (GPL-2.0 for the kernel; LGPL-2.1-or-later,
GPL-2.0-or-later or CC0-1.0 for libcamera files).
