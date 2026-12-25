"""Run the v7 flight controller in the visible Telegram Mini App."""
import argparse
import hashlib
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
PILOT = RESOURCE_DIR / 'adaptive-arrival-intervals-pilot.js'
if not PILOT.is_file():
    PILOT = RESOURCE_DIR.parent / PILOT.name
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
    ({running, score, frames, result, error, reached, mode,
      home: Boolean(document.querySelector('.home__hero')) && !document.querySelector('.game__pause')}))(window.__atlantaPilot)"""


MAX_GOAL = 10001
SAMSUNG_SERIAL_SHA256 = '757b7106aa46814c0c809bdff2397bae72382ad08a3fe6f3e45af0dbaad4a2f0'
SAMSUNG_FIRST_DELAY = 1
SAMSUNG_LAST_DELAY = 4
SAMSUNG_MAX_SAMPLE = 12


def uses_samsung_profile(serial):
    return hashlib.sha256(serial.encode()).hexdigest() == SAMSUNG_SERIAL_SHA256


def goal(value):
    if not re.fullmatch(rf'[0-9]{{1,{len(str(MAX_GOAL))}}}', value) or not 1 <= int(value) <= MAX_GOAL:
        raise argparse.ArgumentTypeError(f'Введите целое число от 1 до {MAX_GOAL}')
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


def apply_pilot_hooks(source, hooks):
    for original, replacement in hooks.items():
        if source.count(original) != 1:
            raise RuntimeError('Исходник контроллера отличается от v7')
        source = source.replace(original, replacement)
    return source


def pilot_source():
    source = PILOT.read_text(encoding='utf-8')
    cadence = (RESOURCE_DIR / 'cadence.js').read_text(encoding='utf-8')
    return apply_pilot_hooks(source, {
        'const cachedMargins = new Float64Array(LAST_DELAY);':
            'const cachedMargins = new Float64Array(LAST_DELAY);\n    const cachedIntervals = new Int32Array(LAST_DELAY);',
        'const room = new Float64Array(HORIZON + 1);':
            f'const room = new Float64Array(HORIZON + 1);\n{cadence}',
        'function heightBands(margin, spread, phase) {':
            'function heightBands(margin, spread, phase, minInterval) {',
        'if (cachedMargins[spread] === margin) return bands;':
            'if (cachedMargins[spread] === margin && cachedIntervals[spread] === minInterval) return bands;',
        'cachedMargins[spread] = margin;':
            'cachedMargins[spread] = margin;\n        cachedIntervals[spread] = minInterval;',
        'if (n < 4 + spread) continue;': 'if (n < minInterval + spread) continue;',
        'function solve(y, velocity, margin, firstDelay, spread, phase) {':
            'function solve(y, velocity, margin, firstDelay, spread, phase, minInterval = 4) {',
        'const bands = heightBands(margin, spread, phase);': """const bands = heightBands(margin, spread, phase, minInterval);
        const firstStep = minInterval > 4 && lastFlapFrame !== null
            ? Math.max(0, lastFlapFrame + minInterval - frameIndex - firstDelay) : 0;
        const firstWindowEnd = firstStep + firstDelay + spread;""",
        'if (k >= firstDelay + spread) {': 'if (k >= firstWindowEnd) {',
        'let plannedFrame = null;': 'let plannedFrame = null;\n    let lastFlapFrame = null;\n    let preferredFlapFrame = null;',
        'if (flapped || (pending': """if (flapped) {
                        lastFlapFrame = frameIndex - 1;
                        preferredFlapFrame = lastFlapFrame + preferredFlapInterval(active, y, lastFlapFrame);
                    }
                    if (flapped || (pending""",
        'for (let k = 0; k <= 64; k++) {': 'let k = 0;\n        for (; k <= 64; k++) {',
        'return {step: bestStep, clearance: bestRoom, margin, spread};': """if (minInterval > 4 && preferredFlapFrame !== null && bestRoom >= 0) {
            const preferredStep = preferredFlapFrame - frameIndex - firstDelay - spread / 2;
            const lastStep = Math.min(k, 64) - firstDelay - spread;
            const choice = chooseCadence(room, bestStep, bestRoom, firstStep, lastStep, firstDelay, spread, preferredStep);
            return {...choice, margin, spread, minInterval};
        }
        return {step: bestStep, clearance: bestRoom, margin, spread};""",
        'fillBounds(pipes);': """fillBounds(pipes);
        const paced = solve(y, velocity, 6, 1, maxDelay - 1, phase, COMFORT_INTERVAL);
        if (paced.clearance >= 0) return paced;
        const relaxed = solve(y, velocity, 4, 1, maxDelay - 1, phase, SHORT_CORRECTION_INTERVAL);
        if (relaxed.clearance >= 0) return relaxed;""",
    })


def samsung_pilot_source(source):
    # Keep one reachable interval per tick to reduce work on the WebView's frame callback.
    helpers = source.index('    function addBand(')
    room = source.index('    const room =', helpers)
    bands = source.index('    // Keep every connected interval', room)
    solve = source.index('    function solve(', bands)
    height_bands = (RESOURCE_DIR / 'samsung-height-bands.js').read_text(encoding='utf-8')
    return source[:helpers] + source[room:bands] + height_bands + '\n' + source[solve:]


def android_pilot(target, delays, mode="free", *, samsung=False):
    # Apply the Android hooks in memory so the released v7 build remains reproducible.
    last_sample = SAMSUNG_MAX_SAMPLE if samsung else 4
    hooks = {
        'let maxDelay = 1;': f'let maxDelay = {max(delays, default=1)};',
        'state.responses.push([pending.ms, ms,': 'state.responses.push([pending.ms, performance.now(),',
        'let received = 0;': f'let received = {len(delays)};',
        '[0, 1, 1, 1, 1];': f'{[0] + [1 + delays.count(i) for i in range(1, last_sample + 1)]};',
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
    if not samsung:
        return apply_pilot_hooks(pilot_source(), hooks)

    hooks.update({
        'const LAST_DELAY = 4;': f'const LAST_DELAY = {SAMSUNG_MAX_SAMPLE};',
        'const LATENCY_WARMUP = 32;': '',
        'let received = 0;': '',
        'received++;': '',
        'let maxDelay = 1;': f'const maxDelay = {SAMSUNG_LAST_DELAY};',
        'maxDelay = Math.max(maxDelay, measuredDelay);': '',
        'const delay = received < LATENCY_WARMUP\n                        ? LAST_DELAY : Math.min(LAST_DELAY, Math.max(2, maxDelay));':
            'const delay = maxDelay;',
        'solve(y, velocity, margin, 1, maxDelay - 1, phase)':
            f'solve(y, velocity, margin, {SAMSUNG_FIRST_DELAY}, maxDelay - {SAMSUNG_FIRST_DELAY}, phase)',
        'let first = 1; first <= maxDelay': f'let first = {SAMSUNG_FIRST_DELAY}; first <= maxDelay',
        '[8, 4, 1, -3]': '[6, 0]',
        '[0, -4, -8, -16]': '[-8]',
        'for (const {first, spread} of candidates)': 'for (const {first, spread} of candidates.slice(0, 7))',
        'const noteContact = event => {': '''const renderSheet = new CSSStyleSheet();
    renderSheet.replaceSync(`
        .flight-scene__panorama { filter: none !important; }
        .flight-scene__particle, .flight-scene__snowfall { visibility: hidden !important; }
        .flight-scene__pickup-ring { box-shadow: none !important; }
    `);
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, renderSheet];
    const noteContact = event => {
        if (pending && event.isTrusted && event.pointerType === 'touch') pending.contact = true;''',
        "state.stop=()=>{state.running=false;document.removeEventListener('pointerdown',noteContact,true);};":
            '''state.stop = () => {
        state.running = false;
        document.removeEventListener('pointerdown', noteContact, true);
        document.adoptedStyleSheets = document.adoptedStyleSheets.filter(sheet => sheet !== renderSheet);
    };''',
        'if (flapped || (pending': 'if ((flapped && (!pending || pending.contact)) || (pending',
        'if (flapped && pending) {': 'if (flapped && pending?.contact) {',
    })
    source = samsung_pilot_source(PILOT.read_text(encoding='utf-8'))
    return apply_pilot_hooks(source, hooks)


def fly(connection, target, attempt, output, delays, mode, report, *, serial):
    stop = connection.stop
    connection.input_enabled = True
    try:
        connection.js(android_pilot(target, delays, mode, samsung=uses_samsung_profile(serial)))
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
        highest = -1
        confirmed = False
        captured = False
        while True:
            status = connection.js(STATUS)
            if status.get('error'):
                raise RuntimeError(status['error'])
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
            returned_home = mode == 'free' and confirmed and status['home']
            if not status['running'] or returned_home:
                if status.get('result') is None and not returned_home:
                    raise RuntimeError('Заезд завершился без игрового результата')
                trace = connection.js("""(({responses, contacts, samples, course, planRoundTrips}) =>
                    ({responses, contacts, samples, course, planRoundTrips}))(window.__atlantaPilot)""")
                measured = [round(row[2] * 60) for row in trace['responses']]
                observed_ms = [row[1] - row[0] for row in trace['responses']]
                if observed_ms:
                    print(f'Команда → изменение траектории в WebView: '
                          f'медиана {statistics.median(observed_ms):.1f} мс, '
                          f'диапазон {min(observed_ms):.1f}–{max(observed_ms):.1f} мс '
                          f'({len(observed_ms)} измерений)', flush=True)
                (output / f'{attempt}.json').write_text(json.dumps({
                    'serial': serial, 'target': target, 'status': status, 'delay_ticks': measured, **trace
                }))
                if status.get('reached') and status.get('result') is not None:
                    capture(connection, output / 'result.png')
                return status, measured
            connection.receive()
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
    serial = select_device(args.serial)
    last_sample = SAMSUNG_MAX_SAMPLE if uses_samsung_profile(serial) else 4
    delays = []
    if args.calibration:
        samples = json.loads(args.calibration.read_text())['delay_ticks']
        delays = [sample for sample in samples if type(sample) is int and 1 <= sample <= last_sample][-360:]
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
                status, measured = fly(connection, target, attempt, output, delays, args.mode, report, serial=serial)
                result = status['result']
                if result is None:
                    result = status['score']
                    print(f'Игра вернулась на главный экран. Последний счёт · {result}', flush=True)
                best = max(best, result)
                print(f'Результат попытки {attempt} · {result} · лучший {best}', flush=True)
                report(result=result, best=best)
                if status.get('reached'):
                    print(f'Цель {target} достигнута. Снимок счётчика: {output / "counter.png"}', flush=True)
                    return 0
                if args.mode == 'prize' or attempt == args.max_attempts:
                    return 2
                delays = (delays + [sample for sample in measured if 1 <= sample <= last_sample])[-360:]
        finally:
            touch.close()


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except (RuntimeError, ValueError, OSError, argparse.ArgumentTypeError, EOFError) as error:
        raise SystemExit(str(error))
