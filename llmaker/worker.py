"""Native Qt application's owned parser worker. Stdio only; no web server.

The Qt parent owns this process and closes its stdin on exit. An EOF cancels
the scan and joins its worker. The Windows launcher also uses a kill-on-close
job so a parent crash cannot leave a hidden parser behind.
"""
import json
import sys
import threading
from pathlib import Path

from .engine import Engine
from .mo2 import detect_instance


def run():
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stdin.reconfigure(encoding='utf-8')
    engine = Engine(Path(__file__).resolve().parents[1] / 'workspace')
    output_lock = threading.Lock()

    def emit(value):
        with output_lock:
            print(json.dumps(value, ensure_ascii=True), flush=True)

    engine.on_change = lambda state: emit({'event': 'state', 'result': state})
    source = None
    try:
        source = {'instance': detect_instance()}
        engine.start_scan(source)
    except (ValueError, OSError) as exc:
        engine.status.update(phase='error', message=str(exc))
        engine.notify(str(exc))
    try:
        for line in sys.stdin:
            request = {}
            try:
                if len(line) > 4 * 1024 * 1024:
                    raise ValueError('Request too large')
                request = json.loads(line)
                op, args = request['op'], request.get('args', {})
                with engine.lock:
                    if op in ('rule', 'undo', 'discard', 'load', 'save') and args.get('revision') != engine.revision:
                        raise ValueError('The draft changed. Reload the record before applying this edit.')
                    if op == 'state':
                        result = engine.summary()
                    elif op == 'scan':
                        if source is None:
                            raise ValueError('Launch LL Maker from Mod Organizer 2.')
                        result = engine.start_scan(source)
                    elif op == 'cancel':
                        engine.cancel.set()
                        result = {'message': 'Cancellation requested'}
                    elif op == 'catalog':
                        result = engine.catalog(args.get('kind', 'WEAP'), args.get('query', ''), max(0, int(args.get('offset', 0))))
                    elif op == 'detail':
                        result = engine.detail(args['key'])
                    elif op == 'rule':
                        result = engine.set_rule(args['key'], args['rule'])
                    elif op == 'preview':
                        result = engine.preview()
                    elif op == 'eligibility':
                        result = engine.eligibility(args['key'], args['level'])
                    elif op == 'save':
                        result = engine.save()
                    elif op == 'load':
                        result = engine.load()
                    elif op == 'undo':
                        result = engine.undo_rule()
                    elif op == 'discard':
                        result = engine.discard()
                    elif op == 'export':
                        result = engine.export(args['revision'])
                    else:
                        raise ValueError('Unknown operation')
                emit({'id': request.get('id'), 'result': result})
            except Exception as exc:
                emit({'id': request.get('id'), 'error': str(exc)})
    finally:
        engine.on_change = None
        engine.close()


if __name__ == '__main__':
    run()
