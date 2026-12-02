import os
import pathlib
import tempfile
import unittest
from unittest.mock import patch
import build_macos_dmg_dev as dmg
from build_macos_pkg import APP, digest


class DevelopmentDmgTest(unittest.TestCase):
    def test_rejects_same_size_modified_accepted_package(self):
        with tempfile.TemporaryDirectory() as folder:
            package = pathlib.Path(folder) / 'candidate.pkg'
            package.write_bytes(b'original')
            checksum = digest(package)
            source = {'status': 'pkg-installed-native-verified', 'macRuntimeTested': True,
                      'orbWindowTested': True, 'orbIncluded': True, 'bytes': 8, 'sha256': checksum,
                      'inventory': {'voiceModelsBundled': False, 'plugins': [
                          {'name': 'dsh-orb', 'version': '0.2.1'},
                          {'name': 'dsh-industry-research', 'version': '0.13.28'}]}}
            with patch.multiple(dmg, PACKAGE_BYTES=8, PACKAGE_SHA256=checksum):
                dmg.validate_source(package, source)
                package.write_bytes(b'tampered')
                with self.assertRaisesRegex(RuntimeError, 'differs from the accepted'):
                    dmg.validate_source(package, source)

    def test_rejects_regular_file_in_place_of_applications_shortcut(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            (root / APP).mkdir()
            (root / 'Applications').write_text('not a shortcut')
            with self.assertRaisesRegex(RuntimeError, 'shortcut is invalid'):
                dmg.check_layout(root)

    @unittest.skipIf(os.name == 'nt', 'Native image layout uses POSIX symlinks')
    def test_image_has_only_app_and_drag_destination(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            (root / APP).mkdir()
            (root / 'Applications').symlink_to('/Applications')
            dmg.check_layout(root)
            (root / 'report.json').write_text('{}')
            with self.assertRaisesRegex(RuntimeError, 'Unexpected visible DMG contents'):
                dmg.check_layout(root)


if __name__ == '__main__':
    unittest.main()
