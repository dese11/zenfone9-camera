#!/bin/sh
# Runs inside alpine:edge arm64. /src = libcamera tree, /out = build output.
set -ex
apk add --no-cache build-base meson coreutils eudev-dev gnutls-dev libevent-dev libpisp-dev \
	libunwind-dev libyuv-dev linux-headers py3-jinja2 py3-ply py3-yaml yaml-dev openssl \
	mesa-dev libdrm-dev git libjpeg-turbo-dev libyuv
cd /src
[ -d /out/build/meson-private ] || meson setup /out/build --prefix=/usr --libdir=lib --buildtype=plain \
	-Db_lto=false -Dv4l2=enabled -Dwerror=false -Ddocumentation=disabled \
	-Dqcam=disabled -Dgstreamer=disabled -Dpycamera=disabled -Dlc-compliance=disabled \
	-Dcam=enabled -Dtest=false
meson compile -C /out/build -j 16
rm -rf /out/root
DESTDIR=/out/root meson install --no-rebuild -C /out/build
