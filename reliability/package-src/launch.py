"""Start the installed pilot using the authorized, visible Telegram WebView."""
from contextlib import contextmanager
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

ROOT=Path(__file__).resolve().parent

def select_device(requested):
    lines=subprocess.check_output(['adb','devices'],text=True).splitlines()[1:]
    online=[line.split()[0] for line in lines if line.split()[1:]==['device']]
    if requested in online:return requested
    if not requested and len(online)==1:return online[0]
    raise RuntimeError(f'Укажите подключённое устройство через --serial. Доступны {online}')

def find_server():
    options=[os.environ.get('ATLANTA_SCRCPY_SERVER'),ROOT/'scrcpy-server']
    if executable := shutil.which('scrcpy'):
        binary_dir = Path(executable).resolve().parent
        options.extend([binary_dir/'scrcpy-server', binary_dir.parent/'share/scrcpy/scrcpy-server'])
    if shutil.which('brew'):
        brew=subprocess.run(['brew','--prefix','scrcpy'],capture_output=True,text=True)
        if brew.returncode==0:options.append(Path(brew.stdout.strip())/'share/scrcpy/scrcpy-server')
    for candidate in options:
        if candidate and Path(candidate).is_file() and zipfile.is_zipfile(candidate):
            return str(Path(candidate).resolve())
    raise RuntimeError('Укажите путь к scrcpy-server 5.0.1 через ATLANTA_SCRCPY_SERVER')

class TelegramWebViewUnavailable(RuntimeError):
    pass


TELEGRAM_PACKAGES = ('org.telegram.messenger.web', 'org.telegram.messenger')


def open_game(adb):
    for package in TELEGRAM_PACKAGES:
        result = subprocess.run(adb + [
            'shell', 'am start -a android.intent.action.VIEW '
            f'-d "https://t.me/AtlantaVPN_bot/?startapp" -p {package}',
        ], capture_output=True, text=True, timeout=5)
        if result.returncode == 0 and 'Error' not in result.stdout + result.stderr:
            return
    raise RuntimeError('Установите Telegram на выбранном Android и войдите в аккаунт.')


@contextmanager
def forwarding(adb):
    sockets=subprocess.check_output(adb+['shell','cat','/proc/net/unix'],text=True)
    for package in TELEGRAM_PACKAGES:
        pid=subprocess.run(adb+['shell','pidof','-s',package],capture_output=True,text=True).stdout.strip()
        name='webview_devtools_remote_'+pid
        if pid.isdigit() and any(line.endswith('@'+name) for line in sockets.splitlines()):break
    else:raise TelegramWebViewUnavailable('Включите Enable WebView Debug в Telegram, затем закройте и снова откройте Atlanta Fly.')
    port=subprocess.check_output(adb+['forward','tcp:0','localabstract:'+name],text=True).strip()
    try:yield port
    finally:subprocess.run(adb+['forward','--remove','tcp:'+port],check=False)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--serial',default=os.environ.get('ANDROID_SERIAL'))
    parser.add_argument('--check',action='store_true',help='Проверить подключение без касаний')
    opts=parser.parse_args()
    serial=select_device(opts.serial)
    jar=find_server()
    with forwarding(['adb','-s',serial]) as port:
        os.environ.update(ANDROID_SERIAL=serial,ATLANTA_DEBUG_PORT=port,ATLANTA_SCRCPY_SERVER=jar)
        from cdp import connect,evaluate
        ws=connect()
        try:
            if not evaluate(ws,"location.hostname==='atlanta-fly.com' && Boolean(document.querySelector('.home__hero,.game__field,button.action-button'))"):
                raise RuntimeError('Интерфейс Atlanta Fly ещё не загрузился')
        finally:ws.close()
        if opts.check:print('Telegram WebView готов');return
        subprocess.run([sys.executable,str(ROOT/'flight.py'),'start'],check=True)

if __name__=='__main__':main()
