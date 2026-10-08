"""Connect MCP to an already running MO2-launched LL Maker session.

Usage: python -B mcp_bridge.py --session workspace/sessions/<pid>.json
The explicit session prevents silently attaching to another profile.
"""
import argparse
import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from mcp.server.fastmcp import FastMCP

parser = argparse.ArgumentParser()
parser.add_argument('--session')
parser.add_argument('--workspace', default=str(Path(__file__).resolve().parent / 'workspace'))
args = parser.parse_args()
session = None
sessions_dir = Path(args.workspace) / 'sessions'
mcp = FastMCP('LL Maker')


def read_session(path):
    value = json.loads(Path(path).read_text(encoding='utf-8'))
    parsed = urllib.parse.urlparse(value['url'])
    if parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or not parsed.port or parsed.path:
        raise ValueError('Session must be a local LL Maker server')
    return value


def request_session(target, path, payload=None):
    request = urllib.request.Request(target['url'] + '/api/' + path,
                                     data=None if payload is None else json.dumps(payload).encode(),
                                     headers={'Authorization': 'Bearer ' + target['token'], 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise ValueError(json.load(exc).get('error', str(exc))) from exc


def live_sessions():
    result = []
    for path in sessions_dir.glob('*.json'):
        try:
            candidate = read_session(path)
            snapshot = request_session(candidate, 'state')
            result.append((candidate, snapshot))
        except (OSError, ValueError, KeyError):
            continue
    return result


def call(path, payload=None):
    global session
    if session is None:
        if args.session:
            session = read_session(args.session)
        else:
            live = live_sessions()
            if len(live) != 1:
                raise ValueError('Open LL Maker through MO2. If multiple sessions are open, call list_sessions and connect_session explicitly.')
            session = live[0][0]
    # Never silently switch a selected connection after it closes.
    return request_session(session, path, payload)


@mcp.tool()
def list_sessions() -> dict:
    """List live local application sessions without exposing their access tokens."""
    return {'sessions': [{'pid': s['pid'], 'source': snapshot['context'], 'status': snapshot['status']} for s, snapshot in live_sessions()]}


@mcp.tool()
def connect_session(pid: int) -> dict:
    """Explicitly connect to one running app when several profiles are open."""
    global session
    candidate = read_session(sessions_dir / f'{int(pid)}.json')
    snapshot = request_session(candidate, 'state')
    session = candidate
    return snapshot


@mcp.tool()
def status() -> dict:
    """Inspect the exact connected profile, progress, draft revision and limitations."""
    return call('state')


@mcp.tool()
def search_records(kind: str = 'WEAP', query: str = '', offset: int = 0) -> dict:
    """Search WEAP/LVLI/NPC_/CONT/OTFT records in the connected application."""
    return call('catalog?' + urllib.parse.urlencode({'kind': kind, 'query': query, 'offset': offset}))


@mcp.tool()
def inspect_record(key: str) -> dict:
    """Read override history, distribution paths, draft and script-property leads."""
    return call('detail?' + urllib.parse.urlencode({'key': key}))


@mcp.tool()
def set_list_rule(key: str, rule: dict, revision: int) -> dict:
    """Edit the visible draft. Start with inspect_record.draft and current status revision.

    Preserve extra/source fields of retained entries. No game files are written.
    """
    return call('rule', {'key': key, 'rule': rule, 'revision': revision})


@mcp.tool()
def preview_patch() -> dict:
    """Review exact before/after lists, masters, limitations and export revision."""
    return call('preview')


@mcp.tool()
def preview_eligibility(key: str, level: int) -> dict:
    """Inspect immediate-list eligibility, not live spawn probabilities."""
    return call('eligibility?' + urllib.parse.urlencode({'key': key, 'level': level}))


@mcp.tool()
def save_draft(revision: int) -> dict:
    """Save the current draft to this profile's project folder."""
    return call('save', {'revision': revision})


@mcp.tool()
def undo_draft_edit(revision: int) -> dict:
    """Undo the last visible draft edit."""
    return call('undo', {'revision': revision})


@mcp.tool()
def export_patch(revision: int) -> dict:
    """Write a reviewed static LVLI patch into the project output folder.

    Never changes source mods or MO2 activation. Requires the preview revision.
    """
    return call('export', {'revision': revision})


if __name__ == '__main__':
    mcp.run()
