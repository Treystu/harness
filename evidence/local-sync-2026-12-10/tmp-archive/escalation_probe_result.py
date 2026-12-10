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
        m=payload.get('model'); p='\n'.join(str(x.get('content','')) for x in payload.get('messages',[])); self.calls.append((m,model_family(m),p[:80]))
        if 'DIFF_AUTH' in p or 'authorization' in p.lower(): c='{"decision":"allow"}'
        elif m in self.s.escalation_pool: c='value = 2\n'
        else: c='HARNESS_DEFER: {"reason":"deliberately vacuous","remaining_scope":"set value = 2"}'
        return 200, {'choices':[{'message':{'content':c},'finish_reason':'stop'}], 'usage':{'cost':0.000001}}

s=load_settings(); s.use_free=True; s.allow_escalation=True; s.max_cost=.05; s.task_max_cost=.05; s.escalation_pool=['paid/family-model']; s.escalation_model='paid/family-model'; s.hourglass_confirm=False; s.hourglass_require_attestation=False; s.default_require_consent=False
root=Path(tempfile.mkdtemp()); (root/'target.py').write_text('value = 1\n'); subprocess.run(['git','init','-q'],cwd=root,check=True); subprocess.run(['git','add','target.py'],cwd=root,check=True); subprocess.run(['git','-c','user.email=x@y','-c','user.name=x','commit','-qm','seed'],cwd=root,check=True)
t=T(s); r=AutonomousAgent(settings=s,root_dir=root,transport=t).run_prompt('edit target.py and change value from 1 to 2',auto_apply=True,session_id='probe')
print(json.dumps({'calls':t.calls,'result':r,'file':(root/'target.py').read_text()},indent=2,default=str))
