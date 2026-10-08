import copy
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib
from pathlib import Path

from llmaker.plugins import Record, HEADER, pack_sub, subrecords, read_plugin, build_patch, vmad_objects, u32
from llmaker.engine import Engine, resolve_profile

ROOT = Path(__file__).resolve().parents[1]
TEMP = ROOT / 'workspace' / 'tests'
TEMP.mkdir(parents=True, exist_ok=True)


def record(plugin, kind, local, subs=(), masters=(), version=131):
    return Record(plugin, list(masters), kind, local, 0, version, 0, list(subs))


def lvlo(target, level=1, count=1, chance=0):
    return ('LVLO', struct.pack('<HHIHBB', level, 0, target, count, chance, 0))


def wrap(records, masters=(), flags=0):
    head = b''.join(pack_sub(s,b) for s,b in [('HEDR',struct.pack('<fII',1.0,len(records),0x800))] + [(s,b) for m in masters for s,b in [('MAST',m.encode()+b'\0'),('DATA',bytes(8))]])
    output = HEADER.pack(b'TES4',len(head),flags,0,0,131,0)+head
    for r in records:
        body = b''.join(pack_sub(s,b) for s,b in r.subs)
        if r.flags & 0x40000:
            body = struct.pack('<I',len(body))+zlib.compress(body)
        output += HEADER.pack(r.kind.encode(),len(body),r.flags,r.raw_id,0,r.version,r.unknown)+body
    return output


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEMP)
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.weapon = record('Weapon.esp','WEAP',0x1000800, [('EDID',b'Rifle\0')], ['Fallout4.esm'])
        self.base_weapon = record('Fallout4.esm','WEAP',0x900, [('EDID',b'BaseRifle\0')])
        self.list = record('Override.esp','LVLI',0x1234,[('EDID',b'Rifles\0'),('LVLD',b'\0'),('LVLF',b'\1'),('LLCT',b'\1'),lvlo(0x1000800,10)],['Fallout4.esm','Weapon.esp'])
        self.winners = {r.key:r for r in [self.weapon,self.base_weapon,self.list]}
        self.histories = {key:[r] for key,r in self.winners.items()}
        self.order = ['Fallout4.esm','Weapon.esp','Override.esp']
        self.rule = {'flags':1,'chance':0,'entries':self.list.entries()}

    def write_read(self, blob, name='Patch.esp'):
        path=self.folder/name
        path.write_bytes(blob)
        return read_plugin(path)

    def test_patch_remaps_master_indices_and_stable_identity(self):
        self.list.masters=['Unused.esm','Fallout4.esm','Weapon.esp']
        self.list.raw_id=0x1001234
        self.list.subs[-1]=lvlo(0x2000800,10)
        self.rule['entries']=self.list.entries()
        self.order=['Unused.esm']+self.order
        blob,masters=build_patch({self.list.key:self.rule},self.winners,self.histories,self.order)
        head,rs=self.write_read(blob)
        self.assertEqual(rs[0].key,'fallout4.esm:001234')
        self.assertEqual(rs[0].entries()[0]['target'],'weapon.esp:000800')
        self.assertEqual(head.flags,0)
        self.assertNotIn('Override.esp',masters)

    def test_light_plugin_uses_file_local_identity(self):
        h,rs=self.write_read(wrap([self.weapon],['Fallout4.esm'],0x200),'Weapon.esp')
        self.assertEqual(rs[0].key,'weapon.esp:000800')
        self.assertTrue(h.flags & 0x200)

    def test_compressed_and_extended_subrecords(self):
        self.weapon.flags|=0x40000
        self.weapon.subs.append(('DESC',b'x'*70000))
        _,rs=self.write_read(wrap([self.weapon],['Fallout4.esm']),'Weapon.esp')
        self.assertEqual(rs[0].first('DESC'),b'x'*70000)

    def test_truncated_and_corrupt_inputs_fail(self):
        for data in [b'WEAP',wrap([self.weapon])[:-3],HEADER.pack(b'TES4',1000,0,0,0,131,0)]:
            with self.assertRaises(ValueError):self.write_read(data)
        with self.assertRaises(ValueError):subrecords(pack_sub('EDID',b'name')[:-1])
        with self.assertRaises(ValueError):subrecords(struct.pack('<4sHI',b'XXXX',4,42))

    def test_old_list_chance_is_zero_and_upgraded_on_write(self):
        self.list.version=67
        self.list.subs[-1]=lvlo(0x1000800,chance=92)
        self.rule['entries']=self.list.entries()
        self.assertEqual(self.rule['entries'][0]['chance'],0)
        blob,_=build_patch({self.list.key:self.rule},self.winners,self.histories,self.order)
        _,rs=self.write_read(blob)
        self.assertEqual(rs[0].version,69)
        self.assertEqual(rs[0].entries()[0]['chance'],0)

    def test_unknown_fields_and_unresolved_references_rejected(self):
        self.list.subs.append(('ZZZZ',b'\0'*4))
        with self.assertRaisesRegex(ValueError,'unknown LVLI'):build_patch({self.list.key:self.rule},self.winners,self.histories,self.order)
        self.list.subs.pop()
        self.rule['entries'][0]['target']='missing.esp:000800'
        with self.assertRaisesRegex(ValueError,'Unresolved'):build_patch({self.list.key:self.rule},self.winners,self.histories,self.order)

    def test_entry_limits_and_quantity_validation(self):
        self.rule['entries']*=256
        with self.assertRaisesRegex(ValueError,'255'):build_patch({self.list.key:self.rule},self.winners,self.histories,self.order)
        self.rule['entries']=self.list.entries()
        self.rule['entries'][0]['count']=0
        with self.assertRaisesRegex(ValueError,'count'):build_patch({self.list.key:self.rule},self.winners,self.histories,self.order)

    def test_faction_rank_not_remapped_as_formid(self):
        faction=record('Fallout4.esm','FACT',0x200)
        self.winners[faction.key]=faction;self.histories[faction.key]=[faction]
        self.list.subs.append(('COED',struct.pack('<Iif',0x200,-1,0.5)))
        self.rule['entries']=self.list.entries()
        blob,_=build_patch({self.list.key:self.rule},self.winners,self.histories,self.order)
        _,rs=self.write_read(blob)
        self.assertEqual(rs[0].first('COED'),struct.pack('<Iif',0x200,-1,0.5))

    def test_npc_ownership_global_remapped(self):
        npc=record('Weapon.esp','NPC_',0x1000900,masters=['Fallout4.esm'])
        glob=record('Fallout4.esm','GLOB',0x300)
        for r in [npc,glob]:self.winners[r.key]=r;self.histories[r.key]=[r]
        self.list.subs.append(('COED',struct.pack('<IIf',0x1000900,0x300,1.0)))
        self.list.subs += [('LVLG',struct.pack('<I',0x300)),('LLKC',struct.pack('<II',0x300,10))]
        self.rule['entries']=self.list.entries()
        blob,_=build_patch({self.list.key:self.rule},self.winners,self.histories,self.order)
        _,rs=self.write_read(blob)
        self.assertEqual(rs[0].resolve(u32(rs[0].first('COED'))),npc.key)
        self.assertEqual(rs[0].resolve(u32(rs[0].first('COED'),4)),glob.key)

    def test_vmad_object_array_and_removed_property(self):
        def string(s):return struct.pack('<H',len(s))+s.encode()
        data=struct.pack('<HHH',6,2,1)+string('Injector')+struct.pack('<BH',0,2)
        data+=string('Lists')+struct.pack('<BBI',11,1,2)+struct.pack('<HHI',0,65535,0x1234)+struct.pack('<HHI',0,65535,0x1000800)
        data+=string('Removed')+struct.pack('<BBHHI',1,3,0,65535,0x1234)
        self.list.subs.append(('VMAD',data))
        refs=vmad_objects(self.list)
        self.assertEqual(refs[0]['target'],self.list.key)
        self.assertEqual(refs[1]['target'],self.weapon.key)
        self.assertTrue(refs[2]['removed'])

    def engine(self):
        e=Engine(self.folder/'workspace');e.winners=self.winners;e.histories=self.histories
        e.status['phase']='ready';e.context={'instance':'D:/Test','profile':'A','order':self.order}
        return e

    def test_cycles_rejected_without_changing_draft(self):
        e=self.engine();rule=copy.deepcopy(self.rule);rule['entries'][0]['target']=self.list.key
        with self.assertRaisesRegex(ValueError,'cycle'):e.set_rule(self.list.key,rule)
        self.assertEqual(e.rules,{})

    def test_undo_save_load(self):
        e=self.engine();self.rule['chance']=10;e.set_rule(self.list.key,self.rule);e.save();e.discard();e.load()
        self.assertIn(self.list.key,e.rules)
        e.undo_rule();self.assertEqual(e.rules,{})

    def test_level_preview_respects_highest_vs_all_eligible(self):
        e=self.engine();rule=copy.deepcopy(self.rule);rule['entries']+=[dict(rule['entries'][0],level=25)]
        rule['flags']=0;e.set_rule(self.list.key,rule)
        self.assertEqual(len(e.eligibility(self.list.key,30)['entries']),1)
        rule['flags']=1;e.set_rule(self.list.key,rule)
        self.assertEqual(len(e.eligibility(self.list.key,30)['entries']),2)

    def test_virtual_profile_uses_only_enabled_plugins(self):
        root=self.folder/'MO2';profile=root/'profiles'/'Test';profile.mkdir(parents=True)
        data=root/'Game'/'Data';data.mkdir(parents=True)
        (root/'ModOrganizer.ini').write_text('[General]\nselected_profile=@ByteArray(Test)\ngamePath='+str(data.parent)+'\n')
        (profile/'plugins.txt').write_text('*Weapon.esp\nDisabled.esp\n')
        (profile/'loadorder.txt').write_text('Fallout4.esm\nFallout4_VR.esm\nWeapon.esp\nDisabled.esp\n')
        (profile/'modlist.txt').write_text('+High\n+Low\n')
        for name in ['Fallout4.esm','Fallout4_VR.esm','Weapon.esp','Disabled.esp']:(data/name).write_bytes(b'base')
        for name in ['High','Low']:
            folder=root/'mods'/name;folder.mkdir(parents=True);(folder/'Weapon.esp').write_bytes(name.encode())
        with patch('llmaker.engine.injected_module',return_value=Path('D:/MO2/usvfs_x64.dll')):
            context=resolve_profile(root)
        self.assertEqual(context['files']['weapon.esp'].parent,data)
        self.assertNotIn('Disabled.esp',context['order'])
        with patch('llmaker.engine.injected_module',return_value=None):
            with self.assertRaisesRegex(ValueError,'Launch LL Maker'):resolve_profile(root)

    def test_export_readback_and_changed_source_protection(self):
        e=self.engine()
        files={}
        for name,records,masters in [('Fallout4.esm',[self.base_weapon],[]),('Weapon.esp',[self.weapon],['Fallout4.esm']),('Override.esp',[self.list],self.list.masters)]:
            path=self.folder/name;path.write_bytes(wrap(records,masters));files[name.lower()]=path
        e.context.update(excluded=[],files=files)
        self.rule['chance']=20;e.set_rule(self.list.key,self.rule)
        with patch('llmaker.engine.resolve_profile',return_value=e.context):
            result=e.export(e.revision)
            header,records=read_plugin(result['path'])
            self.assertEqual(records[0].first('LVLD'),b'\x14')
            self.assertEqual(header.flags,0)
            original_output=Path(result['path']).read_bytes()
            self.list.subs.append(('LVSG',struct.pack('<I',0x300)))
            files['override.esp'].write_bytes(wrap([self.list],self.list.masters))
            self.list.subs.pop()
            with self.assertRaisesRegex(ValueError,'changed on disk'):e.export(e.revision)
            self.assertEqual(Path(result['path']).read_bytes(),original_output)


if __name__=='__main__':unittest.main()
