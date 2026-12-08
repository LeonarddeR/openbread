#!/bin/sh
# Installs what `cargo bread build` needs: a pinned Rust nightly with rust-src
# and llvm-tools, Zig, cargo-zigbuild and cargo-bread. deploy/build.Dockerfile
# and .github/workflows/build.yml both run this, so the pins live only here.
# Run as root. Needs curl, xz-utils, ca-certificates and gcc.
set -eu

# Bump these together, then check a Rust recipe still builds.
NIGHTLY=2026-12-08
RUSTUP=1.29.3
ZIG=0.15.1
CARGO_ZIGBUILD=0.24.1
BREAD_APP_REV=18ca097d2494f435b9bbdc49a071debb89db6b1c

arch=$(uname -m)
case "$arch" in
  x86_64|aarch64) ;;
  *) echo "unsupported architecture: $arch" >&2; exit 1 ;;
esac

export RUSTUP_HOME=/opt/rustup CARGO_HOME=/opt/cargo
export PATH="$CARGO_HOME/bin:$PATH"

curl -fsSL "https://static.rust-lang.org/rustup/archive/$RUSTUP/$arch-unknown-linux-gnu/rustup-init" \
  -o /tmp/rustup-init
chmod +x /tmp/rustup-init
/tmp/rustup-init -y --no-modify-path --profile minimal \
  --default-toolchain "nightly-$NIGHTLY" \
  --component rust-src --component llvm-tools
rm /tmp/rustup-init

# cargo-bread builds with +nightly; make that name resolve to the pinned one.
ln -s "nightly-$NIGHTLY-$arch-unknown-linux-gnu" "$RUSTUP_HOME/toolchains/nightly-$arch-unknown-linux-gnu"
rustup default nightly

mkdir -p /opt/zig
curl -fsSL "https://ziglang.org/download/$ZIG/zig-$arch-linux-$ZIG.tar.xz" \
  | tar -xJ -C /opt/zig --strip-components=1
ln -s /opt/zig/zig /usr/local/bin/zig

cargo install --locked --root /usr/local "cargo-zigbuild@$CARGO_ZIGBUILD"
cargo install --locked --root /usr/local --git https://github.com/LibreBraille/bread-app.git \
  --rev "$BREAD_APP_REV" cargo-bread

# The shims for everyone. Builds set their own CARGO_HOME (the build user's),
# with RUSTUP_HOME=/opt/rustup; drop what the installs downloaded.
for b in cargo rustc rustup; do ln -sf /opt/cargo/bin/$b /usr/local/bin/$b; done
rm -rf /opt/cargo/registry /opt/cargo/git
