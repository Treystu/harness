# ruff: noqa: E701, E702
"""Independent event-ring byte, payload, gap, HTTP and client regressions.

Only process-local synthetic events and OS-assigned loopback server ports.
No provider, production UI, existing run, or operator configuration is used.
"""
import json
import shutil
import subprocess
import tempfile
import threading
import tracemalloc
import unittest
from pathlib import Path
from unittest import mock

from harness import events
from harness import server as ui
from tests.test_server import ServerHarness, _request

ROOT = Path(__file__).resolve().parents[1]


def event(seq, task='ui/run-a', **fields):
    return {'seq':seq,'ts':1.25,'type':'fixture','task_id':task,**fields}


class EventBoundTests(unittest.TestCase):
    def test_real_sink_retention_bound_and_heap(self):
        state=ui.UiState();state.install_event_sink();self.addCleanup(state.uninstall_event_sink)
        tracemalloc.start()
        try:
            for i in range(5000):
                events.emit('fixture',task_id='ui/run-a',content=str(i)+'x'*16384)
            retained,peak=tracemalloc.get_traced_memory()
        finally:tracemalloc.stop()
        self.assertLessEqual(state._event_bytes,ui.MAX_EVENT_BYTES)
        self.assertEqual(state._event_bytes,sum(len(row[2]) for row in state.events))
        self.assertLess(len(state.events),ui.MAX_EVENT_BUFFER)
        self.assertGreater(len(state.events),400)
        self.assertTrue(all(type(row[2]) is bytes for row in state.events))
        self.assertGreater(state._events_dropped,0)
        self.assertLess(retained,12*1024*1024)
        self.assertLess(peak,13*1024*1024)
        print(f'event retention: {state._event_bytes} bytes/{len(state.events)} entries; traced retained={retained} peak={peak}')

    def test_small_json_is_exact_and_caller_cannot_mutate_ring(self):
        state=ui.UiState();original=event(1,payload={'nested':['x',7]})
        expected=json.loads(json.dumps(original));state._on_event(original)
        original['payload']['nested'][0]='changed'
        out=state.event_page(0);self.assertEqual(out,{'events':[expected],'last_seq':1})
        out['events'][0]['payload']['nested'][0]='changed again'
        self.assertEqual(state.event_page(0)['events'][0],expected)

    def test_pathological_payload_fits_and_identity_survives(self):
        state=ui.UiState();cyclic=[];cyclic.append(cyclic)
        cases=[event(1,content='😀'*400000),event(2,content='x'*1048576),
               event(3,payload={str(i):['😃'*2048] for i in range(300)}),
               event(4,payload=cyclic,nan=float('nan'),huge=2**100000,other=object()),
               event(5,payload={'a'*500:str(i) for i in range(10)})]
        for case in cases:
            state._on_event(case)
        for row,case in zip(state.events,cases):
            self.assertLessEqual(len(row[2]),ui.MAX_EVENT_PAYLOAD_BYTES)
            decoded=json.loads(row[2]);self.assertIs(decoded['event_payload_truncated'],True)
            for k in ('seq','ts','type','task_id'):self.assertEqual(decoded[k],case[k])
        self.assertEqual(len(state.events),5)
        self.assertEqual(state.event_page(0)['last_seq'],5)

    def test_global_task_and_empty_gap_cursor(self):
        state=ui.UiState()
        with mock.patch.object(ui,'MAX_EVENT_BUFFER',3):
            for seq,task in [(1,'a'),(2,'b'),(3,'a'),(4,'c'),(5,'b'),(6,'c')]:
                state._on_event(event(seq,task))
        global_page=state.event_page(1)
        self.assertEqual([e['seq'] for e in global_page['events']],[4,5,6])
        self.assertEqual(global_page['gap'],{'scope':'global','definite':True,'dropped_total':3,'oldest_seq':4,'resume_after':3})
        # Exact task A lost seq3, no retained A events; cursor still advances.
        a=state.event_page(1,'a');self.assertEqual(a['events'],[]);self.assertEqual(a['last_seq'],3)
        self.assertEqual(a['gap']['task_evicted_through'],3)
        self.assertEqual(a['gap']['known_task_dropped_total'],2)
        self.assertNotIn('gap',state.event_page(a['last_seq'],'a'))
        # B's only lost event was <= its cursor; unrelated evictions are not a task loss.
        b=state.event_page(2,'b');self.assertNotIn('gap',b);self.assertEqual([e['seq'] for e in b['events']],[5])
        self.assertNotIn('gap',state.event_page(0,'not-seen'))

    def test_bounded_task_loss_metadata_is_honest_about_unknown(self):
        state=ui.UiState()
        with mock.patch.object(ui,'MAX_EVENT_BUFFER',1),mock.patch.object(ui,'MAX_EVENT_LOSS_TASKS',2):
            for i in range(1,7):state._on_event(event(i,'task-'+str(i)))
        self.assertEqual(len(state._task_loss),2)
        unknown=state.event_page(0,'task-1')
        self.assertEqual(unknown['gap']['scope'],'task_unknown');self.assertFalse(unknown['gap']['definite'])
        self.assertEqual(unknown['last_seq'],5)
        self.assertNotIn('gap',state.event_page(5,'task-1'))
        known=state.event_page(0,'task-5');self.assertTrue(known['gap']['definite'])

    def test_paginated_tail_does_not_skip_and_legacy_list_is_complete(self):
        state=ui.UiState()
        for i in range(1,8):state._on_event(event(i,content='😀'*100))
        with mock.patch.object(ui,'MAX_EVENT_PAGE_COUNT',2):
            cursor=0;seen=[]
            while True:
                page=state.event_page(cursor);seen += [e['seq'] for e in page['events']]
                cursor=page['last_seq']
                if not page.get('has_more'):break
        self.assertEqual(seen,list(range(1,8)))
        self.assertEqual(cursor,7)
        self.assertEqual(len(state.events_after(0)),7)
        with mock.patch.object(ui,'MAX_EVENT_PAGE_BYTES',3000):
            page=state.event_page(0)
            self.assertTrue(page['has_more'])
            self.assertLessEqual(sum(len(ui._compact_event_bytes(e)) for e in page['events']),3000)

    def test_concurrent_real_bus_preserves_order_and_bound(self):
        state=ui.UiState();state.install_event_sink();self.addCleanup(state.uninstall_event_sink)
        def worker(i):
            for j in range(800):events.emit('fixture',task_id=f'task-{i}',content=str(j)+'x'*512)
        threads=[threading.Thread(target=worker,args=(i,)) for i in range(6)]
        for t in threads:t.start()
        for t in threads:t.join(10);self.assertFalse(t.is_alive())
        seq=[row[0] for row in state.events]
        self.assertEqual(seq,sorted(set(seq)));self.assertLessEqual(len(seq),ui.MAX_EVENT_BUFFER)
        self.assertLessEqual(state._event_bytes,ui.MAX_EVENT_BYTES)
        self.assertEqual(state._events_dropped+len(seq),4800)
        self.assertTrue(state.event_page(0,'task-0')['gap']['definite'])

    def test_durable_terminal_result_independent_of_telemetry(self):
        with tempfile.TemporaryDirectory() as tmp:
            state=ui.UiState(history_dir=Path(tmp));record={'id':'fixture-run','task_id':'ui/fixture-run','kind':'verify',
                'status':'done','result':{'status':'ok','response':'durable truth'},'args':{'prompt':'fixture'},'_cancel':threading.Event()}
            state.runs[record['id']]=record;state._save_run_record(record)
            with mock.patch.object(ui,'MAX_EVENT_BUFFER',1):
                state._on_event(event(1,record['task_id'],status='done'))
                state._on_event(event(2,'another'))
            self.assertTrue(state.event_page(0,record['task_id'])['gap']['definite'])
            self.assertEqual(state.run_public(record,with_result=True)['result']['response'],'durable truth')
            saved=json.loads((Path(tmp)/'ui_runs'/'fixture-run.json').read_text(encoding='utf-8'))
            self.assertEqual(saved['result']['response'],'durable truth')
            # The existing restart-discovery surface only lists interrupted
            # running records; ring eviction must not rewrite this terminal file.
            restarted=ui.UiState(history_dir=Path(tmp))
            self.assertEqual(restarted.recovered_ui_runs(),[])

class EventHttpTests(ServerHarness):
    def test_actual_routes_report_gap_and_do_not_repeat_on_resume(self):
        state=self.httpd.ui
        state.runs['a']={'id':'a','task_id':'ui/a','_cancel':threading.Event(),'status':'done','result':{'response':'ok'}}
        with mock.patch.object(ui,'MAX_EVENT_BUFFER',2):
            for seq,task in [(1,'ui/a'),(2,'ui/b'),(3,'ui/b'),(4,'ui/b')]:state._on_event(event(seq,task))
        conn=self._conn()
        try:
            status,data=_request(conn,'GET','/api/events?after=0');self.assertEqual(status,200)
            self.assertEqual(data['gap']['scope'],'global');self.assertEqual(data['last_seq'],4)
            status,data=_request(conn,'GET','/api/runs/a/events?after=0');self.assertEqual(status,200)
            self.assertTrue(data['gap']['definite']);self.assertEqual(data['events'],[]);self.assertEqual(data['last_seq'],2)
            status,next_data=_request(conn,'GET','/api/runs/a/events?after=2');self.assertEqual(status,200)
            self.assertNotIn('gap',next_data)
            status,result=_request(conn,'GET','/api/runs/a/result');self.assertEqual(status,200)
            self.assertEqual(result['result']['response'],'ok')
        finally:conn.close()

class EventClientTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'),'optional deps: node required')
    def test_actual_run_poll_renders_persistent_notice_and_advances_gap(self):
        source=(ROOT/'harness/ui/app.js').read_text(encoding='utf-8')
        actual=source[source.index('function showRunEventLoss('):source.index('// Live Progress Stepper Updates')]
        script='''const assert=require('node:assert/strict');
let eventSeq=0,runGeneration=1,currentRunId='a',pollTimer=null;
const msg={eventLossNotice:{hidden:true,textContent:''},activeRequests:{stale:1},activeRequestAt:99,stopRequested:false};
let activeAgentMessage=msg;const seen=[];
function handleLiveEvent(ev,agent){seen.push(ev.seq);}
function updateActiveProviderProgress(){} function setTimeout(){return 1;}
async function api(url){return url.includes('/events?')?{gap:{scope:'task',definite:true},last_seq:9,events:[{seq:3,event_payload_truncated:true},{seq:5,type:'fixture'}]}:{status:'running'};}
'''+actual+'''
pollExecution('a',msg,1);setImmediate(()=>{assert.equal(eventSeq,9);assert.deepEqual(seen,[5]);assert.equal(msg.eventLossNotice.hidden,false);assert.match(msg.eventLossNotice.textContent,/progress incomplete/);assert.match(msg.eventLossNotice.textContent,/Final result remains separately available/);assert.deepEqual(msg.activeRequests,{});});
'''
        subprocess.run([shutil.which('node'),'-e',script],check=True,timeout=15,capture_output=True,text=True)
        self.assertIn('class="event-loss-note" role="status"',source)

    @unittest.skipUnless(shutil.which('node'),'optional deps: node required')
    def test_run_poll_does_not_stop_on_terminal_result_with_remaining_pages(self):
        source=(ROOT/'harness/ui/app.js').read_text(encoding='utf-8')
        actual=source[source.index('function showRunEventLoss('):source.index('// Live Progress Stepper Updates')]
        script="""const assert=require('node:assert/strict');
let eventSeq=0,runGeneration=1,currentRunId='a',pollTimer=null;
const msg={eventLossNotice:{hidden:true},activeRequests:{},stopRequested:false};let activeAgentMessage=msg;
let next=null,final=0,count=0;const seen=[];
function handleLiveEvent(ev){seen.push(ev.seq)};function updateActiveProviderProgress(){};
function setTimeout(fn){next=fn;return 1};function clearTimeout(){};function setInFlight(){};function renderFinalResult(){final++};function pollSpend(){};function refreshSessionList(){};
async function api(url){if(url.includes('/events?')){count++;return count===1?{events:[{seq:1}],last_seq:1,has_more:true}:{events:[{seq:2}],last_seq:2};}return {status:'done'};}
"""+actual+"""pollExecution('a',msg,1);setImmediate(async()=>{assert.equal(final,0);assert.equal(eventSeq,1);await next();assert.equal(final,1);assert.deepEqual(seen,[1,2]);assert.equal(eventSeq,2);});"""
        subprocess.run([shutil.which('node'),'-e',script],check=True,timeout=15,capture_output=True,text=True)

    @unittest.skipUnless(shutil.which('node'),'optional deps: node required')
    def test_actual_driver_poll_warns_and_does_not_mark_truncated_step(self):
        source=(ROOT/'harness/ui/app.js').read_text(encoding='utf-8')
        poll=source[source.index('  async function pollOnce()'):source.index('  function startPolling()',source.index('  async function pollOnce()'))]
        status=source[source.index('  const setStatus = (msg) => {\n    statusEl.textContent = msg + (liveEventLoss'):source.index('  function renderPlan(',source.index('  const setStatus = (msg) => {\n    statusEl.textContent = msg + (liveEventLoss'))]
        script='''const assert=require('node:assert/strict');let lastSeq=0,liveEventLoss=false,planId='plan';const statusEl={textContent:''};const steps=[];
function markStep(t,ok,r){steps.push(t)};
async function api(){return {last_seq:7,gap:{scope:'global'},events:[{task_id:'plan',type:'driver_step_complete',target:'bad',event_payload_truncated:true},{task_id:'plan',type:'driver_step_complete',target:'good',ok:true}]};}
'''+status+poll+'''pollOnce().then(()=>{assert.equal(lastSeq,7);assert.deepEqual(steps,['good']);assert.match(statusEl.textContent,/may be incomplete/);setStatus('Done.');assert.match(statusEl.textContent,/Done.*may be incomplete/);});'''
        subprocess.run([shutil.which('node'),'-e',script],check=True,timeout=15,capture_output=True,text=True)

if __name__=='__main__':unittest.main()
