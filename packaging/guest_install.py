"""Entry point of the signed installer recipe. Runs in a fresh private work directory."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import tarfile
import zipfile

import assemble
import disks
import languages

ALPINE = 'https://dl-cdn.alpinelinux.org/alpine/v3.23/main/'
RELEASE = 'https://github.com/{}/releases/download/{}/{}'
CACHE = Path('.build')
STAGE = Path('stage')


def download(item):
    name, digest, url = item
    if not url:
        project, version = (('context-dot-dev/blood-browser', languages.BROWSER)
                            if languages.owner(name) == 'browser' else ('anomalyco/blood', 'v0.0.23'))
        url = RELEASE.format(project, version, name)
    path = CACHE / name
    subprocess.run(['/usr/bin/curl', '-q', '-fsSL', '--proto', '=https', '--proto-redir', '=https',
                    '--max-filesize', str(512 << 20), '--retry', '2', '--max-time', '600',
                    '-o', path, url], check=True)
    languages.verify(path, digest)


def inputs(arch, boot, packs):
    linux = arch == 'amd64'
    lock = Path('images/x86.sha256' if linux else 'images/assets.sha256')
    hashes = {name: sha for sha, name in map(str.split, lock.read_text().splitlines())}
    if boot:
        key = next(k for k in hashes if k.endswith('.pub'))
        yield key, hashes[key], 'https://alpinelinux.org/keys/' + key
        busy = 'busybox-static-1.37.0-r34.apk'
        if linux:
            kernel = 'vmlinux-6.18.65'
            base = 'https://s3.amazonaws.com/spec.ccfc.min/firecracker-ci/20261223-b7cee793f541-0/x86_64/'
            yield kernel, hashes[kernel], base + kernel
            yield 'busybox-x86_64.apk', hashes['busybox-x86_64.apk'], ALPINE + 'x86_64/' + busy
            fc = 'firecracker-v1.19.0-x86_64.tgz'
            yield fc, hashes[fc], RELEASE.format('firecracker-microvm/firecracker', 'v1.19.0', fc)
        else:
            for name in (busy, 'linux-virt-6.18.71-r0.apk'):
                yield name, hashes[name], ALPINE + 'aarch64/' + name
    if packs and not linux:
        url = RELEASE.format('plougher/squashfs-tools', '4.7.5', 'squashfs-tools-4.7.5.tar.gz')
        yield 'pack-tools.tgz', hashes['pack-tools.tgz'], url
    yield from (item for item in languages.packages(arch) if languages.owner(item[0]) in packs)


def writer(arch):
    if arch == 'amd64':
        return Path('/usr/bin/mksquashfs')
    # Only the unprivileged Mac installer builds a tool, from digest-pinned source.
    subprocess.run(['tar', '-xf', 'pack-tools.tgz'], cwd=CACHE, check=True)
    subprocess.run(['make', '-s', '-j4', '-C', disks.MKFS.parent, 'CPPFLAGS=-Dst_atim=st_atimespec',
                    'XZ_SUPPORT=0', 'LZO_SUPPORT=0', 'LZ4_SUPPORT=0', 'ZSTD_SUPPORT=0',
                    'XATTR_SUPPORT=0', 'XATTR_OS_SUPPORT=0', 'mksquashfs'], check=True)
    return disks.MKFS


def firecracker():
    with tarfile.open(CACHE / 'firecracker-v1.19.0-x86_64.tgz') as archive:
        for name in ('firecracker', 'jailer'):
            path = STAGE / name
            member = archive.getmember(f'release-v1.19.0-x86_64/{name}-v1.19.0-x86_64')
            if not member.isfile():
                raise ValueError('invalid Firecracker archive')
            path.write_bytes(archive.extractfile(member).read())
            path.chmod(0o555)


def main(arch, *selected):
    CACHE.mkdir()
    with zipfile.ZipFile(sys.argv[0]) as recipe:
        for name in ('images/init', 'images/assets.sha256', 'images/x86.sha256',
                     f'images/debian-{arch}.lock', 'examples/browser/offline.html'):
            path = Path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(recipe.read(name))
    boot = not (STAGE / 'Image').exists()
    packs = [p for p in selected if not (STAGE / (p + '.sqfs')).exists()]
    if packs and arch == 'amd64' and not all(Path('/usr/bin', tool).is_file() for tool in ('mksquashfs', 'ar')):
        sys.exit('Install squashfs-tools (4.6+) and binutils on the dedicated KVM host first.')
    print('  Downloading and verifying upstream dependencies…', file=sys.stderr, flush=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(download, inputs(arch, boot, packs)))
    if boot:
        assemble.boot(STAGE, arch)
        if arch == 'amd64':
            firecracker()
    if packs:
        mkfs = writer(arch)
        for pack in packs:
            print('  Building ' + pack + ' disk…', file=sys.stderr, flush=True)
            disks.build(STAGE, arch, pack, mkfs)


if __name__ == '__main__':
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f'Guest setup failed: {error}')
