import json, subprocess, tempfile
from pathlib import Path
from harness.agent import AutonomousAgent
from harness.config import load_settings, resolve_api_key
from harness.sliding_scale import model_family
class T:
    parallel_safe=True
    def __init__(self,s): self.s=s; self.calls=[]
    def get(self,url,key,timeout=15):
        ids=list(dict.fromkeys(self.s.panel_pool+self.s.apply_pool+self.s.escalation_pool+[self.s.judge]))
        return {'data':[{'id':m,'context_length':32768,'pricing':{'prompt':'0.000001','completion':'0.000001'}} for m in ids]}
    def post(self,url,key,payload,timeout=120):
        m=payload.get('model'); p='\n'.join(str(x.get('content','')) for x in payload.get('messages',[])); low=p.lower(); self.calls.append((m,model_family(m)))
        if 'work market' in low or 'work item' in low: c='{"decision":"accept","reason":"accepted","redirect_model":null,"scope_suggestion":null}'
        elif 'completion judge' in low: c='{"complete":true,"remaining_scope":""}'
        elif 'diff_auth' in low or 'authorization' in low: c='{"decision":"allow"}'
        elif m in self.s.escalation_pool: c='value = 2\n'
        else: c='HARNESS_READY: defer {"reason":"deliberately vacuous","remaining_scope":"set value = 2"}'
        return 200, {'choices':[{'message':{'content':c},'finish_reason':'stop'}], 'usage':{'cost':0.000001}}
def run(label,allow):
    root=Path(tempfile.mkdtemp(prefix='harness-paid-')); (root/'target.py').write_text('value = 1\n'); subprocess.run(['git','init','-q'],cwd=root,check=True); subprocess.run(['git','add','target.py'],cwd=root,check=True); subprocess.run(['git','-c','user.email=x@y','-c','user.name=x','commit','-qm','seed'],cwd=root,check=True)
    s=load_settings(); s.use_free=True; s.allow_escalation=allow; s.max_cost=.05; s.task_max_cost=.05; s.ledger_path=str(root/'ledger.jsonl'); s.escalation_pool=['paid/family-model']; s.escalation_model='paid/family-model'; s.hourglass_confirm=False; s.hourglass_require_attestation=False
    t=T(s); r=AutonomousAgent(settings=s,root_dir=root,transport=t).run_prompt('edit target.py and change value from 1 to 2',auto_apply=True,session_id=label); f=(root/'target.py').read_text(); print(json.dumps({'case':label,'models':t.calls,'status':r.get('status'),'envelope':{k:r.get(k) for k in ('escalated_from_defer','escalated_model','escalated_from_model','escalation_family','escalation_rungs','cost','status') if k in r},'results':r.get('results'),'file':f},indent=2,default=str)); return r,t.calls,f
assert resolve_api_key(),'no real paid key resolved'
r1,c1,f1=run('paid-1',True); r2,c2,f2=run('paid-2',True); rf,cf,ff=run('free-only',False)
for r,c,f in ((r1,c1,f1),(r2,c2,f2)):
    assert f=='value = 2\n',f; assert r.get('status')=='ok',r; assert r.get('escalated_from_defer'),r; assert r.get('escalated_model')=='paid/family-model',r; assert any(m=='paid/family-model' for m,_ in c),c
assert ff=='value = 1\n',ff; assert 'escalated_from_defer' not in rf,rf; assert not any(m=='paid/family-model' for m,_ in cf),cf
print('PAID ESCALATION DOGFOOD PASSED')
