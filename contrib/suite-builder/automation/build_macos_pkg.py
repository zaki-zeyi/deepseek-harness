"""Build and natively install a test PKG from the pinned, verified offline Mac payload."""
import argparse
import hashlib
import json
import os
import pathlib
import platform
import plistlib
import shutil
import subprocess
import tempfile
import urllib.request
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent.parent
APP = 'DeepSeek Harness Suite.app'
IDENTIFIER = 'org.dsh-community.suite.pkgtest'
LIMIT = 600_000_000


def digest(file):
    with open(file, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify_input(file, pin):
    if file.stat().st_size != pin['bytes'] or digest(file) != pin['sha256']:
        raise RuntimeError('Pinned PKG input checksum mismatch: ' + file.name)


def download(pin, target):
    request = urllib.request.Request(pin['url'], headers={'User-Agent': 'dsh-suite-pkg-test'})
    with urllib.request.urlopen(request, timeout=180) as response, target.open('xb') as stream:
        shutil.copyfileobj(response, stream)
    verify_input(target, pin)


def run(*args, capture=False):
    print('+ ' + ' '.join(map(str, args)), flush=True)
    result = subprocess.run(list(map(str, args)), check=True, timeout=1800,
                            stdout=subprocess.PIPE if capture else None, text=True)
    return result.stdout


def distribution(orb=False):
    root = ET.Element('installer-gui-script', minSpecVersion='2')
    ET.SubElement(root, 'title').text = 'DeepSeek Harness Suite · M 系列测试安装包'
    ET.SubElement(root, 'options', {'customize': 'always', 'require-scripts': 'false'})
    ET.SubElement(root, 'domains', enable_localSystem='true', enable_currentUserHome='false', enable_anywhere='true')
    outline = ET.SubElement(root, 'choices-outline')
    ET.SubElement(outline, 'line', choice='suite')
    description = '行研 v0.13.28 与离线运行依赖；' + ('包含 Orb，不含语音模型。' if orb else '不含 Orb 或语音模型。')
    choice = ET.SubElement(root, 'choice', id='suite', title='DeepSeek Harness Suite',
                           description=description,
                           customLocation='/Applications', customLocationAllowAlternateVolumes='true')
    ET.SubElement(choice, 'pkg-ref', id=IDENTIFIER)
    ET.SubElement(root, 'pkg-ref', id=IDENTIFIER, version='1.1.0').text = 'suite-component.pkg'
    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


def fingerprint(root):
    """Compare installed bytes, executable modes and symlink targets without following links."""
    result = {}
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            file = pathlib.Path(parent) / name
            key = file.relative_to(root).as_posix()
            if file.is_symlink():
                result[key] = ('link', os.readlink(file))
            elif file.is_file():
                result[key] = ('file', digest(file), file.stat().st_mode & 0o777)
            else:
                result[key] = ('directory', file.stat().st_mode & 0o777)
    return result


def normalize_payload_modes(root):
    """System-installed files are root-owned and must remain readable by ordinary users."""
    root.chmod(0o755)
    changed = 0
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            file = pathlib.Path(parent) / name
            if file.is_symlink():
                continue
            mode = 0o755 if file.is_dir() or file.stat().st_mode & 0o111 else 0o644
            if file.stat().st_mode & 0o777 != mode:
                file.chmod(mode)
                changed += 1
    return changed


def install_package(package, expected, work):
    """Install the actual PKG into a private custom location and compare the complete payload."""
    destination = pathlib.Path(tempfile.mkdtemp(prefix='DSH PKG 中文 自定义位置 ', dir=os.environ['RUNNER_TEMP']))
    installed = destination / APP
    choices = work / 'choices.plist'
    choices.write_bytes(plistlib.dumps([{'choiceIdentifier': 'suite', 'choiceAttribute': 'customLocation',
                                        'attributeSetting': str(destination)}]))
    resolved = run('/usr/sbin/installer', '-pkg', package, '-target', '/',
                   '-showChoicesAfterApplyingChangesXML', choices, capture=True)
    resolved_choices = plistlib.loads(resolved.encode())
    if not any(c.get('choiceIdentifier') == 'suite' and c.get('choiceAttribute') == 'customLocation'
               and c.get('attributeSetting') == str(destination) for c in resolved_choices):
        raise RuntimeError('Installer did not accept the custom installation location')
    run('/usr/bin/sudo', '-n', '/usr/sbin/installer', '-pkg', package, '-target', '/',
        '-applyChoiceChangesXML', choices)
    if not installed.is_dir():
        raise RuntimeError('PKG did not install to the chosen location: ' + str(installed))
    actual = fingerprint(installed)
    if actual != expected:
        changed = [(key, expected.get(key), actual.get(key)) for key in sorted(expected.keys() | actual.keys())
                   if expected.get(key) != actual.get(key)]
        raise RuntimeError('Installed PKG differs from signed payload: ' + repr(changed[:5]))
    return installed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--orb-size-test', type=pathlib.Path, metavar='PREPARED_SOURCE_REPORT')
    orb_size_source = parser.parse_args().orb_size_test
    if platform.system() != 'Darwin' or platform.machine() != 'arm64':
        raise RuntimeError('PKG requires a native Apple Silicon runner')
    out = ROOT / ('dist/automated/macos-pkg-orb-size-test' if orb_size_source else 'dist/automated/macos-pkg-test')
    out.mkdir(parents=True, exist_ok=False)
    build = ROOT / 'build'
    build.mkdir(exist_ok=True)
    work = pathlib.Path(tempfile.mkdtemp(prefix='PKG 原生验收 ', dir=build))
    if orb_size_source:
        source = json.loads(orb_size_source.read_text())
        app = pathlib.Path(source['preparedApp']).resolve()
        if (source['status'] != 'prepared-orb-size-test' or not source['orbIncluded']
                or not app.is_relative_to((ROOT / 'build').resolve())
                or not any(p['name'] == 'dsh-orb' and p['version'] == '0.2.1' for p in source['inventory']['plugins'])):
            raise RuntimeError('Unexpected Orb size measurement input')
        extracted = app.parent
    else:
        pins = json.loads((ROOT / 'automation/mac-pkg-input.json').read_text())
        archive, source_report = work / 'source.zip', work / 'source-report.json'
        download(pins['zip'], archive)
        download(pins['report'], source_report)
        source = json.loads(source_report.read_text())
        if (source['status'] != 'packaged-native-verified' or source['sha256'] != pins['zip']['sha256']
                or source['bytes'] != pins['zip']['bytes'] or source['orbIncluded']):
            raise RuntimeError('Source ZIP was not the verified package')
        extracted = work / 'source'
        run('/usr/bin/ditto', '-x', '-k', archive, extracted)
        app = extracted / APP
    if not any(p['name'] == 'dsh-industry-research' and p['version'] == '0.13.28' for p in source['inventory']['plugins']):
        raise RuntimeError('Industry version differs from the comparison package')
    minimum_os = plistlib.loads((app / 'Contents/Info.plist').read_bytes())['LSMinimumSystemVersion']
    repaired_modes = normalize_payload_modes(app)
    run('/bin/bash', extracted / '修复签名.command', app)
    payload = work / 'payload'
    payload.mkdir()
    run('/usr/bin/ditto', app, payload / APP)
    expected = fingerprint(payload / APP)
    components = work / 'components.plist'
    run('/usr/bin/pkgbuild', '--analyze', '--root', payload, components)
    bundles = plistlib.loads(components.read_bytes())
    for bundle in bundles:
        bundle['BundleIsRelocatable'] = False
        bundle['BundleOverwriteAction'] = 'upgrade'
    components.write_bytes(plistlib.dumps(bundles))
    component = work / 'suite-component.pkg'
    run('/usr/bin/pkgbuild', '--root', payload, '--identifier', IDENTIFIER,
        '--version', '1.1.0', '--install-location', '/Applications', '--component-plist', components,
        '--compression', 'latest', '--min-os-version', minimum_os, component)
    xml = work / 'Distribution.xml'
    xml.write_bytes(distribution(bool(orb_size_source)))
    suffix = 'with-orb-size-test' if orb_size_source else 'test'
    package = out / ('DeepSeek-Harness-Suite-1.1.0-industry-0.13.28-mac-arm64-' + suffix + '.pkg')
    run('/usr/bin/productbuild', '--distribution', xml, '--package-path', work, package)
    if package.stat().st_size >= LIMIT and not orb_size_source:
        raise RuntimeError('PKG exceeds the 600 MB limit')
    print(json.dumps({'pkgBytes': package.stat().st_size, 'orbIncluded': bool(orb_size_source)}), flush=True)
    if orb_size_source:
        # A measurement has no installation or runtime acceptance claim, even below the limit.
        measured = {**source, 'status': 'pkg-size-measured-only', 'artifact': str(package),
                    'bytes': package.stat().st_size, 'sha256': digest(package),
                    'limitBytes': LIMIT, 'under600MB': package.stat().st_size < LIMIT,
                    'withoutOrbComparisonBytes': 388993531,
                    'differenceBytes': package.stat().st_size - 388993531,
                    'minimumMacOS': minimum_os, 'systemInstallPermissionRepairs': repaired_modes,
                    'macRuntimeTested': False, 'macInstallerGUITested': False,
                    'packageSignature': 'Unsigned size-test PKG; app ad-hoc signed; no Apple notarization'}
        report_file = out / 'report-pkg-orb-size.json'
        report_file.write_text(json.dumps(measured, ensure_ascii=False, indent=2))
        (out / 'SHA256SUMS.txt').write_text(''.join(digest(f) + '  ' + f.name + '\n' for f in [package, report_file]))
        print(json.dumps({k: measured[k] for k in ['status', 'bytes', 'differenceBytes', 'under600MB', 'sha256']}), flush=True)
        return
    installed = install_package(package, expected, work)
    report_file = out / 'report-pkg.json'
    report = {**source, 'status': 'pkg-installed-static-verified', 'artifact': str(package),
              'bytes': package.stat().st_size, 'sha256': digest(package),
              'sourceZipSha256': source['sha256'], 'packagerSourceCommit': os.environ.get('GITHUB_SHA'),
              'sourceRuntimeChecks': source['macNativeChecks'], 'macNativeChecks': [], 'macRuntimeTested': False,
              'pkgChecks': [{'name': 'installer-custom-location-unicode-and-spaces', 'status': 'passed'},
                            {'name': 'installed-payload-bytes-modes-and-links', 'status': 'passed',
                             'entries': len(expected)},
                            {'name': 'pkg-under-600mb', 'status': 'passed'}],
              'packageSignature': 'Unsigned test PKG; app is ad-hoc signed; no Apple notarization',
              'minimumMacOS': minimum_os,
              'systemInstallPermissionRepairs': repaired_modes,
              'macInstallerGUITested': False}
    report_file.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    run('node', ROOT / 'automation/ci-mac-smoke.mjs', 'arm64', installed, report_file)
    verified = json.loads(report_file.read_text())
    if verified['status'] != 'packaged-native-verified' or not verified['macRuntimeTested']:
        raise RuntimeError('Installed PKG native acceptance did not finish')
    verified['status'] = 'pkg-installed-native-verified'
    report_file.write_text(json.dumps(verified, ensure_ascii=False, indent=2))
    (out / 'SHA256SUMS.txt').write_text(''.join(digest(f) + '  ' + f.name + '\n'
                                              for f in [package, report_file]))
    print('Verified installed Apple Silicon PKG: ' + package.name, flush=True)


if __name__ == '__main__':
    main()
