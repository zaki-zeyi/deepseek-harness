"""Install and accept the exact measured Orb PKG before delivering it."""
import json
import os
import pathlib
import platform
import shutil
import sys
import tempfile
from build_macos_pkg import APP, LIMIT, ROOT, digest, fingerprint, install_package, run

PACKAGE_BYTES = 525976712
PACKAGE_SHA256 = 'd91348f4594d2afaa9c6416cd2134ebfc61cce3df3c3264ac56a38ace4322de0'
REQUIRED_NATIVE_CHECKS = frozenset({'native-orb-electron-launch', 'fresh-orb-helper-window-rendered',
                                  'existing-orb-helper-window-rendered', 'fresh-orb-enable-settings-action',
                                  'existing-orb-enable-settings-action', 'native-sharp-image-and-pty-child',
                                  'fresh-industry-research-registered-and-ready', 'existing-industry-research-registered-and-ready'})


def require_native_acceptance(report):
    names = {c['name'] for c in report['macNativeChecks'] if c['status'] == 'passed'}
    if (report['status'] != 'packaged-native-verified' or not report['macRuntimeTested']
            or not REQUIRED_NATIVE_CHECKS.issubset(names)):
        raise RuntimeError('Installed Orb native acceptance incomplete')


def validate_candidate(package, source):
    if (source['status'] != 'pkg-size-measured-only' or not source['orbIncluded']
            or source['bytes'] != PACKAGE_BYTES or source['sha256'] != PACKAGE_SHA256
            or package.stat().st_size != PACKAGE_BYTES or digest(package) != PACKAGE_SHA256
            or PACKAGE_BYTES >= LIMIT or source['inventory']['voiceModelsBundled']):
        raise RuntimeError('Orb PKG differs from the pinned size-tested candidate')
    versions = {p['name']: p['version'] for p in source['inventory']['plugins']}
    if versions.get('dsh-orb') != '0.2.1' or versions.get('dsh-industry-research') != '0.13.28':
        raise RuntimeError('Unexpected Orb or industry plugin version')


def main():
    if platform.system() != 'Darwin' or platform.machine() != 'arm64':
        raise RuntimeError('Accept Orb PKG on a native Apple Silicon runner')
    source_dir = pathlib.Path(sys.argv[1]).resolve()
    packages = list(source_dir.rglob('*.pkg'))
    reports = list(source_dir.rglob('report-pkg-orb-size.json'))
    if len(packages) != 1 or len(reports) != 1:
        raise RuntimeError('Expected one pinned Orb package and measurement report')
    source = json.loads(reports[0].read_text())
    validate_candidate(packages[0], source)
    out = ROOT / 'dist/automated/macos-pkg-with-orb'
    out.mkdir(parents=True, exist_ok=False)
    package = out / 'DeepSeek-Harness-Suite-1.1.0-industry-0.13.28-mac-arm64-with-orb.pkg'
    shutil.copyfile(packages[0], package)
    work = pathlib.Path(tempfile.mkdtemp(prefix='Orb PKG 验收 ', dir=os.environ['RUNNER_TEMP']))
    expanded = work / 'expanded'
    run('/usr/sbin/pkgutil', '--expand-full', package, expanded)
    apps = list(expanded.glob('*/Payload/' + APP))
    if len(apps) != 1:
        raise RuntimeError('PKG payload does not contain one Suite app')
    expected = fingerprint(apps[0])
    installed = install_package(package, expected, work)
    report_file = out / 'report-pkg-with-orb.json'
    report = {k: v for k, v in source.items() if k != 'preparedApp'}
    report.update(status='pkg-installed-static-verified', artifact=str(package),
                  sourceMeasurementCommit=source['sourceCommit'], packagerSourceCommit=os.environ.get('GITHUB_SHA'),
                  bytes=package.stat().st_size, sha256=digest(package), macNativeChecks=[],
                  macRuntimeTested=False, macInstallerGUITested=False,
                  packageSignature='Unsigned PKG; app ad-hoc signed; no Apple notarization',
                  pkgChecks=[{'name': 'installer-custom-location-unicode-and-spaces', 'status': 'passed'},
                             {'name': 'installed-payload-bytes-modes-and-links', 'status': 'passed', 'entries': len(expected)},
                             {'name': 'pkg-under-600mb', 'status': 'passed'}])
    report_file.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    run('node', ROOT / 'automation/ci-mac-smoke.mjs', 'arm64', installed, report_file)
    verified = json.loads(report_file.read_text())
    require_native_acceptance(verified)
    if digest(package) != PACKAGE_SHA256:
        raise RuntimeError('PKG changed during native acceptance')
    verified.update(status='pkg-installed-native-verified', orbWindowTested=True, orbSettingsActionTested=True)
    report_file.write_text(json.dumps(verified, ensure_ascii=False, indent=2))
    (out / 'SHA256SUMS.txt').write_text(''.join(digest(f) + '  ' + f.name + '\n' for f in [package, report_file]))
    print(json.dumps({'status': verified['status'], 'bytes': verified['bytes'], 'sha256': verified['sha256'],
                      'orbWindowTested': True, 'nativeChecks': verified['macNativeChecks']}), flush=True)


if __name__ == '__main__':
    main()
