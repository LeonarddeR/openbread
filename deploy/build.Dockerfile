# The build environment for Openbread packages: Debian trixie, the ARM cross
# compiler, and breadpkg built from the commit pinned in breadpkg.rev.
#
# builder.py builds this image, with the breadpkg sources in the build context
# as breadpkg-src/. Packages build in throwaway containers of it, as an
# unprivileged user, with nothing mounted from the host.

FROM debian:trixie@sha256:9c6e381421d0f48d1b8133e573f33c185ee16cbf505eda9c4a8a4791b25ea8a6 AS breadpkg
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates golang-go \
 && rm -rf /var/lib/apt/lists/*
COPY breadpkg-src /src
WORKDIR /src
RUN CGO_ENABLED=0 go build -mod=vendor -trimpath -o /breadpkg ./src

FROM debian:trixie@sha256:9c6e381421d0f48d1b8133e573f33c185ee16cbf505eda9c4a8a4791b25ea8a6
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl xz-utils git make patch procps python3 gcc g++ \
      gcc-arm-linux-gnueabihf g++-arm-linux-gnueabihf \
      binutils-arm-linux-gnueabihf libc6-dev-armhf-cross \
 && rm -rf /var/lib/apt/lists/*
COPY --from=breadpkg /breadpkg /usr/local/bin/breadpkg
# The Rust toolchain, Zig and cargo-bread, for apps built with cargo bread.
COPY --chmod=755 install-rust-toolchain.sh /tmp/
RUN /tmp/install-rust-toolchain.sh && rm /tmp/install-rust-toolchain.sh
# Writes the HTML pages for a feeds tree. Standard library only.
COPY --chmod=755 listing.py /usr/local/bin/openbread-listing
RUN useradd --create-home --uid 1000 build \
 && mkdir /work \
 && chown build:build /work
USER build
# The toolchain is read-only in /opt; cargo downloads crates into the build user's home.
ENV RUSTUP_HOME=/opt/rustup CARGO_HOME=/home/build/.cargo
WORKDIR /work
