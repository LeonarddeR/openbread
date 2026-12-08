import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('builder', HERE / 'builder.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)
plan = builder.load_plan()

RECIPE = 'package:\n  name: {name}\n  version: "{version}"\n  arch: all\n'


def git(cwd, *args):
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.com', *args], cwd=cwd, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class FakeRunner:
    """Stands in for DockerRunner. Builds write a stub package, and feed writes
    one "all" feed holding the newest version of each package."""

    def __init__(self):
        self.built = []
        self.fed = 0
        self.fail = set()
        self.wrong_name = set()
        self.feed_fails = False
        self.engine_down = False
        self.tag = 'image-1'

    def build(self, repo, item, destination, log_path):
        self.built.append(item['tag'])
        if self.engine_down:
            raise builder.EngineError('docker create failed with status 1')
        if item['name'] in self.fail:
            raise builder.BuildFailed('exited with status 2')
        destination.mkdir(parents=True)
        name = 'other_1_all' if item['name'] in self.wrong_name else item['tag']
        (destination / f'{name}.ipk').write_bytes(item['tag'].encode())
        (destination / f'{name}.build.json').write_text('{}')

    def feed(self, ipks, targets, destination, log_path):
        self.fed += 1
        if self.feed_fails:
            raise builder.BuildFailed('exited with status 1')
        newest = {}
        for ipk in ipks:
            name, version, _ = ipk.stem.split('_')
            key = tuple(int(x) for x in version.replace('-', '.').split('.'))
            if name not in newest or key > newest[name][0]:
                newest[name] = (key, version, ipk)
        (destination / 'all').mkdir(parents=True)
        index = ''
        for name, (_, version, ipk) in sorted(newest.items()):
            data = ipk.read_bytes()
            (destination / 'all' / ipk.name).write_bytes(data)
            index += (f'Package: {name}\nVersion: {version}\nFilename: {ipk.name}\n'
                      f'SHA256sum: {hashlib.sha256(data).hexdigest()}\n\n')
        (destination / 'all' / 'Packages').write_text(index)
        (destination / 'all' / 'Packages.gz').write_bytes(gzip.compress(index.encode()))
        (destination / 'index.json').write_text('{}')


class BuilderTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.origin = root / 'origin'
        (self.origin / 'packages').mkdir(parents=True)
        (self.origin / 'targets.json').write_text('{"schema": 1}')
        git(self.origin, 'init', '-q', '-b', 'main')
        self.recipe('a', '1-1')
        self.recipe('b', '1-1')
        self.commit('first')
        self.site = builder.Site(root / 'home', keep=3)
        self.source = builder.Source(self.site.home / 'repo', str(self.origin), 'main')
        self.runner = FakeRunner()

    def recipe(self, name, version):
        directory = self.origin / 'packages' / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'package.yaml').write_text(RECIPE.format(name=name, version=version))

    def commit(self, message):
        git(self.origin, 'add', '-A')
        git(self.origin, 'commit', '-q', '-m', message)

    def run_once(self):
        return builder.run(self.site, self.source, self.runner, plan)

    def live(self):
        return (self.site.web / 'current').resolve()

    def listed(self):
        packages = (self.live() / 'all' / 'Packages').read_text()
        return [line.split(': ')[1] for line in packages.splitlines() if line.startswith(('Package', 'Version'))]

    def test_first_run_builds_everything_and_serves_it(self):
        self.assertEqual(self.run_once(), [])
        self.assertEqual(sorted(self.runner.built), ['a_1-1_all', 'b_1-1_all'])
        self.assertEqual(self.listed(), ['a', '1-1', 'b', '1-1'])
        self.assertTrue((self.site.pool / 'a_1-1_all.build.json').is_file())

    def test_a_quiet_run_builds_nothing(self):
        self.run_once()
        self.runner.built.clear()
        before = self.live()
        self.assertEqual(self.run_once(), [])
        self.assertEqual(self.runner.built, [])
        self.assertEqual(self.live(), before)

    def test_a_new_version_builds_only_that_package(self):
        self.run_once()
        self.runner.built.clear()
        self.recipe('a', '1-2')
        self.commit('bump a')
        self.assertEqual(self.run_once(), [])
        self.assertEqual(self.runner.built, ['a_1-2_all'])
        self.assertEqual(self.listed(), ['a', '1-2', 'b', '1-1'])
        self.assertEqual(len(self.site.pooled()), 3)

    def archived(self):
        return sorted(p.name for p in self.site.archive.iterdir())

    def test_older_versions_stay_in_the_archive(self):
        self.run_once()
        self.recipe('a', '1-2')
        self.commit('bump a')
        self.assertEqual(self.run_once(), [])
        self.assertEqual(self.listed(), ['a', '1-2', 'b', '1-1'])
        self.assertEqual(self.archived(), ['a_1-1_all.ipk', 'a_1-2_all.ipk', 'b_1-1_all.ipk'])
        self.assertEqual((self.site.archive / 'a_1-1_all.ipk').read_bytes(),
                         (self.site.pool / 'a_1-1_all.ipk').read_bytes())

    def test_the_archive_drops_files_that_should_not_be_there(self):
        self.run_once()
        for name in ('stray.ipk', '.a_1-1_all.ipk-partial'):
            (self.site.archive / name).write_bytes(b'x')
        (self.site.archive / 'link.ipk').symlink_to('/etc/passwd')
        self.assertEqual(self.run_once(), [])
        self.assertEqual(self.archived(), ['a_1-1_all.ipk', 'b_1-1_all.ipk'])

    def test_a_failed_build_does_not_stop_the_others_and_is_not_retried_until_the_recipe_changes(self):
        self.runner.fail.add('a')
        problems = self.run_once()
        self.assertEqual(len(problems), 1)
        self.assertIn('a_1-1_all', problems[0])
        self.assertEqual(self.listed(), ['b', '1-1'])
        self.runner.built.clear()
        self.assertEqual(self.run_once(), [])
        self.assertEqual(self.runner.built, [])
        (self.origin / 'packages' / 'a' / 'postinst').write_text('#!/bin/sh\n')
        self.commit('fix a')
        self.runner.fail.clear()
        self.assertEqual(self.run_once(), [])
        self.assertEqual(self.runner.built, ['a_1-1_all'])
        self.assertEqual(self.listed(), ['a', '1-1', 'b', '1-1'])
        self.assertIsNone(self.site.failure('a_1-1_all'))

    def test_an_engine_failure_is_not_held_against_the_recipe(self):
        self.runner.engine_down = True
        problems = self.run_once()
        self.assertEqual(len(problems), 2)
        self.assertIn('tried again', problems[0])
        self.assertEqual(len(self.runner.built), 1, 'the run stops when the engine is down')
        self.assertIsNone(self.site.failure(self.runner.built[0]))
        self.runner.engine_down = False
        self.runner.built.clear()
        self.assertEqual(self.run_once(), [])
        self.assertEqual(sorted(self.runner.built), ['a_1-1_all', 'b_1-1_all'])

    def test_a_failing_container_command_is_an_engine_error(self):
        saved = builder.ENGINE
        builder.ENGINE = 'false'
        self.addCleanup(setattr, builder, 'ENGINE', saved)
        runner = builder.DockerRunner()
        runner.tag = 'image'
        with tempfile.TemporaryDirectory() as out:
            with self.assertRaises(builder.EngineError):
                runner.run([], 'true', '/work/out', Path(out) / 'x', Path(out) / 'log', 'bridge', 5)

    def test_leftover_build_containers_are_found_by_label_and_removed(self):
        with tempfile.TemporaryDirectory() as root:
            calls = Path(root) / 'calls'
            engine = Path(root) / 'engine'
            engine.write_text('\n'.join(['#!/bin/sh', f'echo "$@" >> {calls}',
                                         '[ "$1" = ps ] && echo abc123 && echo def456', 'exit 0', '']))
            engine.chmod(0o755)
            saved = builder.ENGINE
            builder.ENGINE = str(engine)
            self.addCleanup(setattr, builder, 'ENGINE', saved)
            builder.DockerRunner.remove_leftovers()
            lines = calls.read_text().splitlines()
            self.assertEqual(lines[0], 'ps --all --quiet --filter label=openbread-builder=build')
            self.assertEqual(lines[1], 'rm --force --volumes abc123 def456')

    def test_a_change_elsewhere_does_not_retry_a_failed_recipe(self):
        self.runner.fail.add('a')
        self.run_once()
        self.recipe('c', '1-1')
        self.commit('add c')
        self.runner.built.clear()
        self.run_once()
        self.assertEqual(self.runner.built, ['c_1-1_all'])

    def test_a_build_that_makes_the_wrong_package_is_refused(self):
        self.runner.wrong_name.add('a')
        problems = self.run_once()
        self.assertIn('a_1-1_all', problems[0])
        self.assertFalse((self.site.pool / 'other_1_all.ipk').exists())
        self.assertFalse((self.site.pool / 'a_1-1_all.ipk').exists())

    def test_a_changed_targets_file_rebuilds_the_feeds_but_no_packages(self):
        self.run_once()
        first = self.live()
        self.runner.built.clear()
        (self.origin / 'targets.json').write_text('{"schema": 2}')
        self.commit('targets')
        self.assertEqual(self.run_once(), [])
        self.assertEqual(self.runner.built, [])
        self.assertNotEqual(self.live(), first)

    def test_a_new_builder_image_rebuilds_the_feeds_but_no_packages(self):
        self.run_once()
        first = self.live()
        self.runner.built.clear()
        self.runner.tag = 'image-2'
        self.assertEqual(self.run_once(), [])
        self.assertEqual(self.runner.built, [])
        self.assertNotEqual(self.live(), first)

    def test_a_failed_feed_keeps_the_live_feeds_and_retries(self):
        self.run_once()
        first = self.live()
        self.recipe('c', '1-1')
        self.commit('add c')
        self.runner.feed_fails = True
        problems = self.run_once()
        self.assertIn('stay', problems[0])
        self.assertEqual(self.live(), first)
        self.runner.feed_fails = False
        self.assertEqual(self.run_once(), [])
        self.assertEqual(self.listed(), ['a', '1-1', 'b', '1-1', 'c', '1-1'])

    def test_generations_are_pruned_but_never_current_or_previous(self):
        for n in range(5):
            self.recipe(f'p{n}', '1-1')
            self.commit(f'add p{n}')
            self.run_once()
        kept = [d.name for d in self.site.generations.iterdir()]
        self.assertEqual(len(kept), 3)
        self.assertIn(self.live().name, kept)
        self.assertIn((self.site.web / 'previous').resolve().name, kept)

    def test_a_second_run_at_the_same_time_is_refused(self):
        with self.site.locked():
            with self.assertRaises(SystemExit):
                with builder.Site(self.site.home, 3).locked():
                    pass


class LoopTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.site = builder.Site(Path(self.temp.name) / 'home', keep=3)
        self.now = builder.datetime.now(builder.timezone.utc)

    def later(self, seconds):
        return self.now + builder.timedelta(seconds=seconds)

    def test_no_status_means_no_run_has_started(self):
        alive, why = builder.health(self.site, 300, self.now)
        self.assertFalse(alive)
        self.assertIn('no run has started', why)

    def test_a_recent_idle_builder_is_alive_even_if_builds_failed(self):
        self.site.write_status('idle', problems=3)
        self.assertTrue(builder.health(self.site, 300, self.later(400))[0])

    def test_an_idle_builder_that_has_gone_quiet_is_not_alive(self):
        self.site.write_status('idle')
        alive, why = builder.health(self.site, 300, self.later(3 * 300 + 121))
        self.assertFalse(alive)
        self.assertIn('last run ended', why)

    def test_a_long_run_is_alive_until_it_is_stuck(self):
        self.site.write_status('running')
        self.assertTrue(builder.health(self.site, 300, self.later(3 * 3600))[0])
        self.assertFalse(builder.health(self.site, 300, self.later(builder.MAX_RUN + 1))[0])

    def test_the_status_file_is_replaced_not_appended(self):
        self.site.write_status('running')
        self.site.write_status('idle', 2)
        self.assertEqual(self.site.status()['state'], 'idle')
        self.assertEqual(self.site.status()['problems'], 2)
        self.assertEqual([p.name for p in self.site.home.glob('.status-*')], [])

    def test_the_loop_sleeps_between_rounds_and_survives_a_failing_round(self):
        calls, sleeps = [], []

        def step():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError('git fetch failed')
            if len(calls) == 2:
                raise SystemExit('Another run is still going')

        builder.schedule(step, 300, sleep=sleeps.append, rounds=3)
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleeps, [300, 300])


class ExtractTest(unittest.TestCase):
    def tar(self, add):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode='w') as tar:
            add(tar)
        return buffer.getvalue()

    def file(self, name, data=b'x'):
        def add(tar):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        return add

    def test_unpacks_files_and_directories(self):
        with tempfile.TemporaryDirectory() as out:
            builder.extract(self.tar(self.file('all/p.ipk')), out)
            self.assertEqual((Path(out) / 'all' / 'p.ipk').read_bytes(), b'x')

    def test_refuses_path_traversal(self):
        with tempfile.TemporaryDirectory() as out:
            with self.assertRaisesRegex(ValueError, 'Unsafe path'):
                builder.extract(self.tar(self.file('../escape')), out)

    def test_refuses_symlinks(self):
        def add(tar):
            info = tarfile.TarInfo('link')
            info.type = tarfile.SYMTYPE
            info.linkname = '/etc/passwd'
            tar.addfile(info)
        with tempfile.TemporaryDirectory() as out:
            with self.assertRaisesRegex(ValueError, 'Only files and directories'):
                builder.extract(self.tar(add), out)

    def test_tar_of_leaves_out_build_products_and_links(self):
        with tempfile.TemporaryDirectory() as root:
            packages = Path(root) / 'packages'
            recipe = packages / 'r'
            (recipe / 'dist').mkdir(parents=True)
            (recipe / '.breadpkg' / 'src').mkdir(parents=True)
            (recipe / 'dist' / 'old.ipk').write_text('x')
            (recipe / '.breadpkg' / 'src' / 'big').write_text('x')
            (recipe / 'package.yaml').write_text('p')
            (recipe / 'link').symlink_to('/etc/passwd')
            data = builder.tar_of([('packages', packages), ('targets.json', b'{}')])
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                names = sorted(m.name for m in tar.getmembers())
                self.assertEqual(names, ['packages', 'packages/r', 'packages/r/package.yaml', 'targets.json'])
                self.assertTrue(all(m.uid == 1000 for m in tar.getmembers()))


if __name__ == '__main__':
    unittest.main()
