#!/bin/sh
# Build every recipe in packages/, then assemble the per-target feeds in feeds/.
# Run on Linux (WSL is fine). BREADPKG overrides the breadpkg binary.
set -eu
cd "$(dirname "$0")"
case $(pwd -P) in
    /mnt/*) echo 'Build on the Linux filesystem, not under /mnt: files there all look executable, so package modes come out wrong.' >&2; exit 1 ;;
esac
bp=${BREADPKG:-breadpkg}
export BREADPKG_TARGETS="$PWD/targets.json"
only=${*:-$(ls packages)}
for name in $only; do
    echo "== $name"
    "$bp" build "packages/$name"
done
"$bp" feed -targets targets.json -o feeds $(ls packages/*/dist/*.ipk)
