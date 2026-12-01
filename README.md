# openbread

Recipes for the packages on openbread.bussiere.dev. `./build.sh` builds them into `feeds/`.

## Versions and tags

A package version has two parts, as in Debian and opkg: `0.4-1` is source version 0.4, packaged once.

- The source repository tags its releases with its own version only, as `vX.Y.Z` (`v0.4.4`, `v0.7.0`). A tag never carries a package revision or a package name.
- The recipe's `version` adds the revision after a dash. Raise the revision (`0.7-1` to `0.7-2`) when only the recipe changes: its scripts, dependencies or install steps. Use a new source tag when the source changes, and start the revision again at 1.
- A recipe fetches `https://github.com/LibreBraille/<repo>/archive/refs/tags/vX.Y.Z.tar.gz` and pins its `sha256`. A tag is never moved or deleted once a recipe uses it, because that changes or breaks the pinned archive.
