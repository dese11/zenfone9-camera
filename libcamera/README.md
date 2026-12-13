# libcamera

`patches/` is a series on libcamera v0.8.0 (`git am` on tag `v0.8.0`).

- Software ISP: contrast-detection autofocus with lens parking,
  statistics over the whole input, GPU sharpening and denoising,
  black-level truncation compensation, digital gain beyond the sensor
  limits.
- AGC: frame-length (VBLANK) control through an `exposureMargin`
  tuning key and a `defaultMaxFrameDuration` cap; the simple pipeline
  drives delayed controls from frame completion.
- Camera sensor helpers (gain models) for IMX363, IMX663 and IMX766 and
  tuning files for the three AI2202 cameras.

## Build

For postmarketOS/Alpine aarch64:

- `build.sh`: native build inside an arm64 `alpine:edge` container
  (`podman run --rm --arch arm64 -v <libcamera>:/src:Z -v <out>:/out:Z alpine:edge /out/build.sh`).
- `build-cross.sh`: cross build from x86_64 with clang against an
  aarch64 sysroot (instructions in the script).

Both install to `<out>/root`. Replace `libcamera.so.0.8.0`,
`libcamera-base.so.0.8.0`, the IPA modules and proxies, and the tuning
files from that tree; the IPA module signatures must match the library.

## PipeWire

Phosh's camera app (Snapshot) reaches libcamera through the camera portal
and PipeWire. `wireplumber/60-zf9-libcamera-only.conf` (into
`/etc/wireplumber/wireplumber.conf.d/`) disables the V4L2 monitor so that
apps see only the three libcamera cameras, not the raw CAMSS nodes.
