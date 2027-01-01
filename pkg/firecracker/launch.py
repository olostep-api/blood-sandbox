"""Root-owned lab adapter. Only a connected vsock crosses the privilege boundary."""
import fcntl
import json
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import time

ROOT = Path('/opt/blood-sandbox')
JAILS = ROOT / 'jails'
CGROUP = Path('/sys/fs/cgroup/blood-sandbox')


PACKS = ('blood', 'python', 'node', 'bash', 'browser', 'pdf')


def disks(mask):
    if not re.fullmatch(r'[0-9]|[1-5][0-9]|6[0-3]', mask):
        raise ValueError('invalid disk selector')
    names = ['base'] if int(mask) else []
    names.extend(name for i, name in enumerate(PACKS) if int(mask) & (1 << i))
    if not set(names) <= set((ROOT / 'profile').read_text().splitlines()):
        raise ValueError('unavailable runtime')
    return names


def retry(process, operation, seconds=12):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if process.poll() is not None:
            raise RuntimeError(f'VMM exited: {process.returncode}')
        try:
            return operation()
        except (OSError, EOFError):
            time.sleep(0.002)
    raise TimeoutError(operation.__name__)


def guest_socket(path):
    import socket

    conn = socket.socket(socket.AF_UNIX)
    try:
        conn.settimeout(1)
        conn.connect(str(path))
        conn.sendall(b'CONNECT 4050\n')
        line = bytearray()
        while not line.endswith(b'\n'):
            one = conn.recv(1)
            if not one or len(line) >= 32:
                raise EOFError()
            line.extend(one)
        if not re.fullmatch(rb'OK [0-9]+\n', line):
            raise EOFError()
        conn.settimeout(None)
        return conn
    except BaseException:
        conn.close()
        raise


def handoff(name, conn):
    import array
    import socket
    import struct

    with socket.socket(socket.AF_UNIX) as receiver:
        receiver.settimeout(2)
        receiver.connect('\0' + name)
        _, uid, _ = struct.unpack('3i', receiver.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != int(os.environ['SUDO_UID']):
            raise PermissionError('wrong recipient')
        receiver.sendmsg([b'1'], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i', [conn.fileno()]))])


def verify_process(pid, uid, group):
    status = Path(f'/proc/{pid}/status').read_text()
    if not re.search(rf'^Uid:\s+{uid}\s+{uid}\s', status, re.M):
        raise RuntimeError('VMM privilege drop failed')
    if not re.search(r'^Seccomp:\s+2$', status, re.M):
        raise RuntimeError('VMM seccomp not active')
    if str(pid) not in (group / 'cgroup.procs').read_text().split():
        raise RuntimeError('VMM not in dedicated cgroup')


def launch(name, base, uid, names):
    ident = base.name
    root = base / 'root'
    group = CGROUP / ident
    root.mkdir()
    for asset in ['Image', 'initramfs.gz', *(p + '.sqfs' for p in names)]:
        os.link(ROOT / asset, root / asset)
    # Blood Browser runs page JavaScript; with one vCPU a 3-tab crawl was CPU bound.
    cpus, memory = (2, 3072) if 'blood' in names else (2, 512) if 'browser' in names else (1, 512)
    if names == ['base', 'pdf']:
        # Reading a scanned page takes 8-13 CPU seconds, spread over all cores.
        cpus, memory = 4, 1024
    config = {
        'machine-config': {'vcpu_count': cpus, 'mem_size_mib': memory},
        'boot-source': {'kernel_image_path': '/Image', 'initrd_path': '/initramfs.gz',
                        'boot_args': 'reboot=k panic=1 pci=off rdinit=/init quiet 8250.nr_uarts=0 '
                                     f'i8042.noaux i8042.nomux i8042.nopnp i8042.dumbkbd bs.disks={len(names)}'},
        'drives': [{'drive_id': p, 'path_on_host': f'/{p}.sqfs', 'is_root_device': False,
                    'is_read_only': True} for p in names],
        'vsock': {'guest_cid': 3, 'uds_path': '/guest.sock'},
    }
    (root / 'config.json').write_text(json.dumps(config))
    (root / 'config.json').chmod(0o444)
    command = [str(ROOT / 'jailer'), '--id', ident, '--exec-file', str(ROOT / 'firecracker'),
               '--uid', str(uid), '--gid', str(uid), '--chroot-base-dir', str(JAILS),
               '--cgroup-version', '2', '--parent-cgroup', 'blood-sandbox',
               '--cgroup', f'memory.max={(memory + 256) << 20}', '--cgroup', 'pids.max=64',
               '--cgroup', f'cpu.max={cpus * 100000} 100000', '--', '--no-api', '--config-file', '/config.json']
    with (base / 'boot.log').open('wb') as log:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, env={'PATH': '/usr/bin:/bin'}, cwd='/')
        try:
            with retry(process, lambda: guest_socket(root / 'guest.sock')) as conn:
                verify_process(process.pid, uid, group)
                handoff(name, conn)
            # The unprivileged supervisor owns the other end. EOF includes crash/cancel.
            select.select([0], [], [], 3700)
        except Exception:
            log.flush()
            with (base / 'boot.log').open('rb') as diagnostic:
                print(repr(diagnostic.read(2048)), file=sys.stderr)
            raise
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=3)
            if group.exists():
                for _ in range(50):
                    try:
                        group.rmdir()
                        break
                    except OSError:
                        time.sleep(0.01)
                if group.exists():
                    raise RuntimeError('VMM cgroup not released')


def main():
    if os.geteuid() or len(sys.argv) != 3 or not re.fullmatch('bs-[a-f0-9]{32}', sys.argv[1]):
        raise PermissionError('expected privileged invocation with rendezvous ID')
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    # Distinct unprivileged VMM identities, held with OS locks until cleanup.
    for uid in range(60000, 60008):
        with (JAILS / f'slot-{uid}').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            base = JAILS / 'firecracker' / ('vm-' + os.urandom(10).hex())
            base.mkdir(mode=0o700)
            try:
                launch(sys.argv[1], base, uid, disks(sys.argv[2]))
            finally:
                import shutil
                shutil.rmtree(base)
            return
    raise RuntimeError('no available VMM slots')


if __name__ == '__main__':
    main()
