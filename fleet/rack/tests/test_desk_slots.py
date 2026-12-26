"""U3.2: complete desk path with fake SSH, private controllers and no real binaries."""
import safety
import copy
import io
import json
import os
import importlib.util
from contextlib import redirect_stdout
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from test_slots import control, FakePueue, accion, BASE, load_control, pinned_table_source
import test_actions


class DeskChannelTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='rack-u32-',dir='/tmp');self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.now=1794664799.0  # 2026-11-14 13:59:59 UTC
        safety.desk_config(self, self.root)
        self.p=FakePueue();self.p.groups={g:dict(status='Running',parallel_tasks=n) for g,n in control.desk_profile(self.now).items()}
        self.engine=control.MiniControl(self.p,self.root/'host',clock=lambda:self.now,generation=lambda:'linux-proc-v1:1111111111111111111111111111111111111111111111111111111111111111',host='desk')
        with control.locked(self.engine.directory):self.engine.adopt()
        self.host=dict(id='desk',transport='ssh',actions=dict(transport='ssh',reason=None,
                       controllers=copy.deepcopy(accion.CONTROLLERS),argv=list(accion.DESK_ARGV)))
        self.payload=dict(now=self.now,hosts=[dict(id='desk',fresh=True,age=0,snapshot={})])
        self.calls=[]
        def execute(host,target,wire,timeout):
            self.assertEqual(target,'host-control');self.calls.append(copy.deepcopy(wire))
            return self.engine.handle(wire)
        self.execute=execute
        self.actions=accion.Actions([self.host],self.root/'rack',lambda:self.payload,execute,clock=lambda:self.now)

    def request(self,ident='desk-slots-0001',dry_run=False):
        v=self.engine.view()
        return dict(schema=accion.SCHEMA,op='slots',host='desk',action_id=ident,dry_run=dry_run,
                    expected={k:v[k] for k in ('revision','policy_hash','generation','mode','slots')},change=dict(group='jale',delta=-1))

    def test_desk_post_undo_and_sanitized_expiration_no_private_fields(self):
        request=self.request();code,answer=self.actions.post(request)
        self.assertEqual((code,answer['status']),(200,'applied'))
        self.assertEqual(answer['result']['expires_at'],1794664800.0)
        self.assertEqual(answer['result']['observed']['jale'],5)
        self.assertNotIn('before_overrides',json.dumps(answer))
        undo=self.request('desk-undo-0001');undo.update(op='undo',undo_of=request['action_id']);del undo['change']
        self.assertEqual(self.actions.post(undo)[1]['status'],'applied')
        self.assertEqual(self.p.calls,[('jale',5),('jale',6)])

    def test_status_preserves_pre_caja_receipt_for_original_request(self):
        request = self.request()
        wire = {k: v for k, v in request.items() if k not in ('schema', 'host')}
        wire['schema'] = control.HOST_SCHEMA
        receipt = self.engine.handle(wire)
        self.assertEqual(receipt['status'], 'applied')

        old_request = copy.deepcopy(request)
        del old_request['expected']['slots']['caja']
        for field in ('before', 'desired', 'observed'):
            receipt['result'][field] = {g: n for g, n in receipt['result'][field].items() if g != 'caja'}
        receipt['result']['cap'] = 18
        safe = accion.host_channel.sanitize(old_request, receipt, 'status')
        self.assertEqual(safe['status'], 'applied')
        self.assertEqual(safe['result']['cap'], 18)
        self.assertEqual(safe['result']['applied'], ['jale'])
        with self.assertRaises(ValueError):
            accion.host_channel.sanitize(request, receipt, 'status')
        with self.assertRaises(ValueError):
            accion.host_channel.validate(old_request)

    def test_acepta_las_dos_tablas_del_desk_y_rechaza_mezclas(self):
        # SEN-9774: the rack is deployed before the table changes and survives its reversal.
        other = load_control('mitote_tren_control', Path(control.__file__), 'mitote-tren@1')
        self.assertEqual({frozenset(t) for t in control.DESK_TABLES.values()}, set(accion.host_channel.DESK_TABLES))
        p = FakePueue(); p.groups = {g: dict(status='Running', parallel_tasks=n) for g, n in other.desk_profile(self.now).items()}
        engine = other.MiniControl(p, self.root/'host-mitote-tren', clock=lambda: self.now,
                                   generation=lambda: 'linux-proc-v1:' + '1'*64, host='desk')
        with other.locked(engine.directory): engine.adopt()
        caja, mitote = self.engine.view(), engine.view()
        for view, table in ((caja, control), (mitote, other)):
            safe = accion.host_channel.control(view, 'desk')
            self.assertEqual((safe['slots'], safe['cap']), (table.desk_profile(self.now), 20))
            self.assertEqual(safe['tables'], {m: table.mode_profile(m) for m in ('dia', 'noche')})
        self.assertIn('mitote-tren', mitote['slots'])
        mixed = (dict(mitote, desired=caja['desired']), dict(caja, desired=mitote['desired']),
                 dict(mitote, tables=caja['tables']), dict(caja, tables=mitote['tables']),
                 dict(mitote, tables=dict(mitote['tables'], dia=dict(caja['tables']['dia'], **{'mitote-tren': 1}))))
        for bad in mixed:
            with self.subTest(slots=sorted(bad['slots']), desired=sorted(bad['desired'])), self.assertRaises(ValueError):
                accion.host_channel.control(bad, 'desk')
        v = engine.view()
        request = dict(schema=accion.SCHEMA, op='slots', host='desk', action_id='mitote-tren-0001', dry_run=False,
                       expected={k: v[k] for k in ('revision', 'policy_hash', 'generation', 'mode', 'slots')},
                       change=dict(group='mitote-tren', delta=-1))
        self.assertEqual(accion.host_channel.validate(request), request)
        request = dict(request, action_id='mitote-tren-0002', dry_run=True, change=dict(group='jale', delta=-1))
        wire = {k: x for k, x in request.items() if k not in ('schema', 'host')}
        wire['schema'] = control.HOST_SCHEMA
        receipt = engine.handle(wire)
        self.assertEqual(accion.host_channel.sanitize(request, receipt, 'slots')['status'], 'dry_run')
        receipt['result']['desired'] = {g: n for g, n in receipt['result']['desired'].items() if g != 'mitote-tren'}
        with self.assertRaises(ValueError):
            accion.host_channel.sanitize(request, receipt, 'slots')

    def test_acepta_el_tope_de_noche_de_cada_tabla_y_rechaza_el_ajeno(self):
        # mitote-tren@2 baja jale de noche: el rack se despliega antes y sigue leyendo la anterior.
        self.assertEqual({(m, sum(row[m] for row in t.values())) for t in control.DESK_TABLES.values() for m in ('dia', 'noche')},
                         set(accion.host_channel.DESK_CAPS))
        views = {}
        for name, cap in (('mitote-tren@1', 20), ('mitote-tren@2', 16)):
            other = load_control('table_control', Path(control.__file__), name)
            p = FakePueue(); p.groups = {g: dict(status='Running', parallel_tasks=n) for g, n in other.desk_profile(self.now).items()}
            engine = other.MiniControl(p, self.root/name, clock=lambda: self.now,
                                       generation=lambda: 'linux-proc-v1:' + '1'*64, host='desk')
            with other.locked(engine.directory): engine.adopt()
            views[cap] = view = engine.view()
            safe = accion.host_channel.control(view, 'desk')
            self.assertEqual((safe['mode'], safe['cap'], safe['tables']), ('noche', cap, view['tables']))
            request = dict(schema=accion.SCHEMA, op='slots', host='desk', action_id='tope-noche-0001', dry_run=True,
                           expected={k: view[k] for k in ('revision', 'policy_hash', 'generation', 'mode', 'slots')},
                           change=dict(group='jale', delta=-1))
            wire = {k: x for k, x in request.items() if k not in ('schema', 'host')}
            receipt = engine.handle(dict(wire, schema=other.HOST_SCHEMA))
            self.assertEqual(accion.host_channel.sanitize(request, receipt, 'slots')['result']['cap'], cap)
        low, high = views[16], views[20]
        for bad in (dict(low, cap=20), dict(high, cap=16), dict(low, tables=high['tables']), dict(low, cap=17),
                    dict(low, tables=dict(low['tables'], dia=low['tables']['noche']))):
            with self.subTest(cap=bad['cap']), self.assertRaises(ValueError):
                accion.host_channel.control(bad, 'desk')

    def test_linux_generation_token_roundtrips_and_legacy_expected_is_stale(self):
        _, caps=self.actions.post(dict(schema=accion.SCHEMA,op='host_capabilities',host='desk'))
        token=caps['generation']
        self.assertRegex(token,'^linux-proc-v1:[0-9a-f]{64}$')
        request=self.request('linux-token-0001',dry_run=True)
        request['expected']['generation']=token
        self.assertEqual(self.actions.post(request)[1]['status'],'dry_run')
        self.assertEqual(self.calls[-1]['expected']['generation'],token)
        request=self.request('legacy-token-0001')
        request['expected']['generation']='a'*64
        _, answer=self.actions.post(request)
        self.assertEqual((answer['status'],answer['error']['code']),('conflict','stale_state'))
        self.assertEqual(self.p.calls,[])

    def test_lost_post_queries_same_id_then_event_aborts_pending(self):
        def lost(*a,**kw):
            with patch.object(self.engine,'reconcile',side_effect=OSError('RPC lost')):self.execute(*a,**kw)
            raise OSError('transport lost')
        r=self.request();self.actions.executor=lost
        self.assertEqual(self.actions.post(r)[1]['status'],'unknown')
        self.assertEqual(self.actions.post(r)[1]['status'],'unknown')
        self.now+=1;self.payload['now']=self.now
        self.assertTrue(self.engine.reconcile())
        self.actions.executor=self.execute
        answer=self.actions.get(r['action_id'])[1]
        self.assertEqual(answer['status'],'aborted')
        self.assertEqual(answer['error']['code'],'expired')
        self.assertEqual([c['op'] for c in self.calls],['slots','status'])
        self.assertIsNone(answer['result']['undo_of'])

    def test_lost_expired_undo_rejection_is_terminal_without_repeating(self):
        r=self.request();self.actions.post(r)
        undo=self.request('desk-undo-0001');undo.update(op='undo',undo_of=r['action_id']);del undo['change']
        self.now+=1;self.payload['now']=self.now
        def lose(*a,**kw):self.execute(*a,**kw);raise OSError('lost reply')
        self.actions.executor=lose
        self.assertEqual(self.actions.post(undo)[1]['status'],'unknown')
        self.actions.executor=self.execute
        code,answer=self.actions.get(undo['action_id'])
        self.assertEqual((code,answer['status'],answer['error']['code']),(409,'conflict','undo_conflict'))
        self.assertEqual(self.p.calls,[('jale',5)])

    def test_lost_missed_timer_conflict_recovers_bound_receipt_without_resend(self):
        self.actions.post(self.request())
        self.now+=1;self.payload['now']=self.now
        r=self.request('missed-lost-0001')
        def lose(*a,**kw):self.execute(*a,**kw);raise OSError('lost schedule response')
        self.actions.executor=lose
        self.assertEqual(self.actions.post(r)[1]['status'],'unknown')
        calls=copy.deepcopy(self.p.calls)
        self.actions.executor=self.execute
        code,answer=self.actions.get(r['action_id'])
        self.assertEqual((code,answer['status'],answer.get('effects')),(409,'conflict',True))
        self.assertEqual(answer['control']['slots'],control.desk_profile(self.now))
        self.assertEqual(self.p.calls,calls)
        self.assertEqual([c['op'] for c in self.calls],['slots','slots','status'])
        raw=self.engine.handle(dict(schema=control.HOST_SCHEMA,op='status',action_id=r['action_id']))
        for field,value in (('schedule_recovery',None),('schedule_recovery',True),('schedule_recovery',self.now-3600),
                            ('receipt_digest','0'*64),('control',None),('error',dict(code='busy'))):
            with self.subTest(field=field,value=value), self.assertRaises(ValueError):
                accion.host_channel.sanitize(r,dict(raw,**{field:value}),'status')

    def test_host_old_unsupported_and_unknown_receipts_never_resend(self):
        old=dict(schema='rack-cancel-result@1',error=dict(code='invalid_request'))
        self.actions.executor=lambda *a,**k:old
        self.assertEqual(self.actions.post(dict(schema=accion.SCHEMA,op='host_capabilities',host='desk'))[1]['status'],'unsupported')
        self.assertEqual(self.actions.post(self.request())[0],409)
        r=self.request('desk-unknown-01')
        self.actions.executor=lambda *a,**k:dict(schema='rack-host-result@1',status='unknown',action_id=r['action_id'])
        self.assertEqual(self.actions.post(r)[1]['status'],'unknown')
        self.actions.executor=lambda *a,**k:old
        self.assertEqual(self.actions.get(r['action_id'])[1]['status'],'unknown')
        self.assertEqual(self.p.calls,[])

    def test_host_digest_different_body_and_dry_run_are_separate(self):
        before=self.engine.path.read_bytes()
        self.assertEqual(self.actions.post(self.request(dry_run=True))[1]['status'],'dry_run')
        self.assertEqual(self.engine.path.read_bytes(),before)
        self.assertEqual(self.p.calls,[])
        r=self.request();self.actions.post(r)
        other=copy.deepcopy(r);other['change']['group']='otros'
        self.assertEqual(self.actions.post(other)[0],409)
        self.assertEqual(self.p.calls,[('jale',5)])

    def test_executor_forced_envelope_fixed_key_expanded_paths_no_shell(self):
        calls=[]
        def exchange(argv,request,runner,env,timeout):
            calls.append((argv,request,env,timeout))
            return 0,dict(schema='rack-host-result@1',status='unknown',action_id=request['request']['action_id'])
        wire=dict(schema=control.HOST_SCHEMA,op='status',action_id='desk-slots-0001')
        with patch.object(accion.desk_channel,'exchange',side_effect=exchange):
            answer=accion.Executor(home=self.root)(self.host,'host-control',wire,timeout=3)
        self.assertEqual(answer['status'],'unknown')
        argv,envelope,env,timeout=calls[0]
        self.assertEqual(argv,[a.replace('~/',str(self.root)+'/') for a in accion.DESK_ARGV[:-1]]
                         + [safety.DESK_DESTINATION])
        self.assertEqual(envelope,dict(schema='rack-desk-action@1',target='host-control',request=wire))
        self.assertEqual(timeout,3);self.assertEqual(set(env),{'HOME','PATH','TMPDIR'})
        self.assertNotIn('launcher',envelope)
        self.assertNotIn(wire['action_id'],' '.join(argv))

    def test_missing_destination_rejects_host_mutation_without_sending(self):
        accion._desk_config_path().unlink()
        runner = Mock()
        self.actions.executor = accion.Executor(runner=runner, home=self.root)
        request = self.request()
        _, answer = self.actions.post(request)
        self.assertEqual(answer['status'], 'rejected')
        self.assertEqual(answer['error']['code'], 'preflight_unavailable')
        self.assertIs(answer.get('effects'), False)
        self.assertEqual(self.actions.get(request['action_id'])[1], answer)
        runner.assert_not_called()

    def test_dispatcher_fixed_controller_and_closed_envelope_and_status_disabled(self):
        desk=accion.desk_channel
        controller=self.root/'control.py'
        controller.write_text('import json,sys\nr=json.load(sys.stdin)\nprint(json.dumps(dict(schema="rack-host-result@1",action_id=r.get("action_id"),status="unknown")))\n')
        processes=[]
        def runner(argv,**kwargs):
            self.assertEqual(argv,['/usr/bin/python3','-I',str(controller),'rack','--host','desk'])
            self.assertTrue(kwargs['start_new_session']);self.assertEqual(kwargs['cwd'],'/')
            process=subprocess.Popen(argv,**kwargs);processes.append(process);return process
        wire=dict(schema=control.HOST_SCHEMA,op='status',action_id='desk-slots-0001')
        envelope=dict(schema='rack-desk-action@1',target='host-control',request=wire)
        with patch.object(desk,'HOST_CONTROLLER',controller),patch.object(desk,'SWITCH',self.root/'switch'):
            desk.SWITCH.touch()
            answer,code=desk.handle(json.dumps(envelope).encode(),runner)
            self.assertEqual((code,answer['status']),(0,'unknown'))
            for invalid in (dict(envelope,launcher='jale'),dict(envelope,target='other'),dict(envelope,argv=['sh']),
                            dict(envelope,request=dict(wire,op='mode')),dict(envelope,request=dict(wire,actor='Felix'))):
                self.assertEqual(desk.handle(json.dumps(invalid).encode(),runner)[1],2)
        self.assertEqual(len(processes),1);self.assertTrue(all(p.poll() is not None for p in processes))

    def test_desk_host_capabilities_snapshots_and_ui(self):
        v=self.engine.view();safe=accion.host_channel.control(v,'desk')
        self.assertEqual((safe['cap'],safe['mode']),(20,'noche'))
        self.assertEqual(safe['next_event'],1794664800)
        for key,value in (('cap',7),('mode','fijo'),('expires_at',True),('next_event',True)):
            with self.assertRaises(ValueError):accion.host_channel.control(dict(v,**{key:value}),'desk')
        fixture=dict(now=self.now,tickets={},hosts=[dict(id='desk',name='Desk · WSL',fresh=True,age=0,estimates={},actions=dict(reason=None),
            snapshot=dict(control=safe,groups=[dict(name=g,slots=n,status='Running') for g,n in control.desk_profile(self.now).items()],
                          tasks=[],cpu=dict(cores=12,load=[1,1,1]),mem=dict(total=32*1024**3,available=24*1024**3,swap_total=0,swap_used=0)))])
        source=(BASE/'index.html').read_text().split('<script>',1)[1].split('</script>',1)[0]
        result=subprocess.run(['node',str(BASE/'tests/slots-ui-check.js')],input=json.dumps(dict(js=source,fixture=fixture,scenario='desk')),
                              text=True,capture_output=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn('UI desk OK',result.stdout)

    def test_foreign_work_diagnostic_is_sanitized_and_host_rejection_is_terminal(self):
        self.actions.post(self.request())
        original=self.p.status
        def status():
            value=original()
            value['tasks']={'1':dict(group='outside',status={'Running':{}},command='private-secret',envs={'token':'private-secret'})}
            return value
        with patch.object(self.p,'status',side_effect=status):
            raw=self.engine.view()
            safe=accion.host_channel.control(raw,'desk')
            self.assertEqual(safe.get('foreign_work'),1)
            self.assertNotIn('private-secret',json.dumps(safe))
            for invalid in (True,-1,'1',{}):
                with self.assertRaises(ValueError):accion.host_channel.control(dict(raw,foreign_work=invalid),'desk')
            r=self.request('foreign-channel-01');r['change']['delta']=1
            code,answer=self.actions.post(r)
            self.assertEqual((code,answer['status'],(answer.get('error') or {}).get('code')),
                             (409,'rejected','foreign_work'))
            self.assertEqual(self.actions.get(r['action_id'])[1]['status'],'rejected')
            self.assertEqual(self.p.calls,[('jale',5)])

    def test_desk_authorization_still_fresh_owner_host_origin(self):
        self.owner=Mock();self.owner.allows.return_value=True;self.data=self.payload
        for headers in ({'Origin':None},{'Origin':'http://evil:8788'},{'Host':'evil:8788'},{'X-Rack-Action':None}):
            self.assertEqual(test_actions.AuthorizationTests.handler(self,self.request(),**headers)[0],403)
        self.assertEqual(self.p.calls,[])
        self.assertEqual(test_actions.AuthorizationTests.handler(self,self.request())[0],200)
        self.owner.allows.assert_called_with('100.100.0.2',fresh=True)


FAKE_PUEUE = '''import json
from pathlib import Path

class FilePueue:
    """Pueue en un JSON de /tmp; nunca el binario real."""
    def __init__(self, path):
        self.path, self.timeout = Path(path), None
    def status(self):
        return json.loads(self.path.read_text())
    def save(self, state, call):
        self.path.write_text(json.dumps(state))
        with self.path.with_suffix('.calls').open('a') as stream:
            stream.write(json.dumps(call) + '\\n')
    def parallel(self, group, number):
        state = self.status(); state['groups'][group]['parallel_tasks'] = number
        self.save(state, ['parallel', group, number])
    def call(self, *args):
        assert args[0] in ('pause', 'start'), args
        state = self.status(); state['groups'][args[-1]]['status'] = 'Paused' if args[0] == 'pause' else 'Running'
        self.save(state, list(args))
'''

WRAPPER = """import importlib.util,json,sys,os
from pathlib import Path
root=Path(__file__).resolve().parent
def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
spec=importlib.util.spec_from_file_location('control',{control!r});c=importlib.util.module_from_spec(spec)
exec(compile(Path({fixture!r}).read_text(),{control!r},'exec'),c.__dict__);fake=load('fake',root/'fakepueue.py')
assert sys.argv[1:]==['rack','--host','desk'],sys.argv
assert sys.flags.isolated==1
(root/'seen.json').write_text(json.dumps(dict(argv=sys.argv,isolated=sys.flags.isolated)))
c.Pueue=lambda *a:fake.FilePueue(root/'pueue.json')
c.desk_generation=lambda *a:'linux-proc-v1:2222222222222222222222222222222222222222222222222222222222222222'
Original=c.MiniControl
c.MiniControl=lambda p,d,**kw:Original(p,d,clock=lambda:1794664799.,**kw)
c.main()
"""


class DeskForcedChannelTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='rack-u32-forced-',dir='/tmp')
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        safety.desk_config(self, self.root)
        (self.root/'fakepueue.py').write_text(FAKE_PUEUE)
        self.controller=self.root/'control.py'
        fixture=self.root/'desk-control.py'
        fixture.write_text(pinned_table_source((BASE.parent/'pueue-desk/control.py').read_text(),'caja@1'))
        self.controller.write_text(WRAPPER.format(control=str(BASE.parent/'pueue-desk/control.py'),fixture=str(fixture)))
        self.table=control.desk_profile(1794664799.)
        groups={g:dict(status='Running',parallel_tasks=n) for g,n in self.table.items()}
        groups['default']=dict(status='Paused',parallel_tasks=1)
        (self.root/'pueue.json').write_text(json.dumps(dict(groups=groups,tasks={})))
        spec=importlib.util.spec_from_file_location('file_pueue',self.root/'fakepueue.py')
        fake=importlib.util.module_from_spec(spec);spec.loader.exec_module(fake)
        self.directory=self.root/'home/.local/state/pao/pueue-desk'
        self.engine=control.MiniControl(fake.FilePueue(self.root/'pueue.json'),self.directory,
                                       clock=lambda:1794664799.,generation=lambda:'linux-proc-v1:2222222222222222222222222222222222222222222222222222222222222222',host='desk')
        with control.locked(self.directory):self.engine.adopt()
        shim=self.root/'fake_ssh.py'
        shim.write_text("import importlib.util,json,sys,subprocess\nfrom pathlib import Path\n"
          +"def load(name,path):\n s=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m\n"
          +"load('safety',"+repr(str(BASE/'tests/safety.py'))+")\n"
          +"desk=load('desk',"+repr(str(BASE/'desk_action.py'))+")\n"
          +"root=Path("+repr(str(self.root))+");desk.HOME=root/'home';desk.SWITCH=desk.HOME/'.local/state/pao/rack/actions.disabled'\n"
          +"desk.HOST_CONTROLLER=root/'control.py'\nprocesses=[]\n"
          +"def runner(argv,**kw):\n p=subprocess.Popen(argv,**kw);processes.append(p);return p\n"
          +"answer,code=desk.handle(sys.stdin.buffer.read(),runner)\n"
          +"assert all(p.poll() is not None for p in processes)\n"
          +"(root/'reaped.json').write_text(json.dumps(dict(children=len(processes),reaped=True)))\n"
          +"print(json.dumps(answer));sys.exit(code)\n")
        self.processes=[];self.argv=[]
        def runner(argv,**kw):
            self.argv.append(argv)
            expected=[a.replace('~/',str(self.root)+'/') for a in accion.DESK_ARGV[:-1]] + [safety.DESK_DESTINATION]
            self.assertEqual(argv,expected)
            process=subprocess.Popen(['/usr/bin/python3','-I',str(shim)],**kw)
            self.processes.append(process);return process
        host=dict(id='desk',transport='ssh',actions=dict(transport='ssh',reason=None,
                  controllers=copy.deepcopy(accion.CONTROLLERS),argv=list(accion.DESK_ARGV)))
        payload=dict(now=1794664799.,hosts=[dict(id='desk',fresh=True,age=0,snapshot={})])
        self.actions=accion.Actions([host],self.root/'rack',lambda:payload,
                                   accion.Executor(home=self.root,runner=runner),clock=lambda:1794664799.)
        self.addCleanup(self.reaped)

    def reaped(self):
        self.assertTrue(all(p.poll() is not None for p in self.processes))
        if self.processes:
            self.assertTrue(json.loads((self.root/'reaped.json').read_text())['reaped'])

    def calls(self):
        target=self.root/'pueue.calls'
        return [json.loads(line) for line in target.read_text().splitlines()] if target.exists() else []

    def capabilities(self):
        return self.actions.post(dict(schema=accion.SCHEMA,op='host_capabilities',host='desk'))[1]

    def request(self, ident='forced-slots-0001', delta=-1):
        v=self.capabilities()
        return dict(schema=accion.SCHEMA,op='slots',host='desk',action_id=ident,dry_run=False,
                    expected={k:v[k] for k in ('revision','policy_hash','generation','mode','slots')},
                    change=dict(group='jale',delta=delta))

    def test_end_to_end_forced_slots_undo_receipts_and_ensayo(self):
        caps=self.capabilities()
        self.assertEqual((caps.get('status'),caps.get('slots'),caps.get('cap')),('ok',self.table,20))
        self.assertTrue(caps['capabilities']['slots'])
        r=self.request()
        self.assertEqual(self.actions.post(dict(r,action_id='forced-trial-001',dry_run=True))[1]['status'],'dry_run')
        self.assertEqual(self.calls(),[])
        code,answer=self.actions.post(r)
        self.assertEqual((code,answer['status']),(200,'applied'))
        self.assertEqual(answer['result']['expires_at'],1794664800.)
        self.assertEqual(self.calls(),[['parallel','jale',5]])
        self.assertEqual(self.actions.get(r['action_id'])[1],answer)
        self.assertEqual(self.actions.post(r)[1],answer)
        self.assertEqual(len(self.calls()),1)
        undo=self.request('forced-undo-0001');del undo['change'];undo.update(op='undo',undo_of=r['action_id'])
        self.assertEqual(self.actions.post(undo)[1]['status'],'applied')
        self.assertEqual(self.calls(),[['parallel','jale',5],['parallel','jale',6]])
        seen=json.loads((self.root/'seen.json').read_text())
        self.assertEqual((seen['argv'][1:],seen['isolated']),(['rack','--host','desk'],1))
        self.assertEqual(json.loads((self.root/'reaped.json').read_text()),dict(children=1,reaped=True))

    def test_unadopted_and_missing_controller_degrade_without_effects(self):
        # Only our synthetic authority is removed; no shared daemon is contacted.
        for path in self.directory.iterdir():path.unlink()
        self.directory.rmdir()
        caps=self.capabilities()
        self.assertEqual(caps['status'],'unsupported')
        self.assertFalse(caps['capabilities']['slots'])
        r=dict(schema=accion.SCHEMA,op='slots',host='desk',action_id='forced-absent-01',dry_run=False,
               expected=dict(revision=1,policy_hash=control.DESK_POLICY_HASH,generation='linux-proc-v1:2222222222222222222222222222222222222222222222222222222222222222',mode='noche',slots=self.table),
               change=dict(group='jale',delta=-1))
        self.assertEqual(self.actions.post(r)[1]['status'],'unsupported')
        self.assertFalse(self.directory.exists())
        self.controller.unlink()
        self.assertEqual(self.capabilities()['status'],'unsupported')
        self.assertEqual(self.calls(),[])

    def test_forced_channel_cap_and_host_switch_reject_before_effect(self):
        code,answer=self.actions.post(self.request(delta=1))
        self.assertEqual((code,answer['status'],(answer.get('error') or {}).get('code')),
                         (409,'rejected','invalid_request'))
        switch=self.directory/'slots.disabled';switch.touch()
        r=dict(schema=accion.SCHEMA,op='slots',host='desk',action_id='forced-disabled1',dry_run=False,
               expected={k:self.engine.view()[k] for k in ('revision','policy_hash','generation','mode','slots')},
               change=dict(group='jale',delta=-1))
        self.assertEqual(self.actions.post(r)[1]['error']['code'],'disabled')
        self.assertEqual(self.calls(),[])


if __name__=='__main__':unittest.main()
