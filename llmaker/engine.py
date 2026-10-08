from __future__ import annotations

import configparser
import copy
import ctypes
import json
import os
import re
import threading
from collections import Counter, defaultdict, deque
from pathlib import Path

from .plugins import read_plugin, vmad_objects, build_patch, u32, text


def lines(path):
    return [s.strip() for s in Path(path).read_text(encoding='utf-8-sig').splitlines()
            if s.strip() and not s.lstrip().startswith('#')]


def ini_value(value):
    if value.startswith('@ByteArray(') and value.endswith(')'):
        value = value[11:-1]
    return value.replace('\\\\', '\\')


def leaf(value):
    if not value or value in ('.', '..') or any(c in value for c in '/\\:'):
        raise ValueError('Expected a file or profile name, not a path')
    return value


def resolve_profile(instance, profile='', mode='virtual'):
    instance = Path(instance).resolve()
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    cfg.read(instance / 'ModOrganizer.ini', encoding='utf-8-sig')
    def setting(section, key, default=''):
        return ini_value(cfg.get(section, key, fallback=default))
    def folder(key, default):
        value = setting('Settings', key, str(default)).replace('%BASE_DIR%', str(instance))
        path = Path(value)
        return path if path.is_absolute() else instance / path
    profile = leaf(profile or setting('General', 'selected_profile'))
    profile_path = folder('profiles_directory', instance / 'profiles') / profile
    data = Path(setting('General', 'gamePath')) / 'Data'
    if not data.is_dir():
        raise ValueError(f'Game Data directory not found: {data}')
    active_order = [leaf(s[1:]) for s in lines(profile_path / 'plugins.txt') if s.startswith('*')]
    active = {s.lower() for s in active_order} | {'fallout4.esm', 'fallout4_vr.esm'}
    order = [leaf(s) for s in lines(profile_path / 'loadorder.txt') if s.lower() in active]
    if len({s.lower() for s in order}) != len(order) or {s.lower() for s in order} != active:
        raise ValueError('Enabled plugins and loadorder.txt disagree, or contain duplicates')
    if [s.lower() for s in order if s.lower() in {p.lower() for p in active_order}] != [s.lower() for s in active_order]:
        raise ValueError('Plugin ordering disagrees between plugins.txt and loadorder.txt')
    injected = bool(os.name == 'nt' and ctypes.windll.kernel32.GetModuleHandleW('usvfs_x64.dll'))
    if mode not in ('virtual', 'offline'):
        raise ValueError('Source mode must be virtual or offline')
    if mode == 'virtual' and not injected:
        raise ValueError('Launch LL Maker through MO2 for the virtual Data view, or explicitly select Offline profile inspection')
    selected = setting('General', 'selected_profile')
    if mode == 'virtual' and profile != selected:
        raise ValueError('The inherited MO2 Data view belongs to the selected profile. Switch profile in MO2 and relaunch.')
    roots = [data]
    if mode == 'offline':
        mods = folder('mod_directory', instance / 'mods')
        enabled_mods = [leaf(s[1:]) for s in lines(profile_path / 'modlist.txt') if s.startswith('+')]
        # MO2 writes modlist.txt in descending priority; apply low to high.
        roots += [mods / name for name in reversed(enabled_mods)]
        roots += [folder('overwrite_directory', instance / 'overwrite')]
    resolved = {}
    for root in roots:
        if root.is_dir():
            for path in root.iterdir():
                if path.is_file() and path.name.lower() in active:
                    resolved[path.name.lower()] = path
    missing = [p for p in order if p.lower() not in resolved]
    if missing:
        raise ValueError('Enabled plugin files are missing: ' + ', '.join(missing))
    return {'instance': str(instance), 'profile': profile, 'profile_path': str(profile_path),
            'data': str(data), 'mode': mode, 'virtual': injected, 'order': order,
            'files': resolved, 'roots': roots}


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.pending')
    temporary.write_text(json.dumps(value, indent=2), encoding='utf-8')
    os.replace(temporary, path)


def entry_signature(entry):
    return tuple(entry.get(k) for k in ('target', 'level', 'count', 'chance', 'extra'))


class Engine:
    def __init__(self, workspace):
        self.workspace = Path(workspace)
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.worker = None
        self.status = {'phase': 'idle', 'message': 'Choose an MO2 source to begin.', 'done': 0, 'total': 0}
        self.context = None
        self.histories = {}
        self.winners = {}
        self.parents = defaultdict(list)
        self.script_refs = defaultdict(list)
        self.issues = []
        self.plugins = []
        self.rules = {}
        self.undo = []
        self.revision = 0
        self.events = []
        self.listeners = set()
        self.last_export = None

    def notify(self, message):
        self.revision += 1
        self.events = (self.events + [{'revision': self.revision, 'message': message}])[-60:]
        for event in list(self.listeners):
            event.set()

    def require_ready(self):
        if self.status['phase'] != 'ready':
            raise ValueError('Complete a successful scan before editing or exporting')

    def start_scan(self, args):
        with self.lock:
            if self.worker and self.worker.is_alive():
                raise ValueError('A scan is already running')
            if self.rules:
                raise ValueError('Save the draft and discard its changes before changing the source')
            self.cancel.clear()
            self.status = {'phase': 'scanning', 'message': 'Reading MO2 profile…', 'done': 0, 'total': 0}
            self.notify('Scan started')
            self.worker = threading.Thread(target=self._scan, args=(dict(args),), name='llmaker-scan', daemon=False)
            self.worker.start()
            return self.summary()

    def _scan(self, args):
        try:
            context = resolve_profile(args['instance'], args.get('profile', ''), args.get('mode', 'virtual'))
            histories, winners, plugins, issues, excluded = defaultdict(list), {}, [], [], set()
            loaded = set()
            for i, name in enumerate(context['order']):
                with self.lock:
                    self.status.update(message=f'Reading {name}', done=i, total=len(context['order']))
                    self.notify(f'Reading {name}')
                header, records = read_plugin(context['files'][name.lower()], self.cancel.is_set)
                if text(header.first('CNAM')) == 'LL Maker' and text(header.first('SNAM')).startswith('LL Maker managed'):
                    excluded.add(name.lower())
                    continue
                missing = [m for m in header.masters if m.lower() not in loaded]
                if missing:
                    raise ValueError(f'{name}: missing earlier masters: {", ".join(missing)}')
                loaded.add(name.lower())
                plugins.append({'name': name, 'path': str(context['files'][name.lower()]),
                                'records': len(records), 'light': bool(header.flags & 0x200)})
                for record in records:
                    histories[record.key].append(record)
                    if record.flags & 0x20:
                        winners.pop(record.key, None)
                    else:
                        winners[record.key] = record
            context['excluded'] = sorted(excluded)
            context['order'] = [p for p in context['order'] if p.lower() not in excluded]
            parents, script_refs = defaultdict(list), defaultdict(list)
            for key, record in winners.items():
                if self.cancel.is_set():
                    raise InterruptedError('Scan cancelled')
                refs = []
                if record.kind in ('LVLI', 'LVLN'):
                    refs = [(e['target'], 'list entry') for e in record.entries()]
                for sig, data in record.subs:
                    if sig == 'CNTO' and record.kind in ('NPC_', 'CONT') and len(data) == 8:
                        refs.append((record.resolve(u32(data)), 'inventory'))
                    elif sig == 'INAM' and record.kind == 'OTFT':
                        refs.extend((record.resolve(u32(data, n)), 'outfit item') for n in range(0, len(data), 4))
                    elif sig in ('DOFT', 'SOFT', 'TPLT', 'INAM') and record.kind == 'NPC_' and len(data) == 4:
                        refs.append((record.resolve(u32(data)), {'DOFT': 'default outfit', 'SOFT': 'sleep outfit', 'TPLT': 'template (conditional)', 'INAM': 'death item'}[sig]))
                for target, via in refs:
                    if target:
                        parents[target].append({'key': key, 'via': via})
                if record.first('VMAD'):
                    try:
                        for ref in vmad_objects(record):
                            if not ref['removed']:
                                script_refs[ref['target']].append(ref)
                    except (ValueError, IndexError) as exc:
                        issues.append({'record': key, 'message': str(exc) + '; script references incomplete'})
            with self.lock:
                self.context, self.histories, self.winners = context, dict(histories), winners
                self.parents, self.script_refs = parents, script_refs
                self.plugins, self.issues = plugins, issues
                self.rules, self.undo, self.last_export = {}, [], None
                self.status = {'phase': 'ready', 'message': 'Distribution index ready', 'done': len(plugins), 'total': len(plugins)}
                self.notify('Scan complete; no game files changed')
        except Exception as exc:
            with self.lock:
                self.status['phase'] = 'cancelled' if isinstance(exc, InterruptedError) else 'error'
                self.status['message'] = str(exc)
                self.notify(str(exc))

    def descriptor(self, key):
        record = self.winners.get(key)
        return {'key': key, 'name': record.name if record else key, 'edid': record.edid if record else '',
                'kind': record.kind if record else 'unresolved', 'winner': record.plugin if record else ''}

    def base_rule(self, key):
        record = self.winners[key]
        return {'entries': record.entries(), 'flags': int.from_bytes(record.first('LVLF', b'\0'), 'little'),
                'chance': int.from_bytes(record.first('LVLD', b'\0'), 'little')}

    def summary(self):
        with self.lock:
            return {'status': dict(self.status), 'revision': self.revision,
                    'context': {k: v for k, v in (self.context or {}).items() if k not in ('files', 'roots')},
                    'counts': dict(Counter(r.kind for r in self.winners.values())),
                    'changed': len(self.rules), 'issues': self.issues, 'plugins': self.plugins,
                    'events': self.events, 'export': self.last_export,
                    'coverage': 'Static LVLI/LVLN, NPC inventory/outfits/template links and containers. Main VMAD property references are leads, not proof of injection. Quest aliases, placed references, vendor/faction conditions, archived scripts and live save changes are not simulated.'}

    def catalog(self, kind='WEAP', query='', offset=0):
        with self.lock:
            self.require_ready()
            rows = []
            for key, r in self.winners.items():
                if r.kind != kind or query.lower() not in f'{r.name} {key} {r.plugin}'.lower():
                    continue
                row = self.descriptor(key)
                row.update(parents=len(self.parents[key]), scripts=len(self.script_refs[key]),
                           overrides=len(self.histories[key]), changed=key in self.rules)
                if kind == 'LVLI':
                    current = Counter(entry_signature(e) for e in r.entries())
                    row['removed'] = sum((Counter(entry_signature(e) for e in self.histories[key][-2].entries()) - current).values()) if len(self.histories[key]) > 1 else 0
                    row['entries'] = len(r.entries())
                rows.append(row)
            rows.sort(key=lambda r: r['name'].lower())
            return {'total': len(rows), 'items': rows[offset:offset + 150]}

    def detail(self, key):
        with self.lock:
            self.require_ready()
            if key not in self.winners:
                raise ValueError('Record is not in the current source')
            record = self.winners[key]
            result = self.descriptor(key)
            result['revision'] = self.revision
            result['scripts'] = self.script_refs[key]
            result['script_contexts'] = []
            groups = set()
            for ref in self.script_refs[key]:
                group = (ref['record'], ref['script'])
                if group in groups:
                    continue
                groups.add(group)
                attached = self.winners.get(ref['record'])
                if attached:
                    related = [p for p in vmad_objects(attached) if p['script'] == ref['script'] and not p['removed'] and p['target'] != key]
                    result['script_contexts'].append({'record': ref['record'], 'script': ref['script'],
                        'related': [{**self.descriptor(p['target']), 'property': p['property']} for p in related if p['target'] in self.winners and self.winners[p['target']].kind in ('LVLI', 'WEAP')]})
            result['parents'] = [{**self.descriptor(p['key']), 'via': p['via']} for p in self.parents[key]]
            paths, queue = [], deque([(key, [self.descriptor(key)])])
            # Enumerate bounded paths rather than silently classifying by editor ID.
            truncated = False
            steps = 0
            while queue and steps < 2000 and len(paths) < 100:
                current, path = queue.popleft()
                steps += 1
                upstream = self.parents[current]
                if not upstream:
                    paths.append(path)
                else:
                    for parent in upstream:
                        if parent['key'] in {r['key'] for r in path}:
                            paths.append(path + [{'name': 'Cycle detected', 'key': parent['key'], 'kind': 'cycle'}])
                        elif len(path) >= 12:
                            truncated = True
                        else:
                            queue.append((parent['key'], path + [{**self.descriptor(parent['key']), 'via': parent['via']}]))
            result['paths'], result['truncated'] = paths, truncated or bool(queue)
            if record.kind == 'LVLI':
                result['base'] = self.base_rule(key)
                result['draft'] = copy.deepcopy(self.rules.get(key, result['base']))
                result['history'] = []
                previous = Counter()
                for version in self.histories[key]:
                    entries = version.entries()
                    current = Counter(entry_signature(e) for e in entries)
                    result['history'].append({'plugin': version.plugin, 'entries': entries,
                                              'added': sum((current - previous).values()),
                                              'removed': sum((previous - current).values())})
                    previous = current
                result['references'] = {e['target']: self.descriptor(e['target']) for h in result['history'] for e in h['entries']}
                result['references'].update({e['target']: self.descriptor(e['target']) for e in result['draft']['entries']})
                result['advanced'] = [s for s, _ in record.subs if s in ('LVLG', 'LVSG', 'LLKC')]
            return result

    def set_rule(self, key, rule):
        with self.lock:
            self.require_ready()
            if key not in self.winners or self.winners[key].kind != 'LVLI':
                raise ValueError('Select an active LVLI record')
            candidate = copy.deepcopy(self.rules)
            candidate[key] = copy.deepcopy(rule)
            self.validate_cycles(candidate)
            build_patch(candidate, self.winners, self.histories, self.context['order'])
            self.undo = (self.undo + [copy.deepcopy(self.rules)])[-30:]
            self.rules = candidate
            if self.rules[key] == self.base_rule(key):
                del self.rules[key]
            self.last_export = None
            self.notify(f'Draft updated: {self.winners[key].name}')
            return self.detail(key)

    def validate_cycles(self, rules):
        active, complete = set(), set()
        def visit(key, depth=0):
            if key in active:
                raise ValueError(f'Leveled-list cycle reaches {key}; remove the recursive entry')
            if key in complete or key not in self.winners or self.winners[key].kind != 'LVLI':
                return
            if depth > 100:
                raise ValueError('Leveled-list nesting exceeds the supported depth')
            active.add(key)
            entries = rules[key]['entries'] if key in rules else self.winners[key].entries()
            for entry in entries:
                visit(entry['target'], depth + 1)
            active.remove(key)
            complete.add(key)
        for key in rules:
            visit(key)

    def discard(self):
        with self.lock:
            self.undo = (self.undo + [copy.deepcopy(self.rules)])[-30:]
            self.rules = {}
            self.last_export = None
            self.notify('Draft discarded; source unchanged')
            return self.summary()

    def undo_rule(self):
        with self.lock:
            self.require_ready()
            if not self.undo:
                raise ValueError('Nothing to undo')
            self.rules = self.undo.pop()
            self.last_export = None
            self.notify('Draft edit undone')
            return self.summary()

    def project_file(self):
        if not self.context:
            raise ValueError('No source selected')
        # Readable profile identity, with no config hashes or numeric load slots.
        instance = re.sub(r'[^\w.-]+', '_', self.context['instance'])
        profile = re.sub(r'[^\w.-]+', '_', self.context['profile'])
        return self.workspace / 'projects' / instance / profile / 'project.json'

    def save(self):
        with self.lock:
            self.require_ready()
            path = self.project_file()
            atomic_json(path, {'schema': 1, 'instance': self.context['instance'], 'profile': self.context['profile'], 'rules': self.rules})
            self.notify('Draft saved')
            return {'path': str(path)}

    def load(self):
        with self.lock:
            self.require_ready()
            project = json.loads(self.project_file().read_text(encoding='utf-8'))
            if project.get('schema') != 1 or project.get('instance') != self.context['instance'] or project.get('profile') != self.context['profile']:
                raise ValueError('Project belongs to another source context')
            build_patch(project['rules'], self.winners, self.histories, self.context['order'])
            self.validate_cycles(project['rules'])
            self.undo = (self.undo + [copy.deepcopy(self.rules)])[-30:]
            self.rules = project['rules']
            self.last_export = None
            self.notify('Saved draft loaded; review against current source before export')
            return self.summary()

    def preview(self):
        with self.lock:
            self.require_ready()
            result = []
            for key, rule in self.rules.items():
                base = self.base_rule(key)
                before = Counter(entry_signature(e) for e in base['entries'])
                after = Counter(entry_signature(e) for e in rule['entries'])
                result.append({**self.descriptor(key), 'before': base, 'after': copy.deepcopy(rule),
                               'added': sum((after - before).values()), 'removed': sum((before - after).values()),
                               'consumers': len(self.parents[key]), 'scriptReferences': len(self.script_refs[key])})
            _, masters = build_patch(self.rules, self.winners, self.histories, self.context['order'])
            return {'changes': result, 'masters': masters, 'revision': self.revision,
                    'references': {e['target']: self.descriptor(e['target']) for c in result for side in ('before', 'after') for e in c[side]['entries']},
                    'warning': 'Static patch only. Script property references are unresolved runtime leads. Existing saves and inventory resets require in-game validation.'}

    def eligibility(self, key, level):
        with self.lock:
            self.require_ready()
            if type(level) is not int or not 0 <= level <= 65535:
                raise ValueError('Level must be 0–65535')
            rule = self.rules.get(key, self.base_rule(key))
            eligible = [e for e in rule['entries'] if e['level'] <= level]
            if eligible and not rule['flags'] & 1:
                highest = max(e['level'] for e in eligible)
                eligible = [e for e in eligible if e['level'] == highest]
            return {'entries': [{**e, 'name': self.descriptor(e['target'])['name']} for e in eligible],
                    'explanation': 'Static immediate-list eligibility at the supplied evaluation level. This is not necessarily player level. No world spawn percentage is inferred; nested choices, globals, filters, scripts and encounter context remain separate.'}

    def export(self, revision):
        with self.lock:
            self.require_ready()
            if revision != self.revision:
                raise ValueError('The draft changed after preview. Open Preview again before exporting.')
            if not self.rules:
                raise ValueError('No list changes to export')
            if self.context['mode'] != 'virtual':
                raise ValueError('Offline mode is inspection/draft only. Relaunch through MO2 and review the saved draft before export.')
            current = resolve_profile(self.context['instance'], self.context['profile'], 'virtual')
            current_order = [p for p in current['order'] if p.lower() not in self.context['excluded']]
            if current_order != self.context['order']:
                raise ValueError('Enabled plugin order changed. Rescan and review the draft.')
            blob, masters = build_patch(self.rules, self.winners, self.histories, self.context['order'])
            # Re-read source through this same MO2 process. Compare the actual edited
            # list fields and master tables, never a whole-profile hash/fingerprint.
            fresh = {}
            for name in current_order:
                _, records = read_plugin(current['files'][name.lower()])
                for record in records:
                    if record.flags & 0x20:
                        fresh.pop(record.key, None)
                    else:
                        fresh[record.key] = record
            for key in self.rules:
                old, new = self.winners[key], fresh.get(key)
                if new is None or (old.plugin, old.masters, old.subs, old.flags) != (new.plugin, new.masters, new.subs, new.flags):
                    raise ValueError(f'Edited list changed on disk: {key}. Rescan and review its new source.')
            for rule in self.rules.values():
                for entry in rule['entries']:
                    if entry['target'] not in fresh or fresh[entry['target']].kind != self.winners[entry['target']].kind:
                        raise ValueError(f'Entry target is no longer available: {entry["target"]}')
            folder = self.project_file().parent / 'output'
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / 'LLMaker_Distribution.esp'
            pending = folder / 'LLMaker_Distribution.pending.esp'
            pending.write_bytes(blob)
            header, records = read_plugin(pending)
            if header.masters != masters or len(records) != len(self.rules):
                raise ValueError('Patch readback failed')
            for record in records:
                expected = self.rules.get(record.key)
                actual = [(e['target'], e['level'], e['count'], e['chance']) for e in record.entries()]
                wanted = [(e['target'], e['level'], e['count'], e['chance']) for e in expected['entries']] if expected else []
                if expected is None or actual != wanted or int.from_bytes(record.first('LVLF'), 'little') != expected['flags'] or int.from_bytes(record.first('LVLD'), 'little') != expected['chance']:
                    raise ValueError('Patch entry/flags readback failed')
                for actual_entry, wanted_entry in zip(record.entries(), expected['entries']):
                    actual_extra, wanted_extra = bytes.fromhex(actual_entry['extra']), bytes.fromhex(wanted_entry['extra'])
                    if bool(actual_extra) != bool(wanted_extra):
                        raise ValueError('Patch ownership readback failed')
                    if wanted_extra:
                        source = next(h for h in self.histories[record.key] if h.plugin == wanted_entry['source'])
                        owner = source.resolve(u32(wanted_extra))
                        if record.resolve(u32(actual_extra)) != owner or actual_extra[8:] != wanted_extra[8:]:
                            raise ValueError('Patch ownership readback failed')
                        if owner and self.winners[owner].kind == 'NPC_':
                            if record.resolve(u32(actual_extra, 4)) != source.resolve(u32(wanted_extra, 4)):
                                raise ValueError('Patch ownership global readback failed')
                        elif actual_extra[4:8] != wanted_extra[4:8]:
                            raise ValueError('Patch faction rank readback failed')
            os.replace(pending, path)
            atomic_json(folder / 'changes.json', self.preview())
            self.last_export = {'path': str(path), 'masters': masters, 'lists': len(self.rules)}
            self.notify('Patch exported to workspace; MO2 activation unchanged')
            return self.last_export

    def close(self):
        self.cancel.set()
        if self.worker:
            self.worker.join(timeout=15)
