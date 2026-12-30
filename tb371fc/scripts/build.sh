#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
set -eu
src=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
build=${BUILD_DIR:-"$src/build-tb371fc"}
jobs=${JOBS:-4}
mkdir -p "$build"
cd "$build"
exec 9> .tb371fc-build.lock
flock -n 9 || { printf '%s\n' 'Another build owns this directory' >&2; exit 1; }
if [ ! -f build.ninja ] ||
   ! grep -qs '^#define CONFIG_TPM 1$' config-host.h ||
   { pkg-config --exists libtpms && ! grep -qs '^#define CONFIG_TB371FC_LIBTPMS 1$' config-host.h; } ||
   ! grep -qs "^#define CONFIG_GCRYPT 1$" config-host.h ||
   ! grep -Eqs '^#define CONFIG_PIXMAN([[:space:]]+1)?[[:space:]]*$' config-host.h; then
    "$src/configure" \
        --target-list=aarch64-softmmu \
        --with-devices-aarch64=tb371fc \
        --without-default-devices \
        --without-default-features \
        --enable-system --enable-tcg --enable-fdt --enable-gcrypt --enable-pixman --enable-tpm \
        --disable-docs --disable-tools --disable-guest-agent
fi
ninja -j "$jobs" qemu-system-aarch64
printf '\nBuilt %s/qemu-system-aarch64\n' "$build"
