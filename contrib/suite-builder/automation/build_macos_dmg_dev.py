"""Create and verify an unnotarized, drag-copy DMG from the accepted Orb payload."""
import json
import os
import pathlib
import platform
import plistlib
import stat
import subprocess
import sys
import tempfile
from accept_macos_orb_pkg import PACKAGE_BYTES, PACKAGE_SHA256, require_native_acceptance
from build_macos_pkg import APP, LIMIT, ROOT, digest, fingerprint, run


def validate_source(package, source):
    if (source['status'] != 'pkg-installed-native-verified' or not source['macRuntimeTested']
            or not source['orbWindowTested'] or not source['orbIncluded']
            or source['bytes'] != PACKAGE_BYTES or source['sha256'] != PACKAGE_SHA256
            or package.stat().st_size != PACKAGE_BYTES or digest(package) != PACKAGE_SHA256
            or source['inventory']['voiceModelsBundled']):
        raise RuntimeError('DMG input differs from the accepted Orb package')
    versions = {p['name']: p['version'] for p in source['inventory']['plugins']}
    if versions.get('dsh-orb') != '0.2.1' or versions.get('dsh-industry-research') != '0.13.28':
        raise RuntimeError('Unexpected input plugin versions')


def check_layout(folder):
    if not (folder / APP).is_dir():
        raise RuntimeError('DMG must contain the application bundle')
    alias = folder / 'Applications'
    if not alias.is_symlink() or os.readlink(alias) != '/Applications':
        raise RuntimeError('DMG Applications shortcut is invalid')
    visible = {p.name for p in folder.iterdir() if not p.name.startswith('.')
               and not getattr(p.lstat(), 'st_flags', 0) & getattr(stat, 'UF_HIDDEN', 0)}
    if visible != {APP, 'Applications'}:
        raise RuntimeError('Unexpected visible DMG contents: ' + repr(visible))


def compare_payload(app, expected, stage):
    if fingerprint(app) != expected:
        raise RuntimeError(stage + ': app bytes, permissions or symlinks differ')


def main():
    if platform.system() != 'Darwin' or platform.machine() != 'arm64':
        raise RuntimeError('Create the development DMG on a native Apple Silicon runner')
    source_dir = pathlib.Path(sys.argv[1]).resolve()
    packages = list(source_dir.rglob('*.pkg'))
    reports = list(source_dir.rglob('report-pkg-with-orb.json'))
    if len(packages) != 1 or len(reports) != 1:
        raise RuntimeError('Expected one accepted Orb package and report')
    source = json.loads(reports[0].read_text())
    validate_source(packages[0], source)
    out = ROOT / 'dist/automated/macos-dmg-dev'
    out.mkdir(parents=True, exist_ok=False)
    work = pathlib.Path(tempfile.mkdtemp(prefix='DSH DMG Dev ', dir=os.environ['RUNNER_TEMP']))
    expanded = work / 'expanded'
    run('/usr/sbin/pkgutil', '--expand-full', packages[0], expanded)
    apps = list(expanded.glob('*/Payload/' + APP))
    if len(apps) != 1:
        raise RuntimeError('Accepted PKG must contain one Suite app')
    expected = fingerprint(apps[0])
    image_source = work / 'image-source'
    image_source.mkdir()
    run('/usr/bin/ditto', apps[0], image_source / APP)
    (image_source / 'Applications').symlink_to('/Applications')
    check_layout(image_source)
    image = out / 'DeepSeek-Harness-Suite-1.1.0-industry-0.13.28-mac-arm64-with-orb-dev.dmg'
    # ULMO is a read-only LZMA image; keep Orb and all accepted dependencies intact.
    run('/usr/bin/hdiutil', 'create', '-srcfolder', image_source, '-volname',
        'DeepSeek Harness Suite Dev', '-fs', 'HFS+', '-format', 'ULMO', image)
    if image.stat().st_size >= LIMIT:
        raise RuntimeError('DMG exceeds 600 MB with Orb retained: ' + str(image.stat().st_size))
    run('/usr/bin/hdiutil', 'verify', image)
    mount = work / 'mounted'
    mount.mkdir()
    attached = False
    try:
        attachment = run('/usr/bin/hdiutil', 'attach', '-readonly', '-nobrowse', '-mountpoint', mount,
                         '-plist', image, capture=True)
        attached = True
        entities = plistlib.loads(attachment.encode())['system-entities']
        if not any(pathlib.Path(e.get('mount-point', '/')).resolve() == mount.resolve() for e in entities):
            raise RuntimeError('DMG did not mount at the private test location')
        check_layout(mount)
        compare_payload(mount / APP, expected, 'mounted image')
        destination = pathlib.Path(tempfile.mkdtemp(prefix='DMG 中文 自定义位置 ', dir=os.environ['RUNNER_TEMP']))
        installed = destination / APP
        run('/usr/bin/ditto', mount / APP, installed)
        compare_payload(installed, expected, 'copied application')
    finally:
        if attached:
            run('/usr/bin/hdiutil', 'detach', mount)
    # This diagnostic is recorded honestly; an unnotarized dev image is not a Gatekeeper-approved release.
    policy = subprocess.run(['/usr/sbin/spctl', '--assess', '--type', 'open', '--context',
                             'context:primary-signature', '--verbose=2', str(image)],
                            capture_output=True, text=True, timeout=60)
    report_file = out / 'report-dmg-dev.json'
    report = {'status': 'dmg-copied-static-verified', 'target': 'darwin-arm64', 'artifact': str(image),
              'bytes': image.stat().st_size, 'sha256': digest(image), 'sourcePackageSha256': PACKAGE_SHA256,
              'sourcePackageBytes': PACKAGE_BYTES, 'sourcePkgAcceptanceCommit': source['packagerSourceCommit'],
              'sourceCommit': source['sourceCommit'], 'coreVersion': source['coreVersion'],
              'inventory': source['inventory'], 'orbIncluded': True, 'voiceModelsBundled': False,
              'minimumMacOS': source['minimumMacOS'], 'limitBytes': LIMIT, 'under600MB': True,
              'packagerSourceCommit': os.environ.get('GITHUB_SHA'), 'dmgFormat': 'ULMO',
              'macNativeChecks': [], 'macRuntimeTested': False, 'macApplicationUITested': False,
              'notarized': False, 'developerIDSigned': False, 'browserDownloadFirstOpenTested': False,
              'macDiskImageGUITested': False,
              'signing': 'Unsigned, unnotarized development DMG; app retains its verified ad-hoc signature',
              'gatekeeperDiagnostic': {'exitCode': policy.returncode, 'stdout': policy.stdout, 'stderr': policy.stderr},
              'dmgChecks': [{'name': 'disk-image-checksum', 'status': 'passed'},
                            {'name': 'app-and-applications-shortcut-only', 'status': 'passed'},
                            {'name': 'mounted-and-copied-payload-bytes-modes-links', 'status': 'passed', 'entries': len(expected)},
                            {'name': 'dmg-under-600mb', 'status': 'passed'}]}
    report_file.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    # The image has been detached: startup must work from the user's copied application.
    run('node', ROOT / 'automation/ci-mac-smoke.mjs', 'arm64', installed, report_file)
    accepted = json.loads(report_file.read_text())
    require_native_acceptance(accepted)
    if digest(image) != accepted['sha256']:
        raise RuntimeError('DMG changed during runtime acceptance')
    accepted.update(status='dmg-copy-native-verified-development', orbWindowTested=True,
                    orbSettingsActionTested=True, macInstallerGUITested=False)
    accepted['dmgChecks'].append({'name': 'copied-app-startup-after-image-detach', 'status': 'passed'})
    report_file.write_text(json.dumps(accepted, ensure_ascii=False, indent=2))
    (out / 'SHA256SUMS.txt').write_text(''.join(digest(f) + '  ' + f.name + '\n' for f in [image, report_file]))
    print(json.dumps({'status': accepted['status'], 'bytes': accepted['bytes'], 'sha256': accepted['sha256'],
                      'notarized': False, 'orbWindowTested': True, 'gatekeeperDiagnostic': accepted['gatekeeperDiagnostic'],
                      'nativeChecks': accepted['macNativeChecks']}), flush=True)


if __name__ == '__main__':
    main()
