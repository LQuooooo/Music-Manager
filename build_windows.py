"""在独立构建目录中生成 Windows 便携包，参见 README.md。"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent
APP_NAME = 'MusicManager'


def ffmpeg_path():
    path = os.environ.get('MUSIC_MANAGER_FFMPEG')
    if not path:
        import imageio_ffmpeg
        path = imageio_ffmpeg.get_ffmpeg_exe()
    return Path(path).resolve(strict=True)


def package(bundle, ffmpeg, output):
    # 只向本次构建结果添加明确需要的文件，避免带入本地配置或账号数据。
    for name in ('logo.png', 'logo.ico', 'LICENSE'):
        shutil.copyfile(ROOT / name, bundle / name)
    shutil.copyfile(ffmpeg, bundle / 'ffmpeg.exe')
    with (bundle / 'FFmpeg.txt').open('wb') as notice:
        for flag in ('-version', '-L'):
            subprocess.run([bundle / 'ffmpeg.exe', '-hide_banner', flag],
                           stdout=notice, stderr=subprocess.STDOUT, check=True)
    archive = shutil.make_archive(str(bundle.parent / 'portable'), 'zip',
                                  root_dir=bundle.parent, base_dir=bundle.name)
    output.parent.mkdir(exist_ok=True)
    os.replace(archive, output)


def main():
    if sys.platform != 'win32':
        raise SystemExit('请在 Windows 上构建')
    ffmpeg = ffmpeg_path()
    build = ROOT / 'build'
    build.mkdir(exist_ok=True)
    output = ROOT / 'dist' / f'{APP_NAME}-Windows.zip'
    # 每次使用空目录，保留用户已解压并运行过的目录，构建失败也不会破坏上次的包。
    with tempfile.TemporaryDirectory(dir=build) as temp:
        stage = Path(temp)
        subprocess.run([
            sys.executable, '-m', 'PyInstaller', '--onedir', '--windowed', '--noupx',
            '--name', APP_NAME, '--icon', ROOT / 'logo.ico',
            '--distpath', stage, '--workpath', stage / 'work', '--specpath', stage,
            '--copy-metadata', 'nicegui', '--hidden-import', 'engineio.async_drivers.asgi',
            ROOT / 'app.py',
        ], cwd=ROOT, env={**os.environ, 'PYINSTALLER_CONFIG_DIR': str(build)}, check=True)
        package(stage / APP_NAME, ffmpeg, output)
    print(f'已生成 {output}')


if __name__ == '__main__':
    main()
