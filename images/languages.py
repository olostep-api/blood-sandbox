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

CACHE = Path('.build')
BLOOD = 'blood-0.0.23-linux-arm64.tar.gz'
BROWSER = 'v0.1.14'
NODE = 'node-v22.24.0-linux-arm64.tar.xz'


PACKS = ('base', 'blood', 'python', 'node', 'bash', 'browser', 'pdf')
# Not in the installer yet: only a source build that names it gets it.
PREVIEW = ('pdf',)
MODEL = 'https://raw.githubusercontent.com/kishorek/hemoglyph/085bbb85f73d891a2750de787de3dccb599e2405/models/'


def selection(value):
    if value in ('all', 'all,pdf'):
        return tuple(k for k in PACKS if k not in PREVIEW or value != 'all')
    names = set(value.split(','))
    if not names <= set(PACKS[1:]):
        raise ValueError('expected a comma-separated subset of ' + ','.join(PACKS[1:]))
    return tuple(k for k in PACKS if k == 'base' or k in names)


def owner(name):
    if name.startswith('blood-pdf-'):
        return 'pdf'
    if name.startswith('blood-browser-'):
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
        node = 'node-v22.24.0-linux-x64.tar.xz'
        yield node, 'd97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2', 'https://nodejs.org/dist/v22.24.0/' + node
    else:
        yield 'blood-browser-linux-arm64.gz', 'f3b0df5dc4b78b1e15170cfdef8dfdad90ca0632b6ed51c59e82dc6a634d992d', None
        yield BLOOD, 'd91624e00ac7560d213b17b6e0e44bd147710971a15a4fbd6985bf6efb506d7e', None
        yield NODE, '2c80687029b236cb3db838be270e061391b6cee0bf32ac9aa303a3f15c405152', 'https://nodejs.org/dist/v22.24.0/' + NODE
    yield 'blood-pdf-en.onnx', 'c3461add59bb4323ecba96a492ab75e06dda42467c9e3d0c18db5d1d21924be8', MODEL + 'en.onnx'
    yield 'blood-pdf-en.chars.txt', 'e025a66d31f327ba0c232e03f407ae8d105e1e709e7ccb3f408aa778c24e70d6', MODEL + 'en.chars.txt'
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
    if 'pdf' in selected:
        # Built from reader/ in this repository, like the guest agent.
        fs.add('bin/blood-pdf', (CACHE / ('linux' if arch == 'amd64' else '') / 'blood-pdf').read_bytes())
        fs.add('pdf', mode=0o40755)
    for name, digest, _ in packages(arch):
        if owner(name) not in selected:
            continue
        path = CACHE / name
        verify(path, digest)
        if owner(name) == 'pdf':
            fs.add('pdf/' + name.removeprefix('blood-pdf-'), path.read_bytes(), 0o100444)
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


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--arch', choices=['arm64', 'amd64'], default='arm64')
    parser.add_argument('--packs', default='blood')
    opts = parser.parse_args()
    selected = selection(opts.packs)
    with ThreadPoolExecutor(max_workers=4) as pool:
        print('verified guest assets:', len(list(pool.map(fetch, (p for p in packages(opts.arch) if owner(p[0]) in selected)))))
