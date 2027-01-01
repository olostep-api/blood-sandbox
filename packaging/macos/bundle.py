"""Produce a local-only, relocatable Apple Silicon archive from selected packs."""
import gzip
import hashlib
import io
from pathlib import Path
import subprocess
import tarfile
import tempfile

import deployment

OUT = Path('.build')
PREVIEW = OUT / 'preview'
PACKS = ('base', 'blood', 'python', 'node', 'bash', 'browser', 'pdf')


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def add(archive, name, stream, size):
    entry = tarfile.TarInfo('blood-sandbox/' + name)
    entry.size = size
    entry.mode = 0o500 if name in ('setup', 'blood-sandbox') else 0o400
    archive.addfile(entry, stream)


def build():
    selected = (OUT / 'profile').read_text().splitlines()
    if not selected or selected[0] != 'base' or selected != [p for p in PACKS if p in selected]:
        raise ValueError('unexpected runtime profile')
    assets = ('Image', 'initramfs.gz', 'profile', *(name + '.sqfs' for name in selected))
    payload = ('blood-sandbox', *assets, 'guest.sha256')
    if any((OUT / name).is_symlink() or not (OUT / name).is_file() for name in payload):
        raise ValueError('expected regular files from a local build')
    deployment.check(OUT / 'blood-sandbox')
    subprocess.run(['codesign', '--verify', '--strict', OUT / 'blood-sandbox'], check=True)
    lines = {name: f'{digest(OUT / name)}  {name}\n' for name in payload}
    if ''.join(lines[name] for name in assets).encode() != (OUT / 'guest.sha256').read_bytes():
        raise ValueError('image does not match build manifest')
    manifest = ''.join(lines.values()).encode()
    version = hashlib.sha256(manifest).hexdigest()
    setup = Path(__file__).with_name('setup.zsh').read_text()
    setup = setup.replace('@MANIFEST_SHA256@', version).replace('@FILES@', ' '.join(payload)).encode()
    PREVIEW.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PREVIEW) as temp:
        # Compress the distribution once, not every page fault inside each VM.
        path = Path(temp) / 'preview.tar.gz'
        with gzip.GzipFile(path, 'wb', compresslevel=2, mtime=0) as compressed, \
                tarfile.open(fileobj=compressed, mode='w|', format=tarfile.USTAR_FORMAT) as archive:
            for name in payload:
                with (OUT / name).open('rb') as stream:
                    add(archive, name, stream, (OUT / name).stat().st_size)
            for name, data in [('SHA256SUMS', manifest), ('setup', setup)]:
                add(archive, name, io.BytesIO(data), len(data))
        checksum = digest(path)
        target = PREVIEW / f'blood-sandbox-macos-arm64-{checksum[:16]}.tar.gz'
        path.replace(target)
        target.with_suffix('.gz.sha256').write_text(f'{checksum}  {target.name}\n')
        print(f'private local build: {target} ({target.stat().st_size} bytes)')
        return target


if __name__ == '__main__':
    build()
