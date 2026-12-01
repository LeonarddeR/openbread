#!/bin/sh
# Cross-compiles Braille Shell against the Bread SDK.
#
# SRCDIR  holds braille-shell/ and bread-sdk/
# OUT     receives the braille-shell binary
#
# Needs Debian arm-linux-gnueabihf-gcc 14, make and python3.
set -eu
srcdir=$1
out=$2
sdk=$srcdir/bread-sdk
shell=$srcdir/braille-shell
vterm=$shell/vendor/libvterm-0.3.3

make -C "$sdk" dist/libbread-app.so

mkdir -p "$out"
cflags='-std=gnu11 -O2 -Wall -Wextra -Werror'
armflags='-mcpu=cortex-a5 -mfpu=vfpv3-d16 -mfloat-abi=hard -fno-tree-vectorize -D_TIME_BITS=32 -D_FILE_OFFSET_BITS=32'
wrap='-Wl,--wrap=dlopen,--wrap=dlsym,--wrap=dlclose,--wrap=dlerror,--wrap=dladdr,--wrap=dladdr1'
inc="-I$shell/engine -I$vterm/include -I$vterm/src -I$sdk/runtime/source"
arm-linux-gnueabihf-gcc -std=c99 -O2 -w $armflags $inc -r "$vterm"/src/*.c -o "$out/vterm-arm.o"
arm-linux-gnueabihf-gcc $cflags $armflags $inc -no-pie \
    "$shell/source/main.c" "$shell/engine/sdk.c" "$shell/engine/input.c" "$shell/engine/session.c" \
    "$out/vterm-arm.o" "$sdk/build/glibc-compat.c" \
    -Wl,--wrap=__libc_start_main $wrap -L"$sdk/dist" -lbread-app \
    -Wl,--enable-new-dtags,-rpath,/opt/lib/bread-app-runtime \
    -L"$sdk/dist/obj/imports" -Wl,--no-as-needed -l:libdl.so.2 -Wl,--as-needed \
    -o "$out/braille-shell"
python3 -I "$sdk/build/check-target-abi.py" --policy consumer "$out/braille-shell" >/dev/null
