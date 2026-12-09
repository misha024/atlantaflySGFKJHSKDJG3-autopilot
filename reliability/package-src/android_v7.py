"""Run the v7 flight controller in the visible Telegram Mini App."""
import argparse
from contextlib import ExitStack, closing, contextmanager
import itertools
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import tempfile
import time

from websocket import WebSocketTimeoutException

from cdp import GameWebViewUnavailable, connect, evaluate
from launch import TelegramWebViewUnavailable, find_server, forwarding, open_game, select_device
from touch_bridge import TouchBridge

RESOURCE_DIR = Path(__file__).resolve().parent
PILOT = RESOURCE_DIR / 'pilot.js'
if not PILOT.is_file():
    PILOT = RESOURCE_DIR.parents[1] / 'dist/AtlantaFlyAuto-local-prebuild-v7/pilot.js'
READY = "Boolean(document.querySelector('.home__hero,.game__field,button.action-button'))"
RETRY = """(() => {
    const retry = [...document.querySelectorAll('button.action-button')]
        .find(button => button.textContent.trim() === 'В полёт!');
    if (!retry || !window.__atlantaV7FreeRun) return false;
    retry.click();
    return true;
})()"""
MODE_LABELS = {'free': 'Свободный', 'prize': 'Рейтинговый'}
HOME = """(() => {
    const home = [...document.querySelectorAll('button')]
        .find(button => button.textContent.trim() === 'На главную');
    if (!home) return false;
    home.click();
    return true;
})()"""
MODE = """(() => {
    const visited = new Set();
    function find(node) {
        if (!node || visited.has(node)) return null;
        visited.add(node);
        const component = node.component;
        if (component?.type?.__name === 'FlightView') return component.props.mode;
        return find(component?.subTree)
            ?? (Array.isArray(node.children) ? node.children.map(find).find(Boolean) : null)
            ?? find(node.ssContent);
    }
    return find(document.querySelector('#app')?._vnode);
})()"""
STATUS = """(({running, score, frames, result, error, reached, mode}) =>
    ({running, score, frames, result, error, reached, mode}))(window.__atlantaPilot)"""


def goal(value):
    if not re.fullmatch(r'[0-9]{1,4}', value) or not 1 <= int(value) <= 5001:
        raise argparse.ArgumentTypeError('Введите целое число от 1 до 5001')
    return int(value)


class FlightStopped(KeyboardInterrupt):
    pass


def check_stop(stop):
    if stop and stop.is_set():
        raise FlightStopped()


def choose_mode(js, mode, stop=None):
    if not js("Boolean(document.querySelector('.home__hero'))"):
        if not js(HOME):
            raise RuntimeError('Откройте главный экран Atlanta Fly в Telegram')
    card = f'.mode-card--{mode}'
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        check_stop(stop)
        if js(f"""(() => {{
            const card = document.querySelector({json.dumps(card)});
            if (!card || card.disabled) return false;
            if (card.getAttribute('aria-pressed') === 'true') return true;
            card.click();
            return false;
        }})()"""):
            return
        time.sleep(.15)
    raise RuntimeError(f'Режим «{MODE_LABELS[mode]}» недоступен на главном экране')


class FlightConnection:
    def __init__(self, socket, touch, stop=None):
        self.socket, self.touch = socket, touch
        self.ids = itertools.count(1)
        self.stop = stop
        self.input_enabled = True
        socket.settimeout(.1)

    def receive(self):
        check_stop(self.stop)
        try:
            event = json.loads(self.socket.recv())
        except WebSocketTimeoutException:
            return {}
        if event.get('method') == 'Runtime.bindingCalled':
            binding = event['params']
            if self.input_enabled and binding['name'] == 'pilotInput' and binding['payload'] == 'tap':
                self.touch.tap()
        return event

    def call(self, method, **params):
        ident = next(self.ids)
        self.socket.send(json.dumps(dict(id=ident, method=method, params=params)))
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            response = self.receive()
            if response.get('id') != ident:
                continue
            result = response.get('result', {})
            if response.get('error') or 'exceptionDetails' in result:
                raise RuntimeError(f'Ошибка CDP {method}')
            return result.get('result', {}).get('value')
        raise TimeoutError(f'Истекло время ожидания CDP {method}')

    def js(self, expression):
        return self.call('Runtime.evaluate', expression=expression, returnByValue=True)


def android_pilot(target, delays, mode="free"):
    # Apply the Android hooks in memory so the released v7 build remains reproducible.
    source = PILOT.read_text()
    hooks = {
        'let maxDelay = 1;': f'let maxDelay = {max(delays, default=1)};',
        'state.responses.push([pending.ms, ms,': 'state.responses.push([pending.ms, performance.now(),',
        'let received = 0;': f'let received = {len(delays)};',
        '[0, 1, 1, 1, 1];': f'{[0] + [1 + delays.count(i) for i in range(1, 5)]};',
        'if (score) state.score = Number(score.textContent.trim()) || 0;': f"""
            if (state.mode !== {json.dumps(mode)}) {{
                state.mode = {MODE};
                if (state.mode && state.mode !== {json.dumps(mode)}) throw Error('Игра запустила другой режим');
            }}
            if (score && /^\\d+$/.test(score.textContent.trim())) {{
                state.score = Number(score.textContent.trim());
                if (state.mode === {json.dumps(mode)} && state.score === {target} && !state.reached) {{
                    state.reached = {{score: state.score, previous: state.previousScore, ms}};
                    state.finish = true;
                }}
                state.previousScore = state.score;
            }}""",
        'if (!state.finish && fresh && !pending)': f"if (state.mode === {json.dumps(mode)} && !state.finish && fresh && !pending)",
    }
    for original, replacement in hooks.items():
        if source.count(original) != 1:
            raise RuntimeError('Исходник контроллера отличается от v7')
        source = source.replace(original, replacement)
    return source


def fly(connection, target, attempt, output, delays, mode, report):
    stop = connection.stop
    connection.input_enabled = True
    try:
        connection.js(android_pilot(target, delays, mode))
        retrying = mode == 'free' and attempt > 1 and connection.js(RETRY)
        if not retrying:
            choose_mode(connection.js, mode, connection.stop)
            if not connection.js(f"""(() => {{
                const card = document.querySelector('.mode-card--{mode}');
                const hero = document.querySelector('.home__hero');
                if (!hero || card?.getAttribute('aria-pressed') !== 'true') return false;
                hero.click();
                return true;
            }})()"""):
                raise RuntimeError('Не удалось начать заезд в выбранном режиме')
        deadline = time.monotonic() + 20
        previous_frames = None
        highest = -1
        confirmed = False
        captured = False
        while time.monotonic() < deadline:
            status = connection.js(STATUS)
            if status.get('error'):
                raise RuntimeError(status['error'])
            if status['frames'] != previous_frames:
                deadline = time.monotonic() + 20
                previous_frames = status['frames']
            if status['score'] > highest:
                highest = status['score']
                print(f'Попытка {attempt} · игровой счёт {highest}/{target}', flush=True)
                report(score=highest, attempt=attempt)
            if not confirmed and status.get('mode') == mode:
                if mode == 'free':
                    connection.js('window.__atlantaV7FreeRun = true')
                report(confirmed_mode=MODE_LABELS[mode])
                confirmed = True
            if status.get('reached') and not captured:
                capture(connection, output / 'counter.png')
                captured = True
            if not status['running']:
                if status.get('result') is None:
                    raise RuntimeError('Заезд завершился без игрового результата')
                trace = connection.js("""(({responses, contacts, samples, course}) =>
                    ({responses, contacts, samples, course}))(window.__atlantaPilot)""")
                measured = [round(row[2] * 60) for row in trace['responses']]
                observed_ms = [row[1] - row[0] for row in trace['responses']]
                if observed_ms:
                    print(f'Команда → изменение траектории в WebView: '
                          f'медиана {statistics.median(observed_ms):.1f} мс, '
                          f'диапазон {min(observed_ms):.1f}–{max(observed_ms):.1f} мс '
                          f'({len(observed_ms)} измерений)', flush=True)
                (output / f'{attempt}.json').write_text(json.dumps({
                    'target': target, 'status': status, 'delay_ticks': measured, **trace
                }))
                if status.get('reached'):
                    capture(connection, output / 'result.png')
                return status, measured
            connection.receive()
        raise TimeoutError('20 секунд без новых кадров игры')
    finally:
        connection.input_enabled = False
        connection.stop = None
        try:
            connection.js('window.__atlantaPilot?.stop()')
        finally:
            connection.stop = stop


def capture(connection, path):
    screenshot = subprocess.check_output(
        connection.touch.adb + ['exec-out', 'screencap', '-p'], timeout=10)
    path.write_bytes(screenshot)


@contextmanager
def game_connection(adb, stop, report):
    deadline = time.monotonic() + 25
    reopen_after = time.monotonic() + 1
    opened = False
    while True:
        check_stop(stop)
        with ExitStack() as stack:
            try:
                port = stack.enter_context(forwarding(adb))
                os.environ['ATLANTA_DEBUG_PORT'] = port
                socket = stack.enter_context(closing(connect()))
            except (GameWebViewUnavailable, TelegramWebViewUnavailable, OSError) as error:
                if time.monotonic() >= deadline:
                    if isinstance(error, OSError):
                        raise RuntimeError('Нет соединения с WebView Telegram. Проверьте подключение Android.') from error
                    raise
                if not opened and time.monotonic() >= reopen_after:
                    report(message='Открываю Atlanta Fly в Telegram…')
                    open_game(adb)
                    opened = True
            else:
                report(message='Жду загрузки Atlanta Fly…')
                while not evaluate(socket, READY):
                    check_stop(stop)
                    if time.monotonic() >= deadline:
                        raise RuntimeError('Atlanta Fly открыта, но не загрузилась. Проверьте интернет на Android и откройте Mini App заново.')
                    time.sleep(.25)
                yield socket
                return
        time.sleep(.25)


def main(argv=None, *, report=lambda **fields: None, stop=None):
    parser = argparse.ArgumentParser(description='Atlanta Fly v7 на Android')
    parser.add_argument('target', type=goal, nargs='?')
    parser.add_argument('--mode', choices=MODE_LABELS, default='free')
    parser.add_argument('--select-mode', action='store_true', help='Выбрать режим без запуска')
    parser.add_argument('--serial', default=os.environ.get('ANDROID_SERIAL'))
    parser.add_argument('--check-goal', action='store_true', help='Проверить ввод без запуска')
    parser.add_argument('--max-attempts', type=int)
    parser.add_argument('--calibration', type=Path, help='JSON короткого заезда на том же устройстве')
    args = parser.parse_args(argv)
    target = args.target
    if not args.select_mode and target is None:
        target = goal(input('Цель (труб): ').strip())
    if args.max_attempts is not None and args.max_attempts < 1:
        parser.error('--max-attempts должен быть положительным')
    if target is not None:
        print(f'Цель принята: {target}', flush=True)
    if args.check_goal:
        return 0
    delays = []
    if args.calibration:
        samples = json.loads(args.calibration.read_text())['delay_ticks']
        delays = [sample for sample in samples if type(sample) is int and 1 <= sample <= 4][-360:]
    serial = select_device(args.serial)
    os.environ['ANDROID_SERIAL'] = serial
    if not args.select_mode:
        os.environ['ATLANTA_SCRCPY_SERVER'] = find_server()
    with game_connection(['adb', '-s', serial], stop, report) as socket:
        if evaluate(socket, "Boolean(document.querySelector('.game__pause'))"):
            raise RuntimeError('Откройте главный экран перед запуском новой серии')
        if args.select_mode:
            choose_mode(lambda expression: evaluate(socket, expression), args.mode, stop)
            report(confirmed_mode=MODE_LABELS[args.mode])
            print(f'Выбран режим «{MODE_LABELS[args.mode]}»', flush=True)
            return 0
        check_stop(stop)
        touch = TouchBridge()
        try:
            connection = FlightConnection(socket, touch, stop)
            connection.call('Runtime.addBinding', name='pilotInput')
            output = Path(tempfile.mkdtemp(prefix='atlanta-android-v7-'))
            print(f'Журнал и снимок: {output}', flush=True)
            report(output=output)
            best = 0
            for attempt in itertools.count(1):
                status, measured = fly(connection, target, attempt, output, delays, args.mode, report)
                best = max(best, status['result'])
                print(f'Результат попытки {attempt} · {status["result"]} · лучший {best}', flush=True)
                report(result=status['result'], best=best)
                if status.get('reached'):
                    print(f'Цель {target} достигнута. Снимок счётчика: {output / "counter.png"}', flush=True)
                    return 0
                if args.mode == 'prize' or attempt == args.max_attempts:
                    return 2
                delays = (delays + [sample for sample in measured if 1 <= sample <= 4])[-360:]
        finally:
            touch.close()


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except (RuntimeError, ValueError, OSError, argparse.ArgumentTypeError, EOFError) as error:
        raise SystemExit(str(error))
