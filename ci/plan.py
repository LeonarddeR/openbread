#!/usr/bin/env python3
"""Decide which recipes need building.

A package version is built once, as NAME_VERSION_ARCH, and never changes. So a
recipe needs building only when that name has not been built yet, and a recipe
that changed while its name already exists is an error: its version has to be
raised.

    plan.py --released RELEASES.txt [--changed CHANGED.txt] [PACKAGES_DIR]

RELEASES.txt lists the names already built, one per line: the builder uses the
packages in its pool, and the workflow uses those on the live feed. CHANGED.txt
lists paths changed since the base commit. Prints {"build": [...]} as JSON and
exits 1 with the problems on stderr if there are any.
"""

import argparse
import json
from pathlib import Path
import re
import sys


def read_package(recipe):
    """Name, version and arch from the package: block of a package.yaml."""
    fields = {}
    in_package = False
    for line in recipe.read_text().splitlines():
        if re.match(r'^\S', line):
            in_package = line.rstrip() == 'package:'
            continue
        match = re.match(r'^  (name|version|arch): *(.*?) *(#.*)?$', line)
        if in_package and match:
            fields[match.group(1)] = match.group(2).strip('"\'')
    missing = {'name', 'version', 'arch'} - fields.keys()
    if missing:
        raise ValueError(f'{recipe}: no {", ".join(sorted(missing))} in the package block')
    return fields


def plan(packages, released, changed):
    build, problems, seen = [], [], {}
    touched = {Path(p).parts[1] for p in changed
               if len(Path(p).parts) > 2 and Path(p).parts[0] == packages.name}
    for recipe in sorted(packages.glob('*/package.yaml')):
        directory = recipe.parent.name
        try:
            fields = read_package(recipe)
        except ValueError as error:
            problems.append(str(error))
            continue
        tag = f'{fields["name"]}_{fields["version"]}_{fields["arch"]}'
        if tag in seen:
            problems.append(f'{directory} and {seen[tag]} are both {tag}')
        seen[tag] = directory
        if tag in released:
            if directory in touched:
                problems.append(
                    f'{directory} changed but is still {fields["name"]} {fields["version"]}, '
                    'which is already published. Raise the version.')
        else:
            build.append({'name': fields['name'], 'dir': directory, 'tag': tag})
    return build, problems


def lines(path):
    return set(Path(path).read_text().split()) if path else set()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--released', required=True)
    parser.add_argument('--changed')
    parser.add_argument('packages', nargs='?', default='packages')
    args = parser.parse_args(argv)
    build, problems = plan(Path(args.packages), lines(args.released), lines(args.changed))
    for problem in problems:
        print(f'plan: {problem}', file=sys.stderr)
    print(json.dumps({'build': build}))
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
