"""Build-time only. No package manager, maintainer scripts or downloads in the VM."""
from concurrent.futures import ThreadPoolExecutor
import argparse
import hashlib
import io
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile
import tempfile
import zipfile

CACHE = Path('.build')
BLOOD = 'blood-0.0.23-linux-arm64.tar.gz'
BROWSER = 'v0.1.14'
NODE = 'node-v22.24.0-linux-arm64.tar.xz'


PACKS = ('base', 'blood', 'python', 'node', 'bash', 'browser')


def selection(value):
    names = set(value.split(','))
    if value == 'all':
        return PACKS
    if not names <= set(PACKS[1:]):
        raise ValueError('expected a comma-separated subset of ' + ','.join(PACKS[1:]))
    return tuple(k for k in PACKS if k == 'base' or k in names)


def owner(name):
    if name.startswith(('blood-browser-', 'bloodwright-')):
        return 'browser'
    if name.startswith('node-'):
        return 'node'
    if name.startswith(('libpython', 'python', 'libmpdec', 'libsqlite', 'libreadline', 'libuuid', 'libexpat', 'libssl')):
        return 'python'
    if name.startswith('bash_'):
        return 'bash'
    if name.startswith(('blood-', 'clang', 'libclang', 'libllvm', 'lld-', 'libz3', 'linux-libc-dev',
                        'libc6-dev', 'libgcc-14-dev', 'libedit', 'libbsd', 'libmd0', 'libicu', 'libxml')):
        return 'blood'
    return 'base'


def packages(arch='arm64'):
    if arch == 'amd64':
        yield 'blood-0.0.23-linux-x86_64.tar.gz', '22bc7b4896607dfc0d69dab91db54416b94367b81646e77d12054f682866ec9a', None
        yield 'blood-browser-linux-x64.gz', '415e7da0b603b87ada0b6d73ee000b3125f3924b2be27360ba12cc6a5bdd13cd', None
        wheel = 'bloodwright-0.7.0-py3-none-manylinux_2_36_x86_64.whl'
        yield wheel, 'dae3c4d1eb3c3550913ea09622a7b8c35807f8e24e4fce6ecc2a4c4e3d30ad7a', 'https://files.pythonhosted.org/packages/13/be/fe34a9ec8fa97dab695ea163476faf19fac3f97566885247d09b26eb642c/' + wheel
        node = 'node-v22.24.0-linux-x64.tar.xz'
        yield node, 'd97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2', 'https://nodejs.org/dist/v22.24.0/' + node
    else:
        yield 'blood-browser-linux-arm64.gz', 'f3b0df5dc4b78b1e15170cfdef8dfdad90ca0632b6ed51c59e82dc6a634d992d', None
        wheel = 'bloodwright-0.7.0-py3-none-manylinux_2_36_aarch64.whl'
        yield wheel, 'b2edd032273d4230af13f3df9f993655c84101e22a9ffa752417dc6463c788ae', 'https://files.pythonhosted.org/packages/84/31/88947f3ad983169c71f69d423cab2e9d9bcc187aee5381ff3148d285d08d/' + wheel
        yield BLOOD, 'd91624e00ac7560d213b17b6e0e44bd147710971a15a4fbd6985bf6efb506d7e', None
        yield NODE, '2c80687029b236cb3db838be270e061391b6cee0bf32ac9aa303a3f15c405152', 'https://nodejs.org/dist/v22.24.0/' + NODE
    for entry in Path(f'images/debian-{arch}.lock').read_text().splitlines():
        digest, path = entry.split()
        yield Path(path).name, digest, 'https://deb.debian.org/debian/' + path


def verify(path, digest):
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError(f'bad digest for {path}')


def fetch(item):
    name, digest, url = item
    target = CACHE / name
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=CACHE) as temp:
            file = Path(temp) / name
            if url:
                subprocess.run(['curl', '--proto', '=https', '-fsSL', '--retry', '2', '-o', file, url], check=True)
            elif owner(name) == 'browser':
                subprocess.run(['gh', 'release', 'download', BROWSER, '-R', 'context-dot-dev/blood-browser', '-p', name, '-D', temp], check=True)
            else:
                subprocess.run(['gh', 'release', 'download', 'v0.0.23', '-R', 'anomalyco/blood', '-p', name, '-D', temp], check=True)
            verify(file, digest)
            file.replace(target)
    verify(target, digest)
    return name


def include(fs, archive, prefixes, base=''):
    for item in archive:
        name = item.name.removeprefix('./')
        if not name.startswith(prefixes) or item.isdir():
            continue
        dest = PurePosixPath(base, name)
        if dest.is_absolute() or '..' in dest.parts:
            raise ValueError(name)
        for parent in reversed(dest.parents):
            if str(parent) != '.' and str(parent) not in fs.names:
                fs.add(str(parent), mode=0o40755)
        if item.issym():
            fs.add(str(dest), item.linkname.encode(), 0o120777)
        else:
            fs.add(str(dest), archive.extractfile(item).read(), 0o100755 if item.mode & 0o111 else 0o100644)


def install(fs, arch, selected):
    for name, digest, _ in packages(arch):
        if owner(name) not in selected:
            continue
        path = CACHE / name
        verify(path, digest)
        if name.startswith('bloodwright-'):
            # Only the native driver. The Python package in the same wheel is unused.
            with zipfile.ZipFile(path) as wheel:
                folder = 'linux-x64' if arch == 'amd64' else 'linux-arm64'
                fs.add('bin/bloodwright', wheel.read(f'bloodwright/_native/{folder}/bloodwright'))
                fs.add('bloodwright-LICENSE', wheel.read('bloodwright-0.7.0.dist-info/licenses/LICENSE'), 0o100644)
        elif owner(name) == 'browser':
            import gzip
            fs.add('bin/blood-browser', gzip.decompress(path.read_bytes()))
            fs.add('offline.html', Path('examples/browser/offline.html').read_bytes(), 0o100444)
        elif name.startswith('blood-'):
            with tarfile.open(path) as archive:
                include(fs, archive, ('blood', 'std-store/'), 'opt/blood')
        elif name.startswith('node-'):
            with tarfile.open(path) as archive:
                fs.add('bin/node', archive.extractfile(name.removesuffix('.tar.xz') + '/bin/node').read())
                fs.add('node-LICENSE', archive.extractfile(name.removesuffix('.tar.xz') + '/LICENSE').read(), 0o100644)
        else:
            reader = ['ar', 'p'] if sys.platform == 'linux' else ['tar', '-xOf']
            data = subprocess.check_output([*reader, path, 'data.tar.xz'])
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                include(fs, archive, ('usr/lib/', 'usr/lib64/', 'usr/bin/', 'usr/include/', 'usr/share/doc/', 'etc/python'))
    for cmd, target in {'blood': '/opt/blood/blood', 'python3': '/usr/bin/python3.13',
                        'bash': '/usr/bin/bash', 'clang': '/usr/bin/clang-19',
                        'ld': '/usr/bin/ld.lld-19', 'ld.lld': '/usr/bin/ld.lld-19'}.items():
        pack = {'python3': 'python', 'bash': 'bash'}.get(cmd, 'blood')
        if pack in selected:
            fs.add('bin/' + cmd, target.encode(), 0o120777)
    if 'base' in selected:
        # Without this, a server told to listen on "localhost" cannot start.
        if 'etc' not in fs.names:
            fs.add('etc', mode=0o40755)
        fs.add('etc/hosts', b'127.0.0.1 localhost\n', 0o100644)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--arch', choices=['arm64', 'amd64'], default='arm64')
    parser.add_argument('--packs', default='blood')
    opts = parser.parse_args()
    selected = selection(opts.packs)
    with ThreadPoolExecutor(max_workers=4) as pool:
        print('verified guest assets:', len(list(pool.map(fetch, (p for p in packages(opts.arch) if owner(p[0]) in selected)))))
