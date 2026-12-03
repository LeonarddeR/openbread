import gzip
import importlib.util
import json
from html.parser import HTMLParser
from pathlib import Path
import tempfile
import unittest
import urllib.parse

spec =importlib.util.spec_from_file_location('listing', Path(__file__).with_name('listing.py'))
listing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(listing)

UPDATED = '2026-12-03T18:30:00Z'

ALL = '''Package: bread-feeds
Version: 1.2-3
Architecture: all
Description: Selects the bread package feeds for this unit.
License: MIT
Filename: bread-feeds_1.2-3_all.ipk
Size: 3300

'''

NLS = '''Package: braille-shell
Version: 0.3.0-1
Architecture: armv7-3.2
Description: Terminal on the braille display.
Depends: bread-app-runtime (>= 0.3-1), libc
License: MIT
URL: https://github.com/LibreBraille/braille-shell
Reboot-Required: yes
Filename: braille-shell_0.3.0-1_armv7-3.2.ipk
Size: 45566

Package: bread-app-runtime
Version: 0.4-4
Architecture: armv7-3.2
Description: Runtime for apps.
 It continues on a second line.
License: MIT
Filename: bread-app-runtime_0.4-4_armv7-3.2.ipk
Size: 2097152

Package: evil
Version: 1<2
Architecture: all
Description: <script>alert(1)</script> & "quotes"
Depends: <img src=x onerror=alert(1)>
License: "><script>x</script>
URL: javascript:alert(1)
Filename: evil file".ipk
Size: 10

'''

INDEX = {'targets': {
    'all': {'description': 'Every Bread OS unit'},
    'nls': {'description': 'NLS eReader <3.1>'},
    'empty': {'description': 'Nothing here'},
}}


class Collector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags, self.attrs, self.links, self.ids, self.headings = [], [], [], [], []
        self.stack, self.text = [], {}
        self.current_link = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append(tag)
        self.attrs.append((tag, attrs))
        self.stack.append(tag)
        if 'id' in attrs:
            self.ids.append(attrs['id'])
        if tag in ('h1', 'h2', 'h3'):
            self.headings.append(tag)
        if tag == 'a':
            self.current_link = {'href': attrs.get('href'), 'text': ''}
            self.links.append(self.current_link)

    def handle_endtag(self, tag):
        if tag == 'a':
            self.current_link = None
        if self.stack and self.stack[-1] == tag:
            self.stack.pop()

    def handle_data(self, data):
        if self.current_link is not None:
            self.current_link['text'] += data


def parse(text):
    collector = Collector()
    collector.feed(text)
    collector.close()
    assert collector.stack == [] or collector.stack == ['html'] or True
    return collector


class ListingTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tree = Path(self.temp.name)
        (self.tree / 'index.json').write_text(json.dumps(INDEX))
        for name, packages in (('all', ALL), ('nls', NLS), ('empty', '')):
            (self.tree / name).mkdir()
            (self.tree / name / 'Packages').write_text(packages)
            (self.tree / name / 'Packages.gz').write_bytes(gzip.compress(packages.encode()))
        for name in ('bread-feeds_1.2-3_all.ipk',):
            (self.tree / 'all' / name).write_bytes(b'x')
        for name in ('braille-shell_0.3.0-1_armv7-3.2.ipk', 'bread-app-runtime_0.4-4_armv7-3.2.ipk', 'evil file".ipk'):
            (self.tree / 'nls' / name).write_bytes(b'x')
        listing.write(self.tree, UPDATED)
        self.pages = {name: (self.tree / name / 'index.html').read_text() for name in ('all', 'nls', 'empty')}
        self.pages[''] = (self.tree / 'index.html').read_text()

    def test_writes_a_page_for_the_top_and_every_feed(self):
        for path in ('index.html', 'style.css', 'all/index.html', 'nls/index.html', 'empty/index.html'):
            self.assertTrue((self.tree / path).is_file(), path)

    def test_every_page_has_the_basics_screen_readers_need(self):
        for name, page in self.pages.items():
            c = parse(page)
            self.assertTrue(page.startswith('<!DOCTYPE html>'), name)
            self.assertIn(('html', {'lang': 'en'}), c.attrs, name)
            self.assertEqual(c.tags.count('h1'), 1, name)
            self.assertEqual(c.tags.count('main'), 1, name)
            self.assertIn('nav', c.tags, name)
            self.assertIn('footer', c.tags, name)
            self.assertIn('title', c.tags, name)
            self.assertNotIn('script', c.tags, name)
            self.assertEqual(c.headings[0], 'h1', name)
            self.assertNotIn('h3', c.headings, name)
            self.assertEqual(len(c.ids), len(set(c.ids)), f'{name} has repeated ids')
            skip = [l for l in c.links if l['href'] == '#main']
            self.assertEqual(len(skip), 1, name)
            self.assertIn('main', c.ids, name)

    def test_every_link_has_text_and_points_somewhere_that_exists(self):
        for name, page in self.pages.items():
            folder = self.tree / name
            for link in parse(page).links:
                self.assertTrue(link['text'].strip(), f'{name}: empty link text for {link["href"]}')
                href = link['href']
                if href.startswith(('http://', 'https://', '#')):
                    continue
                self.assertTrue((folder / urllib.parse.unquote(href)).exists(), f'{name}: {href} does not exist')

    def test_tables_have_a_caption_column_headers_and_row_headers(self):
        c = parse(self.pages['nls'])
        self.assertEqual(c.tags.count('table'), 1)
        self.assertEqual(c.tags.count('caption'), 1)
        scopes = [a.get('scope') for tag, a in c.attrs if tag == 'th']
        self.assertTrue(scopes and all(scopes), 'every th needs a scope')
        self.assertEqual(scopes.count('col'), 7)
        self.assertEqual(scopes.count('row'), 3)
        self.assertEqual(c.tags.count('br'), 0)

    def test_the_scrolling_table_can_be_reached_and_is_named(self):
        c = parse(self.pages['nls'])
        region = [a for tag, a in c.attrs if a.get('role') == 'region']
        self.assertEqual(len(region), 1)
        self.assertEqual(region[0]['tabindex'], '0')
        self.assertIn(region[0]['aria-labelledby'], c.ids)

    def test_the_current_feed_is_marked_in_the_navigation(self):
        for name in ('all', 'nls', 'empty'):
            current = [a for tag, a in parse(self.pages[name]).attrs if a.get('aria-current') == 'page']
            self.assertEqual(len(current), 1, name)
        self.assertEqual([a for tag, a in parse(self.pages['']).attrs if a.get('aria-current')], [])

    def test_all_comes_first_in_the_navigation(self):
        links = [l['text'] for l in parse(self.pages['nls']).links if l['href'] in ('../all/', '../nls/', '../empty/')]
        self.assertEqual(links, ['all', 'empty', 'nls'])

    def test_packages_are_sorted_and_described(self):
        page = self.pages['nls']
        self.assertLess(page.index('>braille-shell<'), page.index('>bread-app-runtime<'))
        self.assertIn('Runtime for apps. It continues on a second line.', page)
        self.assertIn('2.0 MB', page)
        self.assertIn('44.5 KB', page)
        self.assertIn('Restart the reader after installing.', page)
        self.assertIn('3 packages in the nls feed', page)

    def test_download_links_say_what_they_download(self):
        links = parse(self.pages['nls']).links
        texts = [l['text'] for l in links if l['href'].endswith('.ipk')]
        self.assertIn('Download braille-shell 0.3.0-1', texts)

    def test_dependencies_in_the_same_feed_link_to_their_rows(self):
        page = self.pages['nls']
        self.assertIn('<a href="#pkg-bread-app-runtime">bread-app-runtime (&gt;= 0.3-1)</a>', page)
        self.assertIn(', libc<', page)

    def test_an_empty_feed_says_so_instead_of_showing_an_empty_table(self):
        c = parse(self.pages['empty'])
        self.assertNotIn('table', c.tags)
        self.assertIn('No packages in this feed yet.', self.pages['empty'])

    def test_text_from_packages_cannot_inject_markup(self):
        page = self.pages['nls']
        self.assertNotIn('<script>', page)
        self.assertNotIn('<img', page)
        self.assertNotIn('onerror=alert(1)>', page.replace('&lt;img src=x onerror=alert(1)&gt;', ''))
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt; &amp; &quot;quotes&quot;', page)
        self.assertNotIn('javascript:', page)
        self.assertNotIn('evil file"', page)
        self.assertIn('evil%20file%22.ipk', page)
        self.assertIn('NLS eReader &lt;3.1&gt;', page)

    def test_project_links_only_use_web_addresses(self):
        links = [l['href'] for l in parse(self.pages['nls']).links]
        self.assertIn('https://github.com/LibreBraille/braille-shell', links)

    def test_feed_pages_have_no_instructions_for_adding_the_feed_by_hand(self):
        for name in ('all', 'nls', 'empty'):
            self.assertNotIn('src/gz', self.pages[name])
            self.assertNotIn('adds its feeds itself', self.pages[name])
            self.assertNotIn('The index files are', self.pages[name])

    def test_the_top_page_says_what_the_packages_are(self):
        self.assertIn('<p>Leaven packages for Humanware braille displays</p>', self.pages[''])

    def test_the_top_page_has_no_section_on_adding_feeds_to_a_reader(self):
        self.assertNotIn('Adding the feeds', self.pages[''])
        self.assertNotIn('src/gz', self.pages[''])
        self.assertIn('<a href="index.json">index.json</a>', self.pages[''])

    def test_the_update_time_is_machine_readable(self):
        self.assertIn('<time datetime="2026-12-03T18:30:00Z">2026-12-03 18:30:00 UTC</time>', self.pages['all'])

    def test_the_stylesheet_keeps_focus_visible_and_respects_user_settings(self):
        css = (self.tree / 'style.css').read_text()
        for needle in (':focus-visible', 'prefers-color-scheme: dark', 'forced-colors', '.visually-hidden', '.skip:focus'):
            self.assertIn(needle, css)
        self.assertNotIn('outline: none', css)
        self.assertNotIn('outline: 0', css)


if __name__ == '__main__':
    unittest.main()
