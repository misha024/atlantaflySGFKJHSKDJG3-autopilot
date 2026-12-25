"""Build and smoke-test a self-contained release on the target operating system."""
import argparse
import hashlib
import platform
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / 'reliability/package-src'
SCRCPY = '5.0.1'
TOOLS = {
    ('Darwin', 'arm64'): ('macos-arm64', 'macos-aarch64', 'tar.gz',
                         '33611e51977a8289e2e124b220f727895181ef2eb9060e0987a4dc2db9cf0d6b'),
    ('Darwin', 'x86_64'): ('macos-intel', 'macos-x86_64', 'tar.gz',
                          '31a5467a9e907f162b093267cbbab1276b15c6e709c2ea8159566a8d165beb50'),
    ('Windows', 'AMD64'): ('windows-x64', 'win64', 'zip',
                          'b12a2c4ee8be317422451fc7dcf8ee20a71b5ea7ef9ad73ddd825a25316227a5'),
}


def unpack_tools(work, release, scrcpy_platform, extension, checksum):
    name = f'scrcpy-{scrcpy_platform}-v{SCRCPY}'
    archive = work / f'{name}.{extension}'
    url = f'https://github.com/Genymobile/scrcpy/releases/download/v{SCRCPY}/{archive.name}'
    subprocess.run(['curl', '--fail', '--location', '--silent', '--show-error',
                    '--retry', '3', '--max-time', '180', '--output', str(archive), url], check=True)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != checksum:
        raise RuntimeError(f'Checksum mismatch for {archive.name}')
    extract = work / 'scrcpy'
    if extension == 'zip':
        with zipfile.ZipFile(archive) as source:
            source.extractall(extract)
    else:
        with tarfile.open(archive, 'r:gz') as source:
            source.extractall(extract)  # The exact upstream archive was verified above.
    shutil.move(str(extract / name), release / 'android-tools')


def build(output, version):
    platform_key = (platform.system(), platform.machine())
    label, scrcpy_platform, extension, checksum = TOOLS[platform_key]
    name = f'AtlantaFly-{version}-{label}'
    with tempfile.TemporaryDirectory(prefix='atlanta-build-') as workspace:
        work = Path(workspace)
        build_output = work / 'dist'
        subprocess.run([
            sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--windowed',
            '--name', 'AtlantaFly', '--distpath', str(build_output),
            '--workpath', str(work / 'build'), '--specpath', str(work),
            '--osx-bundle-identifier', 'io.github.misha024.atlantafly',
            '--add-data', f'{ROOT / "reliability/adaptive-arrival-intervals-pilot.js"}:.',
            '--add-data', f'{SOURCES / "cadence.js"}:.',
            '--add-data', f'{SOURCES / "samsung-height-bands.js"}:.',
            '--add-data', f'{ROOT / "reliability/android-acceptance/pixel8-calibration.json"}:.',
            str(SOURCES / 'android_panel.py'),
        ], check=True, cwd=ROOT)
        release = work / name
        release.mkdir()
        mac = platform_key[0] == 'Darwin'
        if mac:
            shutil.move(str(build_output / 'AtlantaFly.app'), release)
            executable = release / 'AtlantaFly.app/Contents/MacOS/AtlantaFly'
        else:
            for entry in (build_output / 'AtlantaFly').iterdir():
                shutil.move(str(entry), release)
            executable = release / 'AtlantaFly.exe'
        unpack_tools(work, release, scrcpy_platform, extension, checksum)
        shutil.copy(ROOT / 'README.md', release)
        shutil.copy(ROOT / 'packaging/THIRD_PARTY.md', release)
        subprocess.run([str(executable), '--smoke-test'], check=True, timeout=45)
        archive = output / f'{name}.zip'
        if mac:
            subprocess.run(['ditto', '-c', '-k', '--sequesterRsrc', '--keepParent',
                            str(release), str(archive)], check=True)
        else:
            shutil.make_archive(str(archive.with_suffix('')), 'zip', work, name)
        sha256 = hashlib.sha256(archive.read_bytes()).hexdigest()
        archive.with_suffix('.zip.sha256').write_text(f'{sha256}  {archive.name}\n', encoding='ascii', newline='\n')
        print(archive)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=ROOT / 'dist/releases')
    parser.add_argument('--version', default='v1.0.10')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    build(args.output.resolve(), args.version)
