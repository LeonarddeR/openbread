# The scheduler: runs deploy/builder.py in a loop. The builder starts the build
# containers through the Docker socket, so this container holds Docker's access to
# the host. It only runs this repository's own code, copied in when the image is
# built. Packages are built in the containers made from build.Dockerfile, never here.
#
# Build it from the repository root:
#   docker build -f deploy/scheduler.Dockerfile -t openbread-scheduler .
FROM debian:trixie@sha256:9c6e381421d0f48d1b8133e573f33c185ee16cbf505eda9c4a8a4791b25ea8a6

# git fetches the recipes, the Docker client (with buildx, for BuildKit) drives
# the host's daemon, and Python runs the builder.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates git python3 docker-cli docker-buildx \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --no-create-home --uid 1000 builder

COPY deploy/builder.py deploy/listing.py deploy/build.Dockerfile deploy/install-rust-toolchain.sh /opt/openbread/
COPY ci/plan.py /opt/openbread/plan.py

# The root file system is read-only, so the client's config and git go to /tmp.
ENV HOME=/tmp DOCKER_CONFIG=/tmp/docker-config
USER 1000:1000
ENTRYPOINT ["python3", "-I", "/opt/openbread/builder.py"]
CMD ["--home", "/data", "--every", "300"]
