"""Offline contract checks for the build and the privileged disk selector."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path('images').resolve()))
sys.path.insert(0, str(Path('pkg/firecracker').resolve()))
sys.path.insert(0, str(Path('packaging').resolve()))
import languages
import launch
import manage


class PackTest(unittest.TestCase):
    def test_inputs(self):
        for arch in ('arm64', 'amd64'):
            assets = list(languages.packages(arch))
            groups = {languages.owner(name) for name, _, _ in assets}
            self.assertEqual(groups, set(languages.PACKS))
            default = languages.selection('blood')
            self.assertEqual(default, ('base', 'blood'))
            for name, _, _ in assets:
                if name.startswith(('blood-browser-', 'python', 'libpython', 'bash_', 'node-')):
                    self.assertNotIn(languages.owner(name), default)
        # The installer has no pdf pack yet, so 'all' must keep matching it.
        self.assertEqual(languages.selection('all'), manage.PACKS)
        self.assertEqual(languages.selection('all,pdf'), (*manage.PACKS, 'pdf'))
        for value in ('', 'all,browser', 'base', '../node', 'blood,,python'):
            with self.assertRaises(ValueError):
                languages.selection(value)

    def test_all_selectors(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(launch, 'ROOT', Path(tmp)):
            profile = Path(tmp) / 'profile'
            profile.write_text('\n'.join(languages.PACKS))
            self.assertEqual(launch.disks('0'), [])
            for bits in range(1, 64):
                expected = [p for i, p in enumerate(languages.PACKS[1:]) if bits & (1 << i)]
                self.assertEqual(launch.disks(str(bits)), ['base', *expected])
            for bad in ('', '-1', '64', '01', '1\n', 'base', '1/../../x'):
                with self.assertRaises(ValueError):
                    launch.disks(bad)
            profile.write_text('base\nblood\n')
            (Path(tmp) / 'browser.sqfs').touch()
            with self.assertRaises(ValueError):
                launch.disks('17')


if __name__ == '__main__':
    unittest.main()
