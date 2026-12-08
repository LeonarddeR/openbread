# openbread

Recipes for the packages on openbread.bussiere.dev. `./build.sh` builds them into `feeds/`.

## Versions and tags

A package version has two parts, as in Debian and opkg: `0.4.4-1` is source version 0.4.4, packaged once.

- The source repository tags its releases with its own version only, as `vX.Y.Z` (`v0.4.4`, `v0.7.0`). A tag never carries a package revision or a package name.
- The recipe's `version` is the source tag without the `v`, then the revision after a dash: tag `v0.7.0` gives `0.7.0-1`. Raise the revision (`0.7.0-1` to `0.7.0-2`) when only the recipe changes: its scripts, dependencies or install steps. Use a new source tag when the source changes, and start the revision again at 1.
- A recipe fetches `https://github.com/LibreBraille/<repo>/archive/refs/tags/vX.Y.Z.tar.gz` and pins its `sha256`. A tag is never moved or deleted once a recipe uses it, because that changes or breaks the pinned archive.

## Builds and publishing

One machine builds and serves the packages. `deploy/builder.py` runs in a container, every five minutes:

- fetches main and builds each recipe whose `NAME_VERSION_ARCH` is not in the pool yet, in a throwaway container from `deploy/build.Dockerfile`
- keeps every built `.ipk` in the pool, never rewritten, so raise the version whenever a recipe changes
- rebuilds the per-target feeds from the pool with `breadpkg feed -newest` and switches `current` to them once they check out
- links every pooled `.ipk` into `web/archive`, so an older version stays downloadable at its feed URL after a newer one replaces it in the feeds

`.github/workflows/build.yml` checks recipes before they are merged and publishes nothing.

### Setting up

The host needs Docker with the compose plugin and git.

```
git clone https://github.com/LibreBraille/openbread.git
cd openbread/deploy
cp env.example .env
docker compose up -d --build
```

Edit `.env` first. `builder` runs the loop and needs the Docker socket to start the build containers. `web` is nginx, named `openbread`, on the reverse proxy's `proxy` network. Point the proxy at `openbread:8080`.

Source tarballs go in `web/sources` in the data directory and are served at `/sources/`.

### Tests

```
python3 -I ci/test_plan.py
python3 -I deploy/test_builder.py
python3 -I deploy/test_listing.py
```
