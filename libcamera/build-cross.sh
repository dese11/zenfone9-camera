#!/bin/sh
# Cross-build libcamera for the phone (aarch64, postmarketOS/Alpine edge, musl)
# on an x86_64 host, with no qemu. It produces the same configuration and
# outputs as build.sh (DESTDIR tree in /out/root).
#
# Runs inside an x86_64 alpine:edge container. /src = libcamera tree,
# /out = build output:
#   cp rootfs/libcamera/build-cross.sh <out>/
#   podman run --rm --arch amd64 -v <src>:/src:Z -v <out>:/out:Z \
#       docker.io/library/alpine:edge sh /out/build-cross.sh
#
# Toolchain: clang/lld targeting aarch64-alpine-linux-musl against an aarch64
# sysroot (/out/sysroot) populated with apk from the aarch64 repositories:
# the same -dev packages as build.sh, plus gcc/g++ for crt files, libgcc and
# the libstdc++ headers. The C++ runtime is the same libstdc++ as a native
# gcc build. The sysroot and the meson build dir persist in /out, so later
# runs are incremental. Set CLEAN=1 to start from scratch.
set -eux

DEV_PKGS="musl-dev gcc g++ libstdc++-dev linux-headers eudev-dev gnutls-dev libevent-dev \
	libpisp-dev libunwind-dev libyuv-dev yaml-dev mesa-dev libdrm-dev libjpeg-turbo-dev libyuv"
SYSROOT=/out/sysroot
TRIPLE=aarch64-alpine-linux-musl

if [ "${CLEAN:-0}" = 1 ]; then rm -rf /out/build-cross "$SYSROOT"; fi
mkdir -p /out/apk-cache

# Host tools (x86_64). Python modules match build.sh (code generators).
apk add --no-cache clang lld llvm meson pkgconf coreutils py3-jinja2 py3-ply py3-yaml \
	openssl git alpine-keys

# Target sysroot (aarch64), refreshed on every run so it tracks Alpine edge
# like build.sh does.
REPOS="-X https://dl-cdn.alpinelinux.org/alpine/edge/main -X https://dl-cdn.alpinelinux.org/alpine/edge/community"
if [ ! -d "$SYSROOT/etc/apk" ]; then
	mkdir -p "$SYSROOT/etc/apk"
	# Packages are verified with Alpine's aarch64 signing keys (alpine-keys).
	mkdir -p "$SYSROOT/etc/apk/keys"
	cp /usr/share/apk/keys/aarch64/* "$SYSROOT/etc/apk/keys/"
	# shellcheck disable=SC2086
	apk add --root "$SYSROOT" --arch aarch64 --initdb --no-scripts --cache-dir /out/apk-cache \
		$REPOS alpine-keys
fi
# shellcheck disable=SC2086
apk add --root "$SYSROOT" --arch aarch64 --no-scripts --cache-dir /out/apk-cache $REPOS $DEV_PKGS
# shellcheck disable=SC2086
apk upgrade --root "$SYSROOT" --arch aarch64 --no-scripts --cache-dir /out/apk-cache $REPOS

GCCVER=$(ls "$SYSROOT/usr/lib/gcc/$TRIPLE/")
cat > /out/aarch64-cross.ini <<EOF
[binaries]
c = ['clang', '--target=$TRIPLE', '--sysroot=$SYSROOT', '--gcc-toolchain=$SYSROOT/usr']
cpp = ['clang++', '--target=$TRIPLE', '--sysroot=$SYSROOT', '--gcc-toolchain=$SYSROOT/usr']
c_ld = 'lld'
cpp_ld = 'lld'
ar = 'llvm-ar'
strip = 'llvm-strip'
objcopy = 'llvm-objcopy'
pkg-config = 'pkgconf'

[properties]
sys_root = '$SYSROOT'
pkg_config_libdir = ['$SYSROOT/usr/lib/pkgconfig', '$SYSROOT/usr/share/pkgconfig']

[host_machine]
system = 'linux'
cpu_family = 'aarch64'
cpu = 'aarch64'
endian = 'little'
EOF
echo "target gcc runtime: $GCCVER"

export PKG_CONFIG_SYSROOT_DIR="$SYSROOT"
export PKG_CONFIG_LIBDIR="$SYSROOT/usr/lib/pkgconfig:$SYSROOT/usr/share/pkgconfig"

cd /src
[ -d /out/build-cross/meson-private ] || meson setup /out/build-cross --cross-file /out/aarch64-cross.ini \
	--prefix=/usr --libdir=lib --buildtype=plain \
	-Db_lto=false -Dv4l2=enabled -Dwerror=false -Ddocumentation=disabled \
	-Dqcam=disabled -Dgstreamer=disabled -Dpycamera=disabled -Dlc-compliance=disabled \
	-Dcam=enabled -Dtest=false
meson compile -C /out/build-cross -j "${JOBS:-16}"
rm -rf /out/root
DESTDIR=/out/root meson install --no-rebuild -C /out/build-cross
