"""Build a deterministic newc initramfs without mounting or extracting as root."""
import argparse
import gzip
import hashlib
import io
from pathlib import Path
import struct
import subprocess
import tarfile
import tempfile
import zlib

import disks
import languages

OUT = Path('.build')
KEY = OUT / 'alpine-devel@lists.alpinelinux.org-616ae350.rsa.pub'
MODULES = ('rng-core', 'virtio-rng', 'vsock', 'vmw_vsock_virtio_transport_common',
           'vmw_vsock_virtio_transport', 'virtio_blk', 'squashfs', 'overlay')


def member(blob, name):
    with tarfile.open(fileobj=io.BytesIO(blob), mode='r:*') as archive:
        return archive.extractfile(name).read()


def split_gzip(blob):
    inflater = zlib.decompressobj(31)
    raw = inflater.decompress(blob)
    if not inflater.eof:
        raise ValueError('truncated gzip member')
    return raw, inflater.unused_data


def apk(filename, key=KEY):
    # APK v2 signs the compressed control member; it authenticates the data member.
    signatures, rest = split_gzip((OUT / filename).read_bytes())
    control, data = split_gzip(rest)
    with tempfile.NamedTemporaryFile(dir=OUT) as signature:
        signature.write(member(signatures, '.SIGN.RSA.' + key.name))
        signature.flush()
        subprocess.run(['openssl', 'dgst', '-sha1', '-verify', key, '-signature', signature.name],
                       input=rest[:-len(data)], check=True, stdout=subprocess.DEVNULL)
    expected = b'datahash = ' + hashlib.sha256(data).hexdigest().encode()
    if expected not in member(control, '.PKGINFO').splitlines():
        raise ValueError('package data digest mismatch')
    return tarfile.open(fileobj=io.BytesIO(data), mode='r:gz')


class Archive:
    def __init__(self):
        self.data = bytearray()
        self.names = set()

    def add(self, path, data=b'', mode=0o100755):
        if path in self.names:
            raise ValueError('duplicate path: ' + path)
        self.names.add(path)
        name = path.encode() + b'\0'
        fields = (len(self.names), mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(name), 0)
        self.data.extend(b'070701' + b''.join(b'%08x' % f for f in fields))
        for chunk in (name, data):
            self.data.extend(chunk)
            self.data.extend(bytes(-len(self.data) % 4))


def assemble(selected, arch, comparator):
    x86 = arch == 'amd64'
    output = OUT / 'linux' if x86 else OUT
    manifest = 'x86.sha256' if x86 else 'assets.sha256'
    subprocess.run(['shasum', '-a', '256', '-c', '../images/' + manifest], cwd=OUT, check=True)
    boot(output, arch, comparator)
    if comparator:
        return
    assets = [output / name for name in ('Image', 'initramfs.gz', 'profile')]
    assets.extend(disks.build(output, arch, pack) for pack in selected)
    (output / 'profile').write_text(''.join(name + '\n' for name in selected))
    digests = ''.join(f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n' for p in assets)
    (output / 'guest.sha256').write_text(digests)


def boot(output, arch, comparator=False):
    """Build the kernel and initramfs from verified inputs in OUT."""
    x86 = arch == 'amd64'
    fs = Archive()
    for name in ('bin', 'dev', 'proc', 'sys', 'work', 'tmp', 'modules'):
        fs.add(name, mode=0o40755)
    fs.add('lib', b'usr/lib', 0o120777)
    if not comparator:
        fs.add('tools', mode=0o40755)
        for device in 'abcdefg':
            fs.add('layer-' + device, mode=0o40755)
        for name in ('usr', 'etc', 'opt', 'offline.html'):
            fs.add(name, ('tools/' + name).encode(), 0o120777)
    if x86:
        kernel = (OUT / 'vmlinux-6.18.65').read_bytes()
        if not kernel.startswith(b'\x7fELF'):
            raise ValueError('expected x86_64 ELF kernel')
        fs.add('lib64', b'usr/lib64', 0o120777)
    else:
        kernel = arm_kernel(fs)
    busybox_file = 'busybox-x86_64.apk' if x86 else 'busybox-static-1.37.0-r34.apk'
    key = OUT / 'alpine-devel@lists.alpinelinux.org-6165ee59.rsa.pub' if x86 else KEY
    with apk(busybox_file, key) as busybox:
        fs.add('bin/busybox', busybox.extractfile('bin/busybox.static').read())
    for cmd in 'sh mount insmod sleep echo id uname cat env ls head yes wc printf mkdir'.split():
        fs.add('bin/' + cmd, b'busybox', 0o120777)
    fs.add('init', Path('images/init').read_bytes())
    fs.add('bin/agent', (output / 'agent').read_bytes())
    if comparator:
        languages.install(fs, arch, languages.selection('all'))
    fs.add('TRAILER!!!', mode=0)
    # Keep the gzip interface, but avoid DEFLATE work on each Firecracker boot.
    # Transport compression happens once in packaging/release.py.
    level = 0 if x86 and not comparator else 2
    ramdisk = gzip.compress(fs.data, compresslevel=level, mtime=0)
    if comparator:
        (output / 'comparator.gz').write_bytes(ramdisk)
        (output / 'comparator.sha256').write_text(hashlib.sha256(ramdisk).hexdigest() + '  comparator.gz\n')
        return
    (output / 'Image').write_bytes(kernel)
    (output / 'initramfs.gz').write_bytes(ramdisk)


def arm_kernel(fs):
    with apk('linux-virt-6.18.71-r0.apk') as linux:
        wrapper = linux.extractfile('boot/vmlinuz-virt').read()
        offset, size = struct.unpack_from('<II', wrapper, 8)
        kernel = zlib.decompress(wrapper[offset:offset + size], 31)
        if kernel[56:60] != b'ARMd':
            raise ValueError('not an ARM64 Linux Image')
        members = {Path(n).name: n for n in linux.getnames()}
        for name in MODULES:
            payload = linux.extractfile(members[name + '.ko.gz']).read()
            fs.add('modules/' + name + '.ko', gzip.decompress(payload), 0o100644)
        return kernel


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--packs', default='blood')
    parser.add_argument('--arch', choices=['arm64', 'amd64'], default='arm64')
    parser.add_argument('--comparator', action='store_true', help='standalone Docker benchmark input')
    args = parser.parse_args()
    assemble(languages.selection(args.packs), args.arch, args.comparator)
