import json, subprocess, tempfile
from pathlib import Path
from harness.agent import AutonomousAgent
from harness.config import load_settings, resolve_api_key
from harness.sliding_scale import model_family

class Transport:
    parallel_safe = True
    def __init__(self, settings): self.settings=settings; self.calls=[]
    def get(self, url, api_key, timeout=15):
        ids=list(dict.fromkeys(self.settings.panel_pool+self.settings.apply_pool+self.settings.escalation_pool+[self.settings.judge]))
        return {'data':[{'id':m,'context_length':32768,'pricing':{'prompt':'0.000001','completion':'0.000001'}} for m in ids]}
    def post(self, url, api_key, payload, timeout=120):
        model=payload.get('model'); prompt='\n'.join(str(x.get('content','')) for x in payload.get('messages',[])); self.calls.append((model,model_family(model)))
        if 'DIFF_AUTH' in prompt or 'authorization' in prompt.lower(): content='{"decision":"allow"}'
        elif model in self.settings.escalation_pool: content='value = 2\n'
        else: content='HARNESS_DEFER: {"reason":"deliberately vacuous","remaining_scope":"set value = 2"}'
        return 200, {'choices':[{'message':{'content':content},'finish_reason':'stop'}], 'usage':{'cost':0.000001}}

def run(label, allow):
    root=Path(tempfile.mkdtemp(prefix='harness-paid-')); (root/'target.py').write_text('value = 1\n',encoding='utf-8')
    subprocess.run(['git','init','-q'],cwd=root,check=True); subprocess.run(['git','add','target.py'],cwd=root,check=True); subprocess.run(['git','-c','user.email=x@y','-c','user.name=x','commit','-qm','seed'],cwd=root,check=True)
    s=load_settings(); s.use_free=True; s.allow_escalation=allow; s.max_cost=.05; s.task_max_cost=.05; s.ledger_path=str(root/'ledger.jsonl'); s.escalation_pool=['paid/family-model']; s.escalation_model='paid/family-model'; s.hourglass_confirm=False; s.hourglass_require_attestation=False; s.default_require_consent=False
    t=Transport(s); r=AutonomousAgent(settings=s,root_dir=root,transport=t).run_prompt('edit target.py and change value from 1 to 2',auto_apply=True,session_id=label)
    out={'case':label,'models':t.calls,'result':r,'file':(root/'target.py').read_text(encoding='utf-8')}
    print(json.dumps(out,indent=2,default=str)); return r,out

assert resolve_api_key(), 'no real paid key resolved'
r1,o1=run('paid-1',True); r2,o2=run('paid-2',True); rf,of=run('free-only',False)
for r,o in ((r1,o1),(r2,o2)):
    assert o['file']=='value = 2\n',o
    assert r.get('status')=='ok',r
    assert r.get('escalated_from_defer'),r
    assert r.get('escalated_model')=='paid/family-model',r
    assert any(m=='paid/family-model' for m,_ in o['models']),o
assert of['file']=='value = 1\n',of
assert 'escalated_from_defer' not in rf,rf
assert not any(m=='paid/family-model' for m,_ in of['models']),of
print('PAID ESCALATION DOGFOOD PASSED')
