#!/usr/bin/env python3
"""Build the Openbread packages and serve the feeds from this machine (Linux).

It follows the main branch of the openbread repository. A package version that
is not in the pool yet is built in a throwaway container with nothing mounted
from the host, and its .ipk goes into the pool. When the pool, targets.json or
the builder image changed, breadpkg builds the per-target feeds from the pool in
a container, the result is checked, and one symlink switches to it.

Run it once, or with --every to keep looping. Nothing connects in from outside,
and it needs no credentials.

    HOME_DIR/
      repo/                       checkout of main
      pool/NAME_VERSION_ARCH.ipk  every version ever built, never rewritten
      failed/NAME_VERSION_ARCH.json  builds that failed, not retried until
                                  the recipe changes
      logs/                       one log per build
      status.json                 running or idle, and when, for the healthcheck
      web/                        what the web server serves
        archive/NAME_VERSION_ARCH.ipk  every pooled version, served when the
                                  live feeds no longer have it
        generations/g-.../        one feeds tree per rebuild
        current -> generations/...
        previous -> generations/...
        state.json                what the live generation was built from
"""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import gzip
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid

HERE = Path(__file__).resolve().parent
REPO_URL = 'https://github.com/LibreBraille/openbread.git'
LABEL = 'openbread-builder=build'  # marks the build containers, so leftovers can be found
ENGINE = 'docker'  # the container command, set by --engine: docker or podman
BREADPKG_URL = 'https://github.com/LibreBraille/breadpkg.git'
IMAGE = 'openbread-builder'
BUILD_SECONDS = 3600
FEED_SECONDS = 900
EVERY = 300  # seconds between runs when it loops
MAX_RUN = 4 * 3600  # a run that has gone on this long is stuck
MAX_OUTPUT = 512 * 1024 * 1024


def load_plan():
    for path in (HERE / 'plan.py', HERE.parent / 'ci' / 'plan.py'):
        if path.is_file():
            spec = importlib.util.spec_from_file_location('plan', path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise FileNotFoundError('plan.py is not next to builder.py or in ../ci')


def log(message):
    print(message, flush=True)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def git(*args, cwd=None):
    result = subprocess.run(['git', *args], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'})
    if result.returncode:
        raise RuntimeError(f'git {" ".join(args)} failed: {result.stdout.strip()}')
    return result.stdout.strip()


class Source:
    """The recipes: a checkout that follows a branch."""

    def __init__(self, directory, url, branch):
        self.directory, self.url, self.branch = Path(directory), url, branch

    def sync(self):
        if not (self.directory / '.git').is_dir():
            git('clone', '--quiet', '--no-tags', '--branch', self.branch, self.url, str(self.directory))
        else:
            git('fetch', '--quiet', '--no-tags', 'origin', self.branch, cwd=self.directory)
            git('reset', '--quiet', '--hard', 'FETCH_HEAD', cwd=self.directory)
        git('clean', '--quiet', '-fdx', cwd=self.directory)
        return git('rev-parse', 'HEAD', cwd=self.directory)

    @property
    def packages(self):
        return self.directory / 'packages'

    def recipe_hash(self, directory):
        return git('rev-parse', f'HEAD:packages/{directory}', cwd=self.directory)

    def targets(self):
        return (self.directory / 'targets.json').read_bytes()


def tar_of(entries):
    """A tar stream of (name, path-or-bytes) entries owned by the build user."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w') as tar:
        for name, content in entries:
            if isinstance(content, Path) and content.is_dir():
                for path in sorted(content.rglob('*')):
                    relative = path.relative_to(content)
                    if {'dist', '.breadpkg', '.git'} & set(relative.parts):
                        continue
                    add(tar, f'{name}/{relative.as_posix()}', path)
                add(tar, name, content)
            else:
                add(tar, name, content)
    return buffer.getvalue()


def add(tar, name, content):
    if isinstance(content, Path):
        info = tar.gettarinfo(str(content), name)
        if not (info.isreg() or info.isdir()):
            return
        info.uid = info.gid = 1000
        info.uname = info.gname = 'build'
        if info.isreg():
            with content.open('rb') as data:
                tar.addfile(info, data)
        else:
            tar.addfile(info)
        return
    info = tarfile.TarInfo(name)
    info.size = len(content)
    info.mode = 0o644
    info.uid = info.gid = 1000
    info.uname = info.gname = 'build'
    tar.addfile(info, io.BytesIO(content))


def extract(stream, destination):
    """Unpack a tar from a container, refusing anything but plain files and directories."""
    total = 0
    destination = Path(destination)
    with tarfile.open(fileobj=io.BytesIO(stream), mode='r') as tar:
        members = tar.getmembers()
        for member in members:
            parts = Path(member.name).parts
            if Path(member.name).is_absolute() or '..' in parts:
                raise ValueError(f'Unsafe path in the output: {member.name}')
            if not (member.isreg() or member.isdir()):
                raise ValueError(f'Only files and directories are allowed in the output: {member.name}')
            total += member.size
        if total > MAX_OUTPUT:
            raise ValueError('The output is larger than allowed')
        for member in members:
            target = destination / member.name
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as source, open(target, 'wb') as out:
                shutil.copyfileobj(source, out)
    for path in [destination, *destination.rglob('*')]:
        path.chmod(0o755 if path.is_dir() else 0o644)


class BuildFailed(Exception):
    """The build ran and failed. It is not tried again until the recipe changes."""


class EngineError(Exception):
    """The container engine failed or the container was stopped from outside, for
    example by a Docker restart. It says nothing about the recipe, so the build is
    tried again on the next run."""


class DockerRunner:
    """Runs breadpkg in throwaway containers: no mounts, no Docker socket, no
    capabilities, an unprivileged user, and a cap on CPU, memory and processes."""

    def __init__(self, cpus='2', memory='8g'):
        self.cpus, self.memory = cpus, memory
        self.tag = None

    def ensure_image(self, dockerfile, key, fetch_breadpkg):
        """Build the builder image unless this exact one exists.

        key says which breadpkg went into it, and fetch_breadpkg(directory)
        puts those sources in a directory, so they are only fetched when the
        image has to be built.
        """
        listing = dockerfile.parent / 'listing.py'
        rust = dockerfile.parent / 'install-rust-toolchain.sh'
        self.tag = (f'{IMAGE}:'
                    f'{sha256(dockerfile.read_bytes() + listing.read_bytes() + rust.read_bytes() + key.encode())[:12]}')
        if subprocess.run([ENGINE, 'image', 'inspect', self.tag], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0:
            return self.tag
        log(f'Building {self.tag}')
        with tempfile.TemporaryDirectory() as context:
            shutil.copy(dockerfile, Path(context) / 'Dockerfile')
            shutil.copy(listing, Path(context) / 'listing.py')
            shutil.copy(rust, Path(context) / 'install-rust-toolchain.sh')
            fetch_breadpkg(Path(context) / 'breadpkg-src')
            result = subprocess.run([ENGINE, 'build', '--quiet', '--tag', self.tag, context],
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if result.returncode:
            raise RuntimeError(f'{ENGINE} build failed: {result.stdout.strip()[-2000:]}')
        old = subprocess.run([ENGINE, 'image', 'ls', '--format', '{{.Repository}}:{{.Tag}}', IMAGE],
                             stdout=subprocess.PIPE, text=True).stdout.split()
        for image in old:
            if image != self.tag:
                subprocess.run([ENGINE, 'rmi', image], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return self.tag

    @staticmethod
    def remove_leftovers():
        """Remove build containers an earlier run left behind, for example when Docker
        restarted under it. Only the ones this builder labelled, never other containers."""
        found = subprocess.run([ENGINE, 'ps', '--all', '--quiet', '--filter', f'label={LABEL}'],
                               capture_output=True, text=True, check=True).stdout.split()
        if found:
            subprocess.run([ENGINE, 'rm', '--force', '--volumes', *found], stdout=subprocess.DEVNULL, check=True)
            log(f'Removed {len(found)} leftover build container(s)')

    def run(self, files, script, output, destination, log_path, network, seconds):
        name = f'openbread-{uuid.uuid4().hex[:12]}'
        try:
            self.run_in(name, files, script, output, destination, log_path, network, seconds)
        except subprocess.CalledProcessError as error:
            raise EngineError(f'{ENGINE} {error.cmd[1]} failed with status {error.returncode}')

    def run_in(self, name, files, script, output, destination, log_path, network, seconds):
        subprocess.run(
            [ENGINE, 'create', '--name', name, '--label', LABEL, '--network', network, '--cpus', self.cpus,
             '--memory', self.memory, '--memory-swap', self.memory, '--pids-limit', '2048',
             '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--user', '1000:1000',
             self.tag, 'sh', '-ceu', script],
            check=True, stdout=subprocess.DEVNULL)
        try:
            subprocess.run([ENGINE, 'cp', '-', f'{name}:/work'], input=tar_of(files), check=True)
            with open(log_path, 'wb') as out:
                try:
                    started = subprocess.run([ENGINE, 'start', '-a', name], stdout=out, stderr=subprocess.STDOUT,
                                             timeout=seconds)
                except subprocess.TimeoutExpired:
                    subprocess.run([ENGINE, 'kill', name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    raise BuildFailed(f'timed out after {seconds} seconds')
            if started.returncode in (137, 143) and not self.out_of_memory(name):
                raise EngineError(f'the container was stopped from outside with status {started.returncode}')
            if started.returncode:
                raise BuildFailed(f'exited with status {started.returncode}')
            data = subprocess.run([ENGINE, 'cp', f'{name}:{output}/.', '-'], check=True,
                                  stdout=subprocess.PIPE).stdout
            extract(data, destination)
        finally:
            subprocess.run([ENGINE, 'rm', '--force', '--volumes', name], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)

    @staticmethod
    def out_of_memory(name):
        result = subprocess.run([ENGINE, 'inspect', '--format', '{{.State.OOMKilled}}', name],
                                capture_output=True, text=True)
        return result.stdout.strip() != 'false'

    def build(self, repo, item, destination, log_path):
        script = ('export BREADPKG_TARGETS=/work/targets.json; '
                  f'breadpkg build packages/{item["dir"]}; mkdir -p /work/out; '
                  f'cp packages/{item["dir"]}/dist/*.ipk packages/{item["dir"]}/dist/*.build.json /work/out/')
        # All the recipes go in, because some recipes' tests run their siblings' scripts.
        files = [('packages', Path(repo) / 'packages'), ('targets.json', Path(repo) / 'targets.json')]
        self.run(files, script, '/work/out', destination, log_path, 'bridge', BUILD_SECONDS)

    def feed(self, ipks, targets, destination, log_path):
        script = ('breadpkg feed -targets /work/targets.json -o /work/tree -newest /work/pool/*.ipk && '
                  'openbread-listing /work/tree')
        files = [('targets.json', targets)] + [(f'pool/{p.name}', p) for p in ipks]
        self.run(files, script, '/work/tree', destination, log_path, 'none', FEED_SECONDS)


def check_feeds(root):
    """Refuse a tree that opkg would not be able to use."""
    if not (root / 'index.json').is_file():
        raise ValueError('No index.json in the feeds')
    feeds = [d for d in root.iterdir() if d.is_dir()]
    if not any(d.name == 'all' for d in feeds):
        raise ValueError('No all feed')
    for feed in feeds:
        packages = feed / 'Packages'
        if not packages.is_file() or not (feed / 'Packages.gz').is_file():
            raise ValueError(f'{feed.name} has no Packages index')
        if gzip.decompress((feed / 'Packages.gz').read_bytes()) != packages.read_bytes():
            raise ValueError(f'{feed.name}: Packages.gz does not match Packages')
        for stanza in packages.read_text().split('\n\n'):
            fields = dict(line.split(': ', 1) for line in stanza.splitlines() if ': ' in line)
            if 'Filename' not in fields:
                continue
            package = feed / fields['Filename']
            if not package.is_file():
                raise ValueError(f'{feed.name}: {fields["Filename"]} is listed but missing')
            digest = fields.get('SHA256sum')
            if digest and sha256(package.read_bytes()) != digest:
                raise ValueError(f'{feed.name}: {fields["Filename"]} does not match its checksum')


class Site:
    def __init__(self, home, keep):
        self.home = Path(home).resolve()
        self.pool = self.home / 'pool'
        self.failed = self.home / 'failed'
        self.logs = self.home / 'logs'
        self.web = self.home / 'web'
        self.generations = self.web / 'generations'
        self.archive = self.web / 'archive'
        self.keep = max(2, keep)
        for directory in (self.pool, self.failed, self.logs, self.generations, self.archive,
                          self.web / 'sources'):
            directory.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def locked(self):
        with (self.home / '.builder.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit('Another run is still going')
            yield

    def pooled(self):
        return sorted(self.pool.glob('*.ipk'))

    def state(self):
        try:
            return json.loads((self.web / 'state.json').read_text())
        except (OSError, ValueError):
            return {}

    def save_state(self, state):
        temporary = self.web / f'.state-{uuid.uuid4().hex}'
        temporary.write_text(json.dumps(state, indent=2) + '\n')
        os.replace(temporary, self.web / 'state.json')

    def write_status(self, state, problems=0):
        """Say whether a run is going or the builder is idle, for the healthcheck."""
        temporary = self.home / f'.status-{uuid.uuid4().hex}'
        temporary.write_text(json.dumps({'state': state, 'problems': problems,
                                         'time': datetime.now(timezone.utc).isoformat()}) + '\n')
        os.replace(temporary, self.home / 'status.json')

    def status(self):
        try:
            return json.loads((self.home / 'status.json').read_text())
        except (OSError, ValueError):
            return {}

    def pointer(self, name):
        path = self.web / name
        if not path.is_symlink():
            return None
        target = path.resolve()
        return target if target.parent == self.generations.resolve() and target.is_dir() else None

    def point(self, name, generation):
        temporary = self.web / f'.{name}-{uuid.uuid4().hex}'
        try:
            temporary.symlink_to(Path('generations') / generation.name)
            os.replace(temporary, self.web / name)
        finally:
            temporary.unlink(missing_ok=True)

    def activate(self, generation):
        old = self.pointer('current')
        if old and old != generation:
            self.point('previous', old)
        self.point('current', generation)

    def prune(self):
        live = {self.pointer('current'), self.pointer('previous')} - {None}
        others = sorted((d for d in self.generations.iterdir() if d.is_dir() and d not in live),
                        key=lambda d: d.stat().st_mtime, reverse=True)
        for old in others[max(0, self.keep - len(live)):]:
            shutil.rmtree(old)
            log(f'Removed {old.name}')

    def update_archive(self):
        """Link every pooled package into web/archive, so a version keeps its
        download URL after a newer one replaces it in the feeds. Anything else
        in the archive is removed."""
        wanted = {p.name: p for p in self.pooled()}
        for path in self.archive.iterdir():
            if path.name not in wanted or path.is_symlink() or not path.is_file():
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                log(f'Removed {path.name} from the archive')
        for name, package in wanted.items():
            target = self.archive / name
            if target.exists():
                continue
            temporary = self.archive / f'.{name}-{uuid.uuid4().hex}'
            try:
                os.link(package, temporary)
            except OSError:
                shutil.copyfile(package, temporary)
            os.replace(temporary, target)

    def failure(self, tag):
        try:
            return json.loads((self.failed / f'{tag}.json').read_text())
        except (OSError, ValueError):
            return None

    def record_failure(self, tag, recipe, reason):
        (self.failed / f'{tag}.json').write_text(json.dumps({
            'recipe': recipe, 'reason': reason, 'time': datetime.now(timezone.utc).isoformat()}, indent=2) + '\n')

    def clear_failure(self, tag):
        (self.failed / f'{tag}.json').unlink(missing_ok=True)


def build_package(site, source, runner, item):
    """Build one package and add it to the pool. Raises BuildFailed."""
    tag = item['tag']
    with tempfile.TemporaryDirectory(dir=site.home) as staging:
        output = Path(staging) / 'out'
        runner.build(source.directory, item, output, site.logs / f'{tag}.log')
        built = sorted(p.name for p in output.iterdir())
        if built != [f'{tag}.build.json', f'{tag}.ipk']:
            raise BuildFailed(f'built {built}, not {tag}')
        shutil.copy(output / f'{tag}.build.json', site.pool / f'{tag}.build.json')
        os.replace(output / f'{tag}.ipk', site.pool / f'{tag}.ipk')


def fingerprint(site, targets, image):
    """What the feeds are made from: targets.json, the pool, and the builder image,
    which holds breadpkg and the listing pages."""
    names = '\n'.join(p.name for p in site.pooled())
    return sha256(f'{sha256(targets)}\n{image}\n{names}'.encode())


def rebuild(site, runner, targets):
    """Build the feeds from the pool and switch to them."""
    with tempfile.TemporaryDirectory(dir=site.web) as staging:
        tree = Path(staging) / 'tree'
        try:
            runner.feed(site.pooled(), targets, tree, site.logs / 'feed.log')
        except (BuildFailed, EngineError) as error:
            raise RuntimeError(f'breadpkg feed {error}; see logs/feed.log')
        check_feeds(tree)
        generation = site.generations / f'g-{datetime.now(timezone.utc):%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}'
        os.replace(tree, generation)
    site.activate(generation)
    site.prune()
    return generation


def run(site, source, runner, plan):
    problems = []
    head = source.sync()
    pooled = {p.stem for p in site.pooled()}
    build, plan_problems = plan.plan(source.packages, pooled, set())
    problems += plan_problems
    for item in build:
        tag, recipe = item['tag'], source.recipe_hash(item['dir'])
        earlier = site.failure(tag)
        if earlier and earlier['recipe'] == recipe:
            continue
        log(f'Building {tag}')
        try:
            build_package(site, source, runner, item)
        except EngineError as error:
            problems.append(f'{tag}: {error}; it will be tried again on the next run')
            break
        except Exception as error:
            site.record_failure(tag, recipe, str(error))
            problems.append(f'{tag}: {error}; see logs/{tag}.log')
        else:
            site.clear_failure(tag)
            log(f'Built {tag}')
    try:
        site.update_archive()
    except OSError as error:
        problems.append(f'The archive of older versions was not updated: {error}')
    targets = source.targets()
    wanted = fingerprint(site, targets, runner.tag)
    if not site.pooled():
        problems.append('The pool is empty')
    elif site.state().get('inputs') != wanted or not site.pointer('current'):
        try:
            generation = rebuild(site, runner, targets)
        except Exception as error:
            problems.append(f'The feeds were not rebuilt, so the live ones stay: {error}')
        else:
            site.save_state({'inputs': wanted, 'generation': generation.name, 'commit': head,
                             'packages': [p.stem for p in site.pooled()]})
            log(f'{generation.name} is live with {len(site.pooled())} packages in the pool')
    else:
        log(f'Nothing new at {head[:7]}')
    return problems


def breadpkg_input(args, repo):
    """A key for the builder image and a function that fetches the breadpkg sources it is built from.

    The sources are a local directory (for testing), or the commit pinned in
    breadpkg.rev.
    """
    if args.breadpkg_src:
        src = Path(args.breadpkg_src)
        newest = max((p.stat().st_mtime_ns for p in (src / 'src').glob('*.go')), default=0)

        def fetch(destination):
            shutil.copytree(src, destination, ignore=shutil.ignore_patterns('.git'))
        return f'local:{src.resolve()}:{newest}', fetch
    rev = args.breadpkg_rev or (Path(repo) / 'breadpkg.rev').read_text().split()[0]

    def fetch(destination):
        git('clone', '--quiet', '--no-tags', args.breadpkg_url, str(destination))
        git('checkout', '--quiet', rev, cwd=destination)
        shutil.rmtree(destination / '.git')
    return f'git:{args.breadpkg_url}:{rev}', fetch


def health(site, every, now=None):
    """Whether the loop is alive, and why. A package that fails to build does not count,
    only a loop that has stopped or a run that is stuck."""
    now = now or datetime.now(timezone.utc)
    try:
        age = int((now - datetime.fromisoformat(site.status()['time'])).total_seconds())
    except (KeyError, ValueError):
        return False, 'no run has started'
    if site.status().get('state') == 'running':
        return age < MAX_RUN, f'a run started {age} seconds ago'
    return age < 3 * every + 120, f'the last run ended {age} seconds ago'


def schedule(step, every, sleep=time.sleep, rounds=None):
    """Call step() every `every` seconds. One round failing, or finding another run still
    going, is reported and does not stop the loop."""
    done = 0
    while rounds is None or done < rounds:
        try:
            step()
        except (Exception, SystemExit) as error:
            print(f'builder: {error}', file=sys.stderr, flush=True)
        done += 1
        if rounds is None or done < rounds:
            sleep(every)


def once(args, home):
    """One run: follow the repository, build what is new, rebuild the feeds. Returns the problems."""
    site = Site(home, args.keep)
    with site.locked():
        site.write_status('running')
        problems = None
        try:
            source = Source(home / 'repo', args.repo, args.branch)
            source.sync()
            runner = DockerRunner(args.cpus, args.memory)
            key, fetch = breadpkg_input(args, source.directory)
            runner.remove_leftovers()
            runner.ensure_image(HERE / 'build.Dockerfile', key, fetch)
            problems = run(site, source, runner, load_plan())
        finally:
            site.write_status('idle', len(problems) if problems is not None else 1)
    for problem in problems:
        print(f'builder: {problem}', file=sys.stderr, flush=True)
    return 1 if problems else 0


def main(argv=None):
    global ENGINE
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--home', required=True, help='directory for the checkout, pool, logs and web root')
    parser.add_argument('--repo', default=REPO_URL)
    parser.add_argument('--branch', default='main')
    parser.add_argument('--breadpkg-url', default=BREADPKG_URL)
    parser.add_argument('--breadpkg-rev', help='default: the commit in breadpkg.rev')
    parser.add_argument('--breadpkg-src', help='build the image from this breadpkg checkout instead (for testing)')
    parser.add_argument('--cpus', default='2')
    parser.add_argument('--memory', default='8g')
    parser.add_argument('--keep', type=int, default=5, help='generations to keep, current and previous included')
    parser.add_argument('--engine', default=ENGINE, choices=('docker', 'podman'), help='container command to build with')
    parser.add_argument('--every', type=int, metavar='SECONDS', help='keep running, and run again every SECONDS')
    parser.add_argument('--check', action='store_true', help='exit 0 if a looping builder is alive (for a healthcheck)')
    args = parser.parse_args(argv)
    ENGINE = args.engine
    home = Path(args.home)
    home.mkdir(parents=True, exist_ok=True)
    if args.check:
        alive, why = health(Site(home, args.keep), args.every or EVERY)
        print(why)
        return 0 if alive else 1
    if args.every:
        schedule(lambda: once(args, home), args.every)
        return 0
    return once(args, home)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        print(f'builder: {error}', file=sys.stderr)
        sys.exit(1)
