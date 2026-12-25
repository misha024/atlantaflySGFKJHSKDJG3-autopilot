"""Open an interactive Android screen and run one flight series at a time."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess

from android_v7 import MAX_GOAL, goal, main as flight, uses_samsung_profile
from launch import select_device

CALIBRATION = Path(__file__).resolve().with_name('pixel8-calibration.json')
if not CALIBRATION.is_file():
    CALIBRATION = Path(__file__).resolve().parents[1] / 'android-acceptance/pixel8-calibration.json'


def screen(scrcpy, serial):
    video = ['--max-size=1280', '--max-fps=30'] if uses_samsung_profile(serial) else ['--max-fps=60']
    return subprocess.Popen([
        scrcpy, '--serial', serial, '--verbosity=warn', '--no-audio', '--video-buffer=0', *video,
        '--window-height=760', '--window-title=Atlanta Fly · экран Android',
    ], start_new_session=True)


def device_calibration(serial, calibration=None):
    if calibration is None and serial.startswith('emulator-'):
        avd = subprocess.check_output(['adb', '-s', serial, 'emu', 'avd', 'name'], text=True)
        if avd.splitlines()[:1] == ['Pixel_8'] and CALIBRATION.is_file():
            calibration = CALIBRATION
    return calibration


def main():
    parser = argparse.ArgumentParser(description='Экран Android и автопилот Atlanta Fly v7')
    parser.add_argument('--serial', default=os.environ.get('ANDROID_SERIAL'))
    parser.add_argument('--calibration', type=Path)
    parser.add_argument('--max-attempts', type=int)
    args = parser.parse_args()
    scrcpy = shutil.which('scrcpy')
    if scrcpy is None:
        parser.error('Для показа экрана нужна команда scrcpy')
    serial = select_device(args.serial)
    flight_args = ['--serial', serial]
    calibration = device_calibration(serial, args.calibration)
    if calibration:
        flight_args += ['--calibration', str(calibration)]
    if args.max_attempts is not None:
        if args.max_attempts < 1:
            parser.error('--max-attempts должен быть положительным')
        flight_args += ['--max-attempts', str(args.max_attempts)]

    mirror = screen(scrcpy, serial)
    try:
        print('Управляйте Android мышью и клавиатурой в окне scrcpy.')
        print('Смените аккаунт в Telegram при необходимости и откройте Atlanta Fly.')
        print('После запуска смотрите полёт в окне, а счёт — здесь. Ctrl+C останавливает серию.')
        while True:
            try:
                entry = input(f'\nЦель (1–{MAX_GOAL}, Enter для выхода): ').strip()
            except (EOFError, KeyboardInterrupt):
                return
            if not entry:
                return
            try:
                target = goal(entry)
            except argparse.ArgumentTypeError as error:
                print(error, flush=True)
                continue
            if mirror.poll() is not None:
                mirror = screen(scrcpy, serial)
            try:
                flight([str(target), *flight_args])
            except KeyboardInterrupt:
                print('\nСерия остановлена.', flush=True)
            except (RuntimeError, ValueError, OSError) as error:
                print(f'Ошибка запуска или полёта: {error}', flush=True)
    finally:
        if mirror.poll() is None:
            mirror.terminate()
            try:
                mirror.wait(timeout=3)
            except subprocess.TimeoutExpired:
                mirror.kill()
                mirror.wait()


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
