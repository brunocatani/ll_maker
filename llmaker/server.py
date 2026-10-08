"""Loopback-only application host. The MO2-launched process owns all file access."""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import secrets
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .engine import Engine, atomic_json

ROOT = Path(__file__).resolve().parent.parent


def run():
    parser = argparse.ArgumentParser(description='LL Maker — launch through Mod Organizer 2')
    parser.add_argument('--instance', default='D:\\FO4')
    parser.add_argument('--profile', default='')
    parser.add_argument('--workspace', default=str(ROOT / 'workspace'))
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args()
    engine = Engine(args.workspace)
    token = secrets.token_urlsafe(32)
    shutting_down = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def json_response(self, value, status=200):
            body = json.dumps(value).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(body)

        def authorized(self, query):
            supplied = self.headers.get('Authorization', '').removeprefix('Bearer ') or query.get('token', [''])[0]
            return secrets.compare_digest(supplied, token)

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(url.query)
            if self.headers.get('Host') != f'127.0.0.1:{server.server_port}':
                self.json_response({'error': 'Invalid host'}, 403)
                return
            if url.path.startswith('/api/'):
                if not self.authorized(query):
                    self.json_response({'error': 'Invalid session token'}, 403)
                    return
                try:
                    if url.path == '/api/events':
                        self.send_response(200)
                        self.send_header('Content-Type', 'text/event-stream')
                        self.send_header('Cache-Control', 'no-store')
                        self.end_headers()
                        event = threading.Event()
                        with engine.lock:
                            engine.listeners.add(event)
                        try:
                            while not shutting_down.is_set():
                                self.wfile.write(('data: ' + json.dumps(engine.summary()) + '\n\n').encode())
                                self.wfile.flush()
                                event.wait(30)
                                event.clear()
                        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                            pass
                        finally:
                            with engine.lock:
                                engine.listeners.discard(event)
                        return
                    if url.path == '/api/state':
                        self.json_response({**engine.summary(), 'defaults': {'instance': args.instance, 'profile': args.profile}})
                    elif url.path == '/api/catalog':
                        self.json_response(engine.catalog(query.get('kind', ['WEAP'])[0], query.get('query', [''])[0], max(0, int(query.get('offset', ['0'])[0]))))
                    elif url.path == '/api/detail':
                        self.json_response(engine.detail(query['key'][0]))
                    elif url.path == '/api/preview':
                        self.json_response(engine.preview())
                    elif url.path == '/api/eligibility':
                        self.json_response(engine.eligibility(query['key'][0], int(query['level'][0])))
                    else:
                        self.json_response({'error': 'Unknown endpoint'}, 404)
                except (ValueError, KeyError, OSError) as exc:
                    self.json_response({'error': str(exc)}, 400)
                return
            static = {'/': 'index.html', '/app.js': 'app.js', '/style.css': 'style.css'}
            if url.path not in static:
                self.send_error(404)
                return
            path = ROOT / 'web' / static[url.path]
            body = path.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', mimetypes.guess_type(path)[0] or 'application/octet-stream')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Security-Policy', "default-src 'self'; connect-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.headers.get('Host') != f'127.0.0.1:{server.server_port}' or not self.authorized({}):
                self.json_response({'error': 'Invalid session'}, 403)
                return
            origin = self.headers.get('Origin')
            if origin and origin != f'http://127.0.0.1:{server.server_port}':
                self.json_response({'error': 'Foreign origin'}, 403)
                return
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 4 * 1024 * 1024:
                    raise ValueError('Invalid request size')
                args_ = json.loads(self.rfile.read(size))
                path = urllib.parse.urlparse(self.path).path
                with engine.lock:
                    if path in ('/api/rule', '/api/undo', '/api/discard', '/api/load', '/api/save') and args_.get('revision') != engine.revision:
                        raise ValueError('Another edit or scan changed the project. Refresh before applying this edit.')
                    if path == '/api/scan':
                        result = engine.start_scan(args_)
                    elif path == '/api/cancel':
                        engine.cancel.set()
                        result = {'message': 'Cancellation requested'}
                    elif path == '/api/rule':
                        result = engine.set_rule(args_['key'], args_['rule'])
                    elif path == '/api/undo':
                        result = engine.undo_rule()
                    elif path == '/api/discard':
                        result = engine.discard()
                    elif path == '/api/save':
                        result = engine.save()
                    elif path == '/api/load':
                        result = engine.load()
                    elif path == '/api/export':
                        result = engine.export(args_.get('revision'))
                    elif path == '/api/stop':
                        result = {'message': 'LL Maker stopped. Close this tab.'}
                        shutting_down.set()
                        threading.Thread(target=server.shutdown, daemon=True).start()
                    else:
                        raise ValueError('Unknown action')
                self.json_response(result)
            except (ValueError, KeyError, TypeError, OSError) as exc:
                self.json_response({'error': str(exc)}, 400)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    session_path = engine.workspace / 'sessions' / f'{os.getpid()}.json'
    endpoint = f'http://127.0.0.1:{server.server_port}'
    atomic_json(session_path, {'url': endpoint, 'token': token, 'pid': os.getpid(), 'instance': args.instance, 'profile': args.profile})
    print(f'LL Maker: {endpoint}\nMCP session: {session_path}\nStop with Ctrl+C or the Stop app button.', flush=True)
    if not args.no_browser:
        webbrowser.open(endpoint + '/#' + token)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        shutting_down.set()
        engine.close()
        for event in list(engine.listeners):
            event.set()
        server.server_close()
        session_path.unlink(missing_ok=True)


if __name__ == '__main__':
    run()
