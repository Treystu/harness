import json, subprocess, tempfile
from pathlib import Path
from harness.agent import AutonomousAgent
from harness.config import load_settings, resolve_api_key
from harness.sliding_scale import model_family
class T:
    parallel_safe=True
    def __init__(self,s): self.s=s; self.calls=[]
    def get(self,url,key,timeout=15):
        ids=list(dict.fromkeys(self.s.panel_pool+self.s.apply_pool+self.s.escalation_pool+[self.s.judge])); return {'data':[{'id':m,'context_length':32768,'pricing':{'prompt':'0.000001','completion':'0.000001'}} for m in ids]}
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
    s=load_settings(); s.use_free=True; s.allow_escalation=allow; s.max_cost=.05; s.task_max_cost=.05; s.ledger_path=str(root/'ledger.jsonl'); paid=s.escalation_pool[0]; s.escalation_pool=[paid]; s.escalation_model=None; s.hourglass_confirm=False; s.hourglass_require_attestation=False
    t=T(s); r=AutonomousAgent(settings=s,root_dir=root,transport=t).run_prompt('edit target.py and change value from 1 to 2',auto_apply=True,session_id=label); f=(root/'target.py').read_text(); print(json.dumps({'case':label,'paid_model':paid,'models':t.calls,'status':r.get('status'),'envelope':{k:r.get(k) for k in ('escalated_from_defer','escalated_model','escalated_from_model','escalation_family','escalation_rungs','cost','status') if k in r},'results':r.get('results'),'file':f},indent=2,default=str)); return r,t.calls,f
assert resolve_api_key()
run('paid-1',True); run('paid-2',True); run('free-only',False)
