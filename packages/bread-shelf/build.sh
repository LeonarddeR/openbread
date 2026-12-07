#!/bin/sh
# Builds bread-shelf for the reader.
#
# SRCDIR  holds bread-shelf/, bread-sdk/ and download/ (the FFmpeg and curl tarballs)
# OUT     receives bread-shelf and shelf-play
#
# Needs Debian arm-linux-gnueabihf-gcc, make and python3 (whose lzma module unpacks the
# tarballs, so no xz is needed).
set -eu
srcdir=$1
out=$2
rm -rf "$srcdir/unpacked"
mkdir -p "$srcdir/unpacked"
for tarball in ffmpeg-6.1.2 curl-7.87.0; do
    python3 -I -c 'import sys, tarfile; tarfile.open(sys.argv[1]).extractall(sys.argv[2], filter="data")' \
        "$srcdir/download/$tarball.tar.xz" "$srcdir/unpacked"
done
DEPS=$srcdir/deps sh "$srcdir/bread-shelf/tools/fetch-deps.sh" "$srcdir/unpacked/ffmpeg-6.1.2" "$srcdir/unpacked/curl-7.87.0"
DEPS=$srcdir/deps sh "$srcdir/bread-shelf/build.sh" "$srcdir/bread-sdk" "$out"
