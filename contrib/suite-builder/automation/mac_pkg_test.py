import os
import pathlib
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
from build_macos_pkg import digest, distribution, fingerprint, normalize_payload_modes, verify_input
import accept_macos_orb_pkg


class MacPkgTest(unittest.TestCase):
    def test_orb_candidate_rejects_same_size_modified_package(self):
        with tempfile.TemporaryDirectory() as temp:
            file = pathlib.Path(temp) / 'candidate.pkg'
            file.write_bytes(b'original')
            checksum = digest(file)
            source = {'status': 'pkg-size-measured-only', 'orbIncluded': True, 'bytes': 8,
                      'sha256': checksum, 'inventory': {'voiceModelsBundled': False, 'plugins': [
                          {'name': 'dsh-orb', 'version': '0.2.1'},
                          {'name': 'dsh-industry-research', 'version': '0.13.28'}]}}
            with patch.multiple(accept_macos_orb_pkg, PACKAGE_BYTES=8, PACKAGE_SHA256=checksum):
                accept_macos_orb_pkg.validate_candidate(file, source)
                file.write_bytes(b'tampered')
                with self.assertRaisesRegex(RuntimeError, 'differs from the pinned'):
                    accept_macos_orb_pkg.validate_candidate(file, source)

    @unittest.skipIf(os.name == 'nt', 'System-install read and execute permissions require POSIX semantics')
    def test_root_owned_payload_remains_readable_without_following_links(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = pathlib.Path(temp)
            root = parent / 'app'
            root.mkdir(mode=0o700)
            manifest = root / 'package.json'
            manifest.write_bytes(b'{}')
            manifest.chmod(0o600)
            executable = root / 'node'
            executable.write_bytes(b'native executable')
            executable.chmod(0o700)
            outside = parent / 'outside'
            outside.write_bytes(b'outside fixture')
            outside.chmod(0o600)
            (root / 'external-link').symlink_to(outside)
            normalize_payload_modes(root)
            self.assertEqual(root.stat().st_mode & 0o777, 0o755)
            self.assertEqual(manifest.stat().st_mode & 0o777, 0o644)
            self.assertEqual(executable.stat().st_mode & 0o777, 0o755)
            self.assertEqual(outside.stat().st_mode & 0o777, 0o600)

    def test_pinned_input_rejects_changed_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            file = pathlib.Path(temp) / 'input.zip'
            file.write_bytes(b'original')
            pin = {'bytes': file.stat().st_size, 'sha256': digest(file)}
            verify_input(file, pin)
            file.write_bytes(b'tampered')
            with self.assertRaisesRegex(RuntimeError, 'checksum mismatch'):
                verify_input(file, pin)

    def test_native_installer_offers_custom_location(self):
        root = ET.fromstring(distribution())
        choice = root.find('choice')
        self.assertEqual(choice.get('customLocation'), '/Applications')
        self.assertEqual(choice.get('customLocationAllowAlternateVolumes'), 'true')
        self.assertEqual(root.find('options').get('customize'), 'always')
        self.assertEqual(choice.find('pkg-ref').get('id'), root.find('pkg-ref').get('id'))

    def test_orb_measurement_installer_describes_its_actual_payload(self):
        text = ET.fromstring(distribution(True)).find('choice').get('description')
        self.assertIn('包含 Orb', text)
        self.assertNotIn('不含 Orb', text)

    def test_installed_comparison_detects_content_change(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            (root / 'node').write_bytes(b'original executable')
            expected = fingerprint(root)
            (root / 'node').write_bytes(b'changed executable')
            self.assertNotEqual(fingerprint(root), expected)

    @unittest.skipIf(os.name == 'nt', 'Executable modes and POSIX symlinks are checked on the native Mac runner')
    def test_installed_comparison_detects_modes_and_link_targets(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            executable = root / 'node'
            executable.write_bytes(b'native executable')
            executable.chmod(0o755)
            alias = root / 'alias'
            alias.symlink_to('node')
            expected = fingerprint(root)
            executable.chmod(0o644)
            self.assertNotEqual(fingerprint(root), expected)
            executable.chmod(0o755)
            alias.unlink()
            alias.symlink_to('different-node')
            self.assertNotEqual(fingerprint(root), expected)


if __name__ == '__main__':
    unittest.main()
