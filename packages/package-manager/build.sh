#!/bin/sh
# Cross-compiles Package Manager against the Bread SDK, as cellshock's
# build/build-development-tools.sh does at v0.3.2.
#
# SRCDIR  holds package-manager/ and bread-sdk/
# OUT     receives the package-manager binary
#
# Needs Debian arm-linux-gnueabihf-gcc 14, make and python3.
set -eu
srcdir=$1
out=$2
here=$(cd "$(dirname "$0")" && pwd)
sdk=$srcdir/bread-sdk
pm=$srcdir/package-manager

# The SDK builds the library Package Manager links against, and the import
# stubs that pin its glibc symbols to the reader's versions.
make -C "$sdk" dist/libbread-app.so

mkdir -p "$out"
cflags='-std=gnu11 -O2 -Wall -Wextra -Werror'
# Package Manager uses 64-bit file offsets; compat.h reads stat/flock through
# the kernel ABI, and the fcntl shim keeps the GLIBC_2.4 symbol.
armflags='-mcpu=cortex-a5 -mfpu=vfpv3-d16 -mfloat-abi=hard -fno-tree-vectorize'
wrap='-Wl,--wrap=dlopen,--wrap=dlsym,--wrap=dlclose,--wrap=dlerror,--wrap=dladdr,--wrap=dladdr1'
# --version prints this recipe's package version.
version=$(sed -n 's/^  version: "\(.*\)"$/\1/p' "$here/package.yaml")
[ -n "$version" ] || { echo 'build.sh: no version in package.yaml' >&2; exit 1; }
arm-linux-gnueabihf-gcc $cflags $armflags "-DPM_VERSION=\"$version\"" \
    -I"$pm/source" -I"$sdk/runtime/source" -no-pie \
    "$pm/source/main.c" "$pm/source/ui.c" "$pm/source/backend.c" "$pm/source/repos.c" \
    "$pm/source/reboot.c" "$pm/source/runtime.c" "$pm/source/install_view.c" "$pm/source/widget_ui.c" \
    "$sdk/build/glibc-compat.c" "$here/package-manager-compat.c" \
    -Wl,--wrap=__libc_start_main,--wrap=fcntl $wrap -L"$sdk/dist" -lbread-app \
    -Wl,--enable-new-dtags,-rpath,/opt/lib/bread-app-runtime \
    -L"$sdk/dist/obj/imports" -Wl,--no-as-needed -l:libdl.so.2 -Wl,--as-needed \
    -o "$out/package-manager"
python3 -I "$sdk/build/check-target-abi.py" --policy consumer "$out/package-manager" >/dev/null
