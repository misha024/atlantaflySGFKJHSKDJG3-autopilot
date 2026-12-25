from contextlib import closing
import json
import os
from urllib.request import urlopen
from urllib.parse import urlsplit
from websocket import create_connection
class GameWebViewUnavailable(RuntimeError):
    pass


def connect():
    targets=json.load(urlopen(f"http://127.0.0.1:{int(os.environ['ATLANTA_DEBUG_PORT'])}/json/list",timeout=5))
    candidates=[target for target in targets if urlsplit(target['url']).hostname=='atlanta-fly.com']
    for target in candidates:
        ws=create_connection(target['webSocketDebuggerUrl'],suppress_origin=True,timeout=4)
        try:
            if evaluate(ws,"document.visibilityState==='visible'"):
                return ws
        except (OSError, RuntimeError):
            pass
        ws.close()
    raise GameWebViewUnavailable('Откройте Atlanta Fly поверх Telegram. Если появится подтверждение, нажмите Start в Telegram.')

def command(ws, method, **params):
    ws.send(json.dumps(dict(id=1, method=method, params=params)))
    while True:
        response = json.loads(ws.recv())
        if response.get('id') != 1:
            continue
        if 'error' in response:
            raise RuntimeError(f'{method}: {response["error"]["message"]}')
        return response.get('result', {})


def evaluate(ws, js):
    result = command(ws, 'Runtime.evaluate', expression=js, returnByValue=True)
    if 'exceptionDetails' in result:
        raise RuntimeError(result['exceptionDetails'].get('text'))
    return result['result'].get('value')


if __name__=='__main__':
    with closing(connect()) as ws:
        print(evaluate(ws,"[...document.scripts].filter(x=>x.src).map(x=>new URL(x.src).pathname)"))
