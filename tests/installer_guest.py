"""Offline tests of public installer inputs and locally generated disk reuse."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path('images').resolve()))
sys.path.insert(0, str(Path('packaging').resolve()))
import guest_install
import manage


class GuestInstallerTest(unittest.TestCase):
    @patch.object(manage.sys, 'platform', 'darwin')
    @patch.object(manage.os, 'geteuid', return_value=501)
    @patch.object(manage.platform, 'machine', return_value='arm64')
    def test_mac_runtime_floor(self, machine, uid):
        for release in ('12.0', '13.6.1', '14.0', '14.4', '15.0', '27.2.1'):
            with self.subTest(release=release), patch.object(manage.platform, 'mac_ver', return_value=(release,)):
                self.assertEqual(manage.platform_id(), 'darwin-arm64')
        with patch.object(manage.platform, 'mac_ver', return_value=('11.7.10',)):
            with self.assertRaisesRegex(ValueError, 'requires macOS 12'):
                manage.platform_id()
        machine.return_value = 'x86_64'
        with self.assertRaisesRegex(ValueError, 'Apple Silicon'):
            manage.platform_id()

    def test_inputs(self):
        for arch in ('amd64', 'arm64'):
            default = list(guest_install.inputs(arch, True, ('base', 'blood')))
            names = [name for name, _, _ in default]
            self.assertEqual(len(names), len(set(names)))
            self.assertFalse(any(n.startswith(('blood-browser', 'python', 'node-', 'bash_')) for n in names))
            self.assertEqual('pack-tools.tgz' in names, arch == 'arm64')
            self.assertEqual(any(n.startswith('firecracker-') for n in names), arch == 'amd64')
            for _, digest, url in default:
                self.assertRegex(digest, r'^[a-f0-9]{64}$')
                if url:
                    self.assertTrue(url.startswith('https://'))
            added = list(guest_install.inputs(arch, False, ('browser',)))
            self.assertEqual([n for n, _, _ in added if n != 'pack-tools.tgz'],
                             ['blood-browser-linux-' + ('x64' if arch == 'amd64' else 'arm64') + '.gz',
                              'bloodwright-0.7.0-py3-none-manylinux_2_36_' +
                              ('x86_64' if arch == 'amd64' else 'aarch64') + '.whl'])

    def test_generated_files(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(manage.subprocess, 'run') as run:
            work = Path(temp)
            cache, stage = work / 'old', work / 'stage'
            cache.mkdir()
            stage.mkdir()
            selected = ['base', 'blood']
            (cache / 'profile').write_text('base\nblood\n')
            files = ('Image', 'initramfs.gz', 'base.sqfs', 'blood.sqfs')
            for name in files:
                (cache / name).write_bytes(name.encode())
            hashes = {n: manage.digest(cache / n) for n in files}
            (cache / 'local.json').write_text(json.dumps(hashes))
            manage.prepare_guest(work, 'darwin-arm64', selected, cache)
            run.assert_not_called()
            for name in files:
                self.assertTrue((stage / name).samefile(cache / name))
                (stage / name).unlink()
            (cache / 'Image').write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError, 'corrupt local guest'):
                manage.prepare_guest(work, 'darwin-arm64', selected, cache)
            (cache / 'local.json').write_text('{}')
            with self.assertRaisesRegex(ValueError, 'invalid local guest manifest'):
                manage.prepare_guest(work, 'darwin-arm64', selected, cache)
            run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
