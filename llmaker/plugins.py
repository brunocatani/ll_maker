"""Bounded Bethesda record reader and deliberately narrow LVLI patch writer.

Format authority: local xEdit Core/wbDefinitionsFO4.pas (LVLI, LVLO, COED,
VMAD). File-local master indices are resolved before comparing overrides.
No input plugin is ever written. Unknown LVLI fields prevent export rather
than being copied with potentially invalid embedded form references.
"""
from __future__ import annotations

import mmap
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

HEADER = struct.Struct('<4sIIIIHH')
KEEP = {'LVLI', 'LVLN', 'WEAP', 'NPC_', 'CONT', 'OTFT', 'QUST', 'FACT', 'GLOB', 'KYWD',
        'AMMO', 'ARMO', 'ALCH', 'MISC', 'BOOK', 'KEYM', 'LIGH', 'NOTE', 'SPEL', 'LVSP', 'INGR', 'FLOR'}
MAX_PAYLOAD = 64 * 1024 * 1024


def u32(data, offset=0):
    return struct.unpack_from('<I', data, offset)[0]


def text(data):
    return data.rstrip(b'\0').decode('utf-8', errors='replace')


def subrecords(data):
    pos, extended = 0, None
    result = []
    while pos < len(data):
        if pos + 6 > len(data):
            raise ValueError('Truncated subrecord header')
        sig, size = struct.unpack_from('<4sH', data, pos)
        pos += 6
        if sig == b'XXXX':
            if size != 4 or extended is not None or pos + 4 > len(data):
                raise ValueError('Invalid extended subrecord')
            extended = u32(data, pos)
            pos += 4
            continue
        size = size if extended is None else extended
        extended = None
        if pos + size > len(data):
            raise ValueError('Truncated subrecord payload')
        result.append((sig.decode('ascii'), bytes(data[pos:pos + size])))
        pos += size
    if extended is not None:
        raise ValueError('Dangling extended subrecord')
    return result


def pack_sub(sig, data):
    prefix = b'' if len(data) <= 65535 else struct.pack('<4sHI', b'XXXX', 4, len(data))
    return prefix + struct.pack('<4sH', sig.encode(), len(data) if not prefix else 0) + data


@dataclass
class Record:
    plugin: str
    masters: list[str]
    kind: str
    raw_id: int
    flags: int
    version: int
    unknown: int
    subs: list
    localized: bool = False

    def resolve(self, raw):
        if raw == 0:
            return ''
        index = raw >> 24
        origin = self.masters[index] if index < len(self.masters) else self.plugin
        return f'{origin.lower()}:{raw & 0xffffff:06x}'

    @property
    def key(self):
        return self.resolve(self.raw_id)

    def first(self, sig, default=b''):
        return next((data for name, data in self.subs if name == sig), default)

    @property
    def edid(self):
        return text(self.first('EDID'))

    @property
    def name(self):
        full = self.first('FULL')
        return (text(full) if full and not self.localized else '') or self.edid or self.key

    def entries(self):
        entries = []
        for sig, data in self.subs:
            if sig == 'LVLO':
                if len(data) != 12:
                    raise ValueError(f'{self.key}: unsupported LVLO layout/version')
                level, _, raw, count, chance, _ = struct.unpack('<HHIHBB', data)
                entries.append({'target': self.resolve(raw), 'level': level, 'count': count,
                                'chance': chance if self.version >= 69 else 0, 'extra': '', 'source': self.plugin})
            elif sig == 'COED':
                if not entries or len(data) != 12 or entries[-1]['extra']:
                    raise ValueError(f'{self.key}: unexpected COED')
                entries[-1]['extra'] = data.hex()
        return entries


def read_plugin(path, cancelled=lambda: False):
    path = Path(path)
    records = []
    with path.open('rb') as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        def payload(pos, limit):
            if pos + 24 > limit:
                raise ValueError(f'{path.name}: truncated record header')
            sig, size, flags, raw, revision, version, unknown = HEADER.unpack_from(data, pos)
            end = pos + 24 + size
            if end > limit or size > MAX_PAYLOAD:
                raise ValueError(f'{path.name}: invalid record size')
            block = bytes(data[pos + 24:end])
            if flags & 0x40000:
                if len(block) < 4 or u32(block) > MAX_PAYLOAD:
                    raise ValueError('Invalid compressed record size')
                inflater = zlib.decompressobj()
                unpacked = inflater.decompress(block[4:], u32(block) + 1)
                if len(unpacked) != u32(block) or not inflater.eof or inflater.unused_data:
                    raise ValueError('Compressed record length mismatch')
                block = unpacked
            return sig.decode('ascii'), flags, raw, version, unknown, subrecords(block), end

        sig, flags, raw, ver, unknown, subs, pos = payload(0, len(data))
        if sig != 'TES4':
            raise ValueError(f'{path.name}: not a Bethesda plugin')
        masters = [text(b) for s, b in subs if s == 'MAST']
        localized = bool(flags & 0x80)
        header = Record(path.name, masters, sig, raw, flags, ver, unknown, subs)

        def walk(start, end, depth=0):
            if depth > 32:
                raise ValueError('Excessive group depth')
            pos = start
            while pos < end:
                if cancelled():
                    raise InterruptedError('Scan cancelled')
                if pos + 24 > end:
                    raise ValueError('Truncated group/record')
                size = u32(data, pos + 4)
                if data[pos:pos + 4] == b'GRUP':
                    if size < 24 or pos + size > end:
                        raise ValueError('Invalid group size')
                    walk(pos + 24, pos + size, depth + 1)
                    pos += size
                else:
                    sig = data[pos:pos + 4].decode('ascii')
                    if pos + 24 + size > end:
                        raise ValueError('Record crosses group boundary')
                    if sig in KEEP:
                        typ, rf, rid, rv, ru, rs, following = payload(pos, end)
                        records.append(Record(path.name, masters, typ, rid, rf, rv, ru, rs, localized))
                    pos += 24 + size
        walk(pos, len(data))
    return header, records


def vmad_objects(record):
    """Read main script properties; fragments/aliases remain explicitly unmodelled."""
    data = record.first('VMAD')
    if not data:
        return []
    pos = 0

    def read(fmt):
        nonlocal pos
        size = struct.calcsize(fmt)
        if pos + size > len(data):
            raise ValueError('Truncated VMAD')
        val = struct.unpack_from(fmt, data, pos)
        pos += size
        return val[0] if len(val) == 1 else val

    def string():
        nonlocal pos
        size = read('<H')
        if pos + size > len(data):
            raise ValueError('Truncated VMAD string')
        val = data[pos:pos + size].decode('utf-8', errors='replace')
        pos += size
        return val

    version, fmt, count = read('<HHH')
    if version < 3 or version > 6 or fmt not in (1, 2):
        raise ValueError('Unsupported VMAD format')
    result = []

    def value(typ, depth=0):
        if depth > 16:
            raise ValueError('VMAD nesting too deep')
        if typ == 0:
            return []
        if typ == 1:
            a, b = read('<II')
            return [record.resolve(b if fmt == 2 else a)]
        if typ == 2:
            string()
        elif typ in (3, 4):
            read('<I')
        elif typ == 5:
            read('<B')
        elif typ in (6, 7):
            refs = []
            for _ in range(bounded_count()):
                string()
                subtype, flags = read('<BB')
                refs.extend(value(subtype, depth + 1))
            return refs
        elif 11 <= typ <= 17:
            refs = []
            for _ in range(bounded_count()):
                refs.extend(value(typ - 10, depth + 1))
            return refs
        else:
            raise ValueError(f'Unsupported VMAD property type {typ}')
        return []

    def bounded_count():
        n = read('<I')
        if n > 100000:
            raise ValueError('Excessive VMAD array')
        return n

    for _ in range(count):
        script = string()
        flags, properties = read('<BH')
        for _ in range(properties):
            name = string()
            typ, property_flags = read('<BB')
            refs = value(typ)
            result.extend({'script': script, 'property': name, 'target': ref,
                           'record': record.key, 'removed': bool(flags & 2) or property_flags == 3} for ref in refs if ref)
    return result


def build_patch(changes, winners, histories, order):
    """Write only overrides of existing LVLI records. New record allocation is unnecessary."""
    required = set()

    def require(key):
        if key:
            if key not in winners:
                raise ValueError(f'Unresolved reference: {key}')
            required.add(key.rsplit(':', 1)[0])

    normalized = []
    for key, rule in changes.items():
        record = winners.get(key)
        if not record or record.kind != 'LVLI':
            raise ValueError(f'Not an active leveled item list: {key}')
        require(key)
        if record.localized and record.first('ONAM'):
            raise ValueError(f'{key}: localized override name requires a string-table writer')
        allowed = {'EDID', 'OBND', 'LVLD', 'LVLM', 'LVLF', 'LVLG', 'LLCT', 'LVLO', 'COED', 'LLKC', 'LVSG', 'ONAM'}
        if any(sig not in allowed for sig, _ in record.subs):
            raise ValueError(f'{key}: unknown LVLI subrecord; cannot safely remap references')
        for sig, data in record.subs:
            if sig in ('LVLG', 'LVSG'):
                if len(data) != 4:
                    raise ValueError(f'{key}: invalid {sig}')
                require(record.resolve(u32(data)))
            elif sig == 'LLKC':
                if len(data) % 8:
                    raise ValueError('Invalid keyword chance array')
                for offset in range(0, len(data), 8):
                    require(record.resolve(u32(data, offset)))
        entries = rule['entries']
        if not 0 <= len(entries) <= 255:
            raise ValueError(f'{key}: list must have 0–255 entries')
        if type(rule['flags']) is not int or not 0 <= rule['flags'] <= 7:
            raise ValueError('List flags must be 0–7')
        if type(rule['chance']) is not int or not 0 <= rule['chance'] <= 100:
            raise ValueError('Chance none must be 0–100')
        clean = []
        for entry in entries:
            for field, maximum in [('level', 65535), ('count', 65535), ('chance', 100)]:
                if type(entry.get(field)) is not int or not (1 if field == 'count' else 0) <= entry[field] <= maximum:
                    raise ValueError(f'Invalid entry {field}')
            require(entry['target'])
            if winners[entry['target']].kind not in ('WEAP', 'LVLI'):
                # Existing nonweapon entries are preserved, not newly invented.
                if not any(e['target'] == entry['target'] for h in histories[key] for e in h.entries()):
                    raise ValueError('New entries must be weapons or leveled item lists')
            extra = bytes.fromhex(entry.get('extra', ''))
            owner = global_key = ''
            if extra:
                source = next((h for h in histories[key] if h.plugin == entry.get('source')), None)
                if source is None or not any(e['extra'] == entry['extra'] and e['target'] == entry['target'] for e in source.entries()):
                    raise ValueError('Extra ownership data has no matching source entry')
                owner = source.resolve(u32(extra))
                require(owner)
                if owner and winners[owner].kind == 'NPC_':
                    global_key = source.resolve(u32(extra, 4))
                    require(global_key)
                elif owner and winners[owner].kind != 'FACT':
                    raise ValueError('Unknown COED owner type')
            clean.append((entry, extra, owner, global_key))
        normalized.append((record, rule, clean))
    # Include dependency closure, retaining source load order, never numeric load slots.
    plugin_masters = {h.plugin.lower(): h.masters for values in histories.values() for h in values}
    pending = list(required)
    while pending:
        for master in plugin_masters.get(pending.pop(), []):
            if master.lower() not in required:
                required.add(master.lower())
                pending.append(master.lower())
    masters = [p for p in order if p.lower() in required]
    if len(masters) != len(required) or len(masters) > 253:
        raise ValueError('Missing masters or too many masters for a full ESP patch')
    indices = {p.lower(): i for i, p in enumerate(masters)}

    def encode(key):
        if not key:
            return 0
        plugin, local = key.rsplit(':', 1)
        return (indices[plugin] << 24) | int(local, 16)

    packed = []
    for record, rule, entries in normalized:
        subs = []
        for sig, raw in record.subs:
            if sig in ('LLCT', 'LVLO', 'COED', 'LVLF', 'LVLD'):
                continue
            data = bytearray(raw)
            if sig in ('LVLG', 'LVSG'):
                struct.pack_into('<I', data, 0, encode(record.resolve(u32(data))))
            elif sig == 'LLKC':
                for offset in range(0, len(data), 8):
                    struct.pack_into('<I', data, offset, encode(record.resolve(u32(data, offset))))
            subs.append((sig, bytes(data)))
        # Keep Fallout 4 LVLI field order, including trailing keyword/name fields.
        trailing = [(s, b) for s, b in subs if s in ('LLKC', 'LVSG', 'ONAM')]
        leading = [(s, b) for s, b in subs if s not in ('LLKC', 'LVSG', 'ONAM', 'LVLM', 'LVLG')]
        middle = [(s, b) for s, b in subs if s == 'LVLM']
        globals_ = [(s, b) for s, b in subs if s == 'LVLG']
        subs = leading + [('LVLD', bytes([rule['chance']]))] + middle + [('LVLF', bytes([rule['flags']]))] + globals_
        subs.append(('LLCT', bytes([len(entries)])))
        for e, extra, owner, global_key in entries:
            subs.append(('LVLO', struct.pack('<HHIHBB', e['level'], 0, encode(e['target']), e['count'], e['chance'], 0)))
            if extra:
                data = bytearray(extra)
                struct.pack_into('<I', data, 0, encode(owner))
                if owner and winners[owner].kind == 'NPC_':
                    struct.pack_into('<I', data, 4, encode(global_key))
                subs.append(('COED', bytes(data)))
        body = b''.join(pack_sub(s, b) for s, b in subs + trailing)
        packed.append(HEADER.pack(b'LVLI', len(body), record.flags & ~0x40000, encode(record.key), 0, max(69, record.version), record.unknown) + body)
    head = [('HEDR', struct.pack('<fII', 1.0, len(packed), 0x800)), ('CNAM', b'LL Maker\0'),
            ('SNAM', b'LL Maker managed distribution patch\0')]
    for master in masters:
        head.extend([('MAST', master.encode('utf-8') + b'\0'), ('DATA', bytes(8))])
    body = b''.join(pack_sub(s, b) for s, b in head)
    result = HEADER.pack(b'TES4', len(body), 0, 0, 0, 131, 0) + body
    group = b''.join(packed)
    if group:
        result += struct.pack('<4sI4sIHHHH', b'GRUP', 24 + len(group), b'LVLI', 0, 0, 0, 0, 0) + group
    return result, masters
