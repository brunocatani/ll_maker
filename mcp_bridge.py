"""Optional stdio MCP bridge to the open native app over a Windows pipe.

No HTTP, TCP listener or persistent service. The window owns its parser and
pipe. The MCP client owns this bridge, which cannot start another application.
"""
import argparse
import ctypes
import json
from pathlib import Path
from mcp.server.fastmcp import FastMCP

parser = argparse.ArgumentParser()
parser.add_argument('--session')
parser.add_argument('--workspace', default=str(Path(__file__).resolve().parent / 'workspace'))
args = parser.parse_args()
sessions_dir = Path(args.workspace) / 'sessions'
session = None
mcp = FastMCP('LL Maker')


def read_session(path):
    value = json.loads(Path(path).read_text(encoding='utf-8'))
    pipe = value.get('pipe', '')
    if not pipe.startswith('LLMaker.Native.') or any(c in pipe for c in '/\\'):
        raise ValueError('Not a native LL Maker session')
    return value


def request_session(target, op, payload=None):
    path = '\\\\.\\pipe\\' + target['pipe']
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.WaitNamedPipeW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong]
    kernel.WaitNamedPipeW.restype = ctypes.c_int
    if not kernel.WaitNamedPipeW(path, 3000):
        raise OSError('The LL Maker window is not running')
    with open(path, 'r+b', buffering=0) as pipe:
        pipe.write(json.dumps({'op': op, 'args': payload or {}, 'token': target['token']}).encode() + b'\n')
        response = json.loads(pipe.readline(16 * 1024 * 1024))
    if 'error' in response:
        raise ValueError(response['error'])
    return response['result']


def live_sessions():
    result = []
    for path in sessions_dir.glob('*.json'):
        try:
            candidate = read_session(path)
            result.append((candidate, request_session(candidate, 'state')))
        except (OSError, ValueError, KeyError):
            continue
    return result


def call(op, payload=None):
    global session
    if session is None:
        if args.session:
            session = read_session(args.session)
        else:
            live = live_sessions()
            if len(live) != 1:
                raise ValueError('Open LL Maker through MO2 before connecting.')
            session = live[0][0]
    return request_session(session, op, payload)


@mcp.tool()
def list_sessions() -> dict:
    """List running native LL Maker sessions."""
    return {'sessions': [{'pid': s['pid'], 'source': v['context'], 'status': v['status']} for s, v in live_sessions()]}


@mcp.tool()
def connect_session(pid: int) -> dict:
    """Connect explicitly after restarting LL Maker."""
    global session
    candidate = read_session(sessions_dir / f'{int(pid)}.json')
    snapshot = request_session(candidate, 'state')
    session = candidate
    return snapshot


@mcp.tool()
def status() -> dict:
    """Inspect detected MO2 profile, loading progress and draft revision."""
    return call('state')


@mcp.tool()
def search_records(kind: str = 'WEAP', query: str = '', offset: int = 0) -> dict:
    """Search records in the native app's loaded profile."""
    return call('catalog', {'kind': kind, 'query': query, 'offset': offset})


@mcp.tool()
def inspect_record(key: str) -> dict:
    """Inspect overrides, references, scripts and draft list entries."""
    return call('detail', {'key': key})


@mcp.tool()
def set_list_rule(key: str, rule: dict, revision: int) -> dict:
    """Edit the visible draft; preserve entry source/extra fields."""
    return call('rule', {'key': key, 'rule': rule, 'revision': revision})


@mcp.tool()
def preview_patch() -> dict:
    """Read before/after changes and the revision required for export."""
    return call('preview')


@mcp.tool()
def preview_eligibility(key: str, level: int) -> dict:
    """Preview immediate-list eligibility at an evaluation level."""
    return call('eligibility', {'key': key, 'level': level})


@mcp.tool()
def save_draft(revision: int) -> dict:
    """Persist applied draft edits for this profile."""
    return call('save', {'revision': revision})


@mcp.tool()
def undo_draft_edit(revision: int) -> dict:
    """Undo the last applied edit and update the native UI."""
    return call('undo', {'revision': revision})


@mcp.tool()
def export_patch(revision: int) -> dict:
    """Export the reviewed static patch; does not change MO2 activation."""
    return call('export', {'revision': revision})


if __name__ == '__main__':
    mcp.run()
