"""Desktop controls for the Atlanta Fly Android pilot."""
import argparse
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import ttk

from android_console import CALIBRATION, device_calibration, screen
from android_v7 import MAX_GOAL, MODE_LABELS, PILOT, android_pilot, goal, main as flight
from launch import find_server


class Panel:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.stop_requested = threading.Event()
        self.busy = False
        self.closing = False
        self.mirror = None
        self.output = None
        self.serial = tk.StringVar()
        self.target = tk.StringVar(value='50')
        self.mode = tk.StringVar(value=MODE_LABELS['free'])
        self.score = tk.StringVar(value='—')
        self.detail = tk.StringVar()
        self.status = tk.StringVar(value='Откройте экран Android и войдите в нужный аккаунт Telegram.')
        root.title('Atlanta Fly')
        root.minsize(480, 305)
        root.columnconfigure(0, weight=1)
        root.protocol('WM_DELETE_WINDOW', self.close)

        body = ttk.Frame(root, padding=18)
        body.grid(sticky='nsew')
        body.columnconfigure(1, weight=1)
        ttk.Label(body, text='Устройство').grid(row=0, column=0, sticky='w')
        self.devices = ttk.Combobox(body, textvariable=self.serial, state='readonly')
        self.devices.grid(row=0, column=1, sticky='ew', padx=8)
        self.refresh_button = ttk.Button(body, text='Обновить', command=self.refresh)
        self.refresh_button.grid(row=0, column=2, sticky='ew')
        self.mirror_button = ttk.Button(body, text='Показать экран', command=self.toggle_screen)
        self.mirror_button.grid(row=1, column=1, columnspan=2, sticky='ew', pady=(8, 14))

        ttk.Label(body, text='Режим').grid(row=2, column=0, sticky='w')
        self.modes = ttk.Combobox(body, textvariable=self.mode, values=list(MODE_LABELS.values()),
                                  state='readonly')
        self.modes.grid(row=2, column=1, sticky='ew', padx=8)
        self.apply_button = ttk.Button(body, text='Выбрать в игре', command=lambda: self.start(select=True))
        self.apply_button.grid(row=2, column=2, sticky='ew')
        ttk.Label(body, text=f'Цель (1–{MAX_GOAL})').grid(row=3, column=0, sticky='w', pady=8)
        self.goal_field = ttk.Entry(body, textvariable=self.target)
        self.goal_field.grid(row=3, column=1, columnspan=2, sticky='ew', padx=(8, 0))

        controls = ttk.Frame(body)
        controls.grid(row=4, column=0, columnspan=3, sticky='ew', pady=(0, 10))
        self.start_button = ttk.Button(controls, text='Запустить', command=self.start)
        self.start_button.pack(side='left')
        self.stop_button = ttk.Button(controls, text='Остановить', command=self.stop)
        self.stop_button.pack(side='left', padx=6)
        self.files_button = ttk.Button(controls, text='Снимки и журнал', command=self.open_output)
        self.files_button.pack(side='right')

        ttk.Separator(body).grid(row=5, column=0, columnspan=3, sticky='ew')
        ttk.Label(body, textvariable=self.score, font=('TkDefaultFont', 24)).grid(
            row=6, column=0, columnspan=3, sticky='w', pady=(8, 0))
        ttk.Label(body, textvariable=self.detail).grid(row=7, column=0, columnspan=3, sticky='w')
        ttk.Label(body, textvariable=self.status, wraplength=440).grid(
            row=8, column=0, columnspan=3, sticky='w', pady=(6, 0))
        self.refresh()
        self.poll()

    def refresh(self):
        try:
            rows = subprocess.check_output(['adb', 'devices'], text=True, timeout=3).splitlines()[1:]
            devices = [line.split()[0] for line in rows if line.split()[1:] == ['device']]
            self.devices['values'] = devices
            if self.serial.get() not in devices:
                self.serial.set(devices[0] if devices else '')
            if not devices:
                self.status.set('Запустите эмулятор или подключите Android с отладкой по USB.')
        except (OSError, subprocess.SubprocessError) as error:
            self.devices['values'] = []
            self.serial.set('')
            self.status.set(f'Не удалось получить устройства через adb. {error}')
        self.update_controls()

    def toggle_screen(self):
        if self.mirror and self.mirror.poll() is None:
            self.mirror.terminate()
            return
        try:
            scrcpy = shutil.which('scrcpy')
            if scrcpy is None:
                raise RuntimeError('Добавьте scrcpy в PATH.')
            self.mirror = screen(scrcpy, self.serial.get())
            self.status.set('Экран Android открыт. Аккаунт можно сменить в Telegram.')
            self.update_controls()
        except (OSError, RuntimeError) as error:
            self.status.set(str(error))

    def start(self, select=False):
        if self.busy or not self.serial.get():
            return
        mode = next(key for key, label in MODE_LABELS.items() if label == self.mode.get())
        target = None
        if not select:
            try:
                target = goal(self.target.get().strip())
            except argparse.ArgumentTypeError as error:
                self.status.set(str(error))
                return
            self.score.set(f'— / {target}')
            self.detail.set('')
            self.output = None
        self.busy = True
        self.stop_requested.clear()
        self.status.set('Подключение к Telegram…')
        self.update_controls()
        threading.Thread(target=self.worker, args=(self.serial.get(), mode, target), daemon=True).start()

    def worker(self, serial, mode, target):
        def report(**fields):
            self.events.put(fields)

        try:
            args = ['--serial', serial, '--mode', mode]
            if target is None:
                args.append('--select-mode')
            else:
                args.append(str(target))
                calibration = device_calibration(serial)
                if calibration:
                    args += ['--calibration', str(calibration)]
            result = flight(args, report=report, stop=self.stop_requested)
            message = 'Режим выбран в игре.' if target is None else (
                'Цель достигнута.' if result == 0 else 'Заезд завершён. Цель не достигнута.')
        except KeyboardInterrupt:
            message = 'Автопилот остановлен.'
        except Exception as error:
            message = f'Ошибка. {error}'
        report(done=message)

    def stop(self):
        self.stop_requested.set()
        self.status.set('Остановка…')
        self.update_controls()

    def poll(self):
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            if 'score' in event:
                self.score.set(f'{event["score"]} / {self.target.get().strip()}')
                self.detail.set(f'Попытка {event["attempt"]}')
            if 'message' in event:
                self.status.set(event['message'])
            if 'confirmed_mode' in event:
                self.status.set(f'Режим игры · {event["confirmed_mode"]}')
            if 'result' in event:
                self.detail.set(f'Результат · {event["result"]}     Лучший · {event["best"]}')
            if 'output' in event:
                self.output = event['output']
            if 'done' in event:
                self.busy = False
                self.status.set(event['done'])
        if self.mirror and self.mirror.poll() is not None:
            if self.mirror.returncode > 0 and not self.busy and not self.closing:
                self.status.set('scrcpy завершился с ошибкой. Проверьте подключение Android.')
            self.mirror = None
        if self.closing and not self.busy:
            self.root.destroy()
            return
        self.update_controls()
        self.root.after(100, self.poll)

    def update_controls(self):
        available = bool(self.serial.get()) and not self.busy
        for button in (self.start_button, self.apply_button):
            button.state(['!disabled'] if available else ['disabled'])
        for widget in (self.devices, self.refresh_button, self.modes, self.goal_field):
            widget.state(['disabled'] if self.busy or (self.mirror and widget in (
                self.devices, self.refresh_button)) else ['!disabled'])
        self.mirror_button.configure(text='Закрыть экран' if self.mirror else 'Показать экран')
        self.mirror_button.state(['!disabled'] if self.serial.get() else ['disabled'])
        self.stop_button.state(['!disabled'] if self.busy and not self.stop_requested.is_set() else ['disabled'])
        self.files_button.state(['!disabled'] if self.output else ['disabled'])

    def open_output(self):
        try:
            if sys.platform == 'win32':
                os.startfile(str(self.output))
            else:
                subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', str(self.output)])
        except OSError as error:
            self.status.set(str(error))

    def close(self):
        self.closing = True
        if self.mirror and self.mirror.poll() is None:
            self.mirror.terminate()
        if self.busy:
            self.stop()
        else:
            self.root.destroy()


def configure_bundled_tools():
    if not getattr(sys, 'frozen', False):
        return
    executable = Path(sys.executable).resolve()
    release_folder = executable.parents[3] if sys.platform == 'darwin' else executable.parent
    tools = release_folder / 'android-tools'
    adb = tools / ('adb.exe' if sys.platform == 'win32' else 'adb')
    if not adb.is_file():
        return
    os.environ['PATH'] = str(tools) + os.pathsep + os.environ.get('PATH', '')
    os.environ['ADB'] = str(adb)
    os.environ['SCRCPY_SERVER_PATH'] = str(tools / 'scrcpy-server')
    os.environ['ATLANTA_SCRCPY_SERVER'] = os.environ['SCRCPY_SERVER_PATH']


def smoke_test():
    assert PILOT.is_file() and CALIBRATION.is_file()
    assert goal('10001') == 10001
    assert 'function chooseCadence' in android_pilot(3, [2, 3])
    assert 'document.adoptedStyleSheets' in android_pilot(3, [2, 3], samsung=True)
    tk.Tcl().eval('info patchlevel')
    for tool in ('adb', 'scrcpy'):
        subprocess.run([tool, '--version' if tool == 'scrcpy' else 'version'],
                       stdout=subprocess.DEVNULL, check=True, timeout=10)
    find_server()


if __name__ == '__main__':
    configure_bundled_tools()
    if sys.argv[1:] == ['--smoke-test']:
        smoke_test()
        raise SystemExit(0)
    window = tk.Tk()
    if getattr(sys, 'frozen', False) and not shutil.which('adb'):
        from tkinter import messagebox
        window.withdraw()
        messagebox.showerror('Atlanta Fly', 'Папка android-tools должна лежать рядом с приложением. '
                             'Распакуйте архив целиком и запустите приложение из этой папки.')
        raise SystemExit(1)
    panel = Panel(window)
    if sys.platform == 'darwin':
        window.createcommand('tk::mac::Quit', panel.close)
    window.mainloop()
