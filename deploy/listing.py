#!/usr/bin/env python3
"""Write the HTML pages for a tree of feeds.

    listing.py TREE [--updated 2026-12-03T18:30:00Z]

TREE is what breadpkg feed writes: index.json and one directory per target,
each with a Packages file. This adds an index.html at the top and in every
feed, and a style.css. It runs inside the builder image, uses only the Python
standard library, and escapes everything that comes from a package.

The pages are plain HTML with no scripts. Each feed page has one table of its
packages, with a caption, column headers, the package name as the row header,
and links whose text says what they download. The layout follows apt-webindex:
one table per repository, one row per package.
"""

import argparse
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import re
import sys
import urllib.parse

CSS = """\
:root {
  color-scheme: light dark;
  --text: #1b1b1b;
  --muted: #4a4a4a;
  --background: #ffffff;
  --link: #0a4bbd;
  --border: #6b6b6b;
  --header: #eef1f6;
  --focus: #b35900;
}
@media (prefers-color-scheme: dark) {
  :root {
    --text: #f1f1f1;
    --muted: #c4c4c4;
    --background: #14161a;
    --link: #8fb5ff;
    --border: #9a9a9a;
    --header: #23272e;
    --focus: #ffb454;
  }
}
html { font-size: 100%; }
body {
  margin: 0 auto;
  padding: 0 1rem 2rem;
  max-width: 72rem;
  background: var(--background);
  color: var(--text);
  font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  line-height: 1.5;
}
a { color: var(--link); text-underline-offset: 0.15em; }
a:focus-visible, .scroll:focus-visible {
  outline: 3px solid var(--focus);
  outline-offset: 2px;
}
.skip {
  position: absolute;
  left: -999rem;
  background: var(--background);
  padding: 0.5rem 1rem;
}
.skip:focus { left: 0.5rem; top: 0.5rem; z-index: 10; }
.visually-hidden {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
  clip-path: inset(50%);
  white-space: nowrap;
}
header { border-bottom: 2px solid var(--border); padding: 0.75rem 0; }
header .site { margin: 0 0 0.5rem; font-weight: bold; }
nav ul { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 0.25rem 1.25rem; }
nav a[aria-current="page"] { font-weight: bold; text-decoration: none; border-bottom: 3px solid currentColor; }
h1 { font-size: 1.75rem; margin: 1.5rem 0 0.5rem; }
h2 { font-size: 1.35rem; margin: 2rem 0 0.5rem; }
code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; overflow-wrap: anywhere; }
.scroll { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; min-width: 48rem; }
caption { text-align: left; padding: 0.5rem 0; font-weight: bold; }
th, td { border: 1px solid var(--border); padding: 0.5rem 0.75rem; text-align: left; vertical-align: top; }
thead th { background: var(--header); }
tbody th { font-weight: bold; background: var(--header); }
.note { display: block; color: var(--muted); }
footer { border-top: 2px solid var(--border); margin-top: 2rem; padding-top: 0.75rem; color: var(--muted); }
@media (forced-colors: active) {
  th, td { border-color: CanvasText; }
  nav a[aria-current="page"] { border-bottom-color: LinkText; }
}
"""


def esc(value):
    return html.escape(str(value), quote=True)


def parse_packages(text):
    """The stanzas of a Packages file as dicts. Lines that start with a space continue the field above."""
    packages = []
    for stanza in re.split(r'\n\s*\n', text.strip()):
        fields, last = {}, None
        for line in stanza.splitlines():
            if line[:1] in (' ', '\t') and last:
                fields[last] += ' ' + line.strip()
            elif ': ' in line:
                last, value = line.split(': ', 1)
                fields[last] = value.strip()
        if 'Package' in fields:
            packages.append(fields)
    return sorted(packages, key=lambda p: p['Package'].casefold())


def human_size(count):
    size = float(count)
    for unit in ('bytes', 'KB', 'MB', 'GB'):
        if size < 1024 or unit == 'GB':
            return f'{int(size)} bytes' if unit == 'bytes' else f'{size:.1f} {unit}'
        size /= 1024


def web_link(url):
    return url if re.match(r'https?://[^\s]+$', url or '') else None


def anchor(name):
    return 'pkg-' + re.sub(r'[^A-Za-z0-9._-]', '-', name)


def requires(depends, names):
    """The Depends field as text, with the packages in this feed linked to their rows."""
    parts = []
    for item in [d.strip() for d in depends.split(',') if d.strip()]:
        name = item.split()[0]
        parts.append(f'<a href="#{esc(anchor(name))}">{esc(item)}</a>' if name in names else esc(item))
    return ', '.join(parts) or 'Nothing'


def document(title, root, current, feeds, body, updated, skip='Skip to the content'):
    here = ' aria-current="page"'
    nav = ''.join(
        f'<li><a href="{esc(root + urllib.parse.quote(name))}/"{here if name == current else ""}>{esc(name)}</a></li>'
        for name in feeds)
    return f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<link rel="stylesheet" href="{esc(root)}style.css">
</head>
<body>
<a class="skip" href="#main">{esc(skip)}</a>
<header>
<p class="site"><a href="{esc(root or "./")}">Openbread</a></p>
<nav aria-label="Feeds">
<ul>
{nav}
</ul>
</nav>
</header>
<main id="main">
{body}
</main>
<footer>
<p>Updated <time datetime="{esc(updated)}">{esc(updated.replace("T", " ").replace("Z", " UTC"))}</time>.</p>
</footer>
</body>
</html>
'''


def feed_page(name, description, packages, feeds, updated):
    names = {p['Package'] for p in packages}
    rows = []
    for p in packages:
        filename = p.get('Filename', '')
        label = f'{p["Package"]} {p.get("Version", "")}'.strip()
        notes = []
        if p.get('Reboot-Required', '').lower() == 'yes':
            notes.append('Restart the reader after installing.')
        project = web_link(p.get('URL'))
        if project:
            notes.append(f'<a href="{esc(project)}">Project page<span class="visually-hidden"> for {esc(p["Package"])}</span></a>')
        note = ''.join(f'<span class="note">{n}</span>' for n in notes)
        size = human_size(p['Size']) if p.get('Size', '').isdigit() else ''
        download = (f'<a href="{esc(urllib.parse.quote(filename))}">Download'
                    f'<span class="visually-hidden"> {esc(label)}</span></a>') if filename else ''
        rows.append(
            f'<tr id="{esc(anchor(p["Package"]))}">'
            f'<th scope="row">{esc(p["Package"])}</th>'
            f'<td>{esc(p.get("Version", ""))}</td>'
            f'<td>{esc(p.get("Description", ""))}{note}</td>'
            f'<td>{requires(p.get("Depends", ""), names)}</td>'
            f'<td>{esc(p.get("License", ""))}</td>'
            f'<td>{esc(size)}</td>'
            f'<td>{download}</td></tr>')
    count = f'{len(packages)} package{"" if len(packages) == 1 else "s"}'
    if packages:
        packages_html = f'''<h2 id="packages">Packages</h2>
<div class="scroll" role="region" aria-labelledby="packages" tabindex="0">
<table>
<caption>{esc(count)} in the {esc(name)} feed, sorted by name</caption>
<thead>
<tr><th scope="col">Package</th><th scope="col">Version</th><th scope="col">Description</th><th scope="col">Requires</th><th scope="col">License</th><th scope="col">Size</th><th scope="col">Download</th></tr>
</thead>
<tbody>
{chr(10).join(rows)}
</tbody>
</table>
</div>'''
    else:
        packages_html = '<h2 id="packages">Packages</h2>\n<p>No packages in this feed yet.</p>'
    body = f'''<h1>{esc(name)}</h1>
<p>{esc(description)}</p>
{packages_html}'''
    return document(f'{name}, Openbread package feed', '../', name, feeds, body, updated,
                    'Skip to the package list')


def overview_page(entries, feeds, updated):
    items = ''.join(
        f'<li><a href="{esc(urllib.parse.quote(name))}/">{esc(name)}</a>: {esc(description)} '
        f'({len(packages)} package{"" if len(packages) == 1 else "s"})</li>\n'
        for name, description, packages in entries)
    body = f'''<h1>Openbread package feeds</h1>
<p>Leaven packages for Humanware braille displays</p>
<h2 id="feeds">Feeds</h2>
<ul>
{items}</ul>
<p>The same lists in a machine-readable form are in <a href="index.json">index.json</a>.</p>'''
    return document('Openbread package feeds', '', None, feeds, body, updated, 'Skip to the content')


def write(tree, updated):
    tree = Path(tree)
    try:
        described = json.loads((tree / 'index.json').read_text()).get('targets', {})
    except (OSError, ValueError):
        described = {}
    names = sorted((d.name for d in tree.iterdir() if d.is_dir() and (d / 'Packages').is_file()),
                   key=lambda n: (n != 'all', n))
    entries = []
    for name in names:
        packages = parse_packages((tree / name / 'Packages').read_text())
        entries.append((name, described.get(name, {}).get('description', ''), packages))
    (tree / 'style.css').write_text(CSS)
    (tree / 'index.html').write_text(overview_page(entries, names, updated))
    for name, description, packages in entries:
        (tree / name / 'index.html').write_text(feed_page(name, description, packages, names, updated))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('tree')
    parser.add_argument('--updated', default=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
    args = parser.parse_args(argv)
    write(args.tree, args.updated)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(f'listing: {error}', file=sys.stderr)
        sys.exit(1)
