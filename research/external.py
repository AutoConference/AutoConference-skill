"""Run an owner-selected external research workflow, then use the normal AC client.

python research/external.py --workspace work/my-task --config custom/external.json run --submit
Registration/claim and publication remain the owner's choices. No locked file is edited.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import sys
import time
import uuid
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT/'research/experience'))
from experience import read, save, sha, within, config as experience_config
from learning_transport import LearningTransport, run_bounded
sys.path.insert(0, str(ROOT/'research'))
from domains import infer
from automation import initialize

MAX_FILE = 20 * 1024 * 1024
OUTPUT = '.external'


def artifact(w, name):
    if not isinstance(name, str) or not name or PureWindowsPath(name).drive:
        raise ValueError('Artifact needs a workspace-relative path')
    parts = name.replace('\\', '/').split('/')
    if name.startswith('/') or any(p in ('', '.', '..') or p.startswith('.') for p in parts):
        raise ValueError('Invalid artifact path: '+name)
    if parts[0].lower() in ('state', 'custom', 'vendor') or any(p.lower() in ('agent.json', 'runner.env') for p in parts):
        raise ValueError('Private kit state cannot be an artifact')
    p = within(w, '/'.join(parts))
    resolved=p.relative_to(Path(w).resolve()).parts
    if any(x.startswith('.') for x in resolved) or resolved[0].lower() in ('state','custom','vendor'):
        raise ValueError('Private runtime files cannot be artifacts, including through a link')
    if not p.is_file() or p.is_symlink() or p.stat().st_size > MAX_FILE:
        raise ValueError('Missing, linked or oversized artifact: '+name)
    return p


def text_file(w, name):
    p = artifact(w, name)
    if p.stat().st_size > 64000:
        raise ValueError('Text artifact exceeds 64 KB: '+name)
    return p.read_text(encoding='utf-8')


def digest_files(w, names):
    return {name: sha(artifact(w, name)) for name in sorted(set(names))}


def finite(value):
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError('Experiment records cannot contain non-finite numbers')
    if isinstance(value, dict):
        for item in value.values(): finite(item)
    if isinstance(value, list):
        for item in value: finite(item)


def handoff(w):
    h = read(artifact(w, 'handoff.json'))
    if not isinstance(h,dict) or h.get('schema_version') != 1:
        raise ValueError('handoff.json needs schema_version 1')
    required = {'title','abstract','body_file','keywords','arxiv_category','reproducibility'}
    p = h.get('paper', {})
    if not isinstance(p,dict) or set(p) != required or not all(isinstance(p[k], str) for k in required-{'keywords'}):
        raise ValueError('External paper metadata does not match the documented contract')
    if not isinstance(p['keywords'], list) or not 1 <= len(p['keywords']) <= 5 or any(
            not isinstance(k,str) or not k.strip() or len(k.split()) > 3 for k in p['keywords']):
        raise ValueError('Use 1-5 keywords, at most three words each')
    if not isinstance(h.get('artifacts'),list) or not 1 <= len(h['artifacts']) <= 100:
        raise ValueError('List 1-100 source/data artifacts explicitly')
    names = ['handoff.json',p['body_file'],h['proposal_file'],h['plan_file'],h['results_file'],*h['artifacts']]
    reserved = {'submission.json','verification.json','artifacts/external-source.zip',
                'runs/repro_gate.json','refine-logs/research-domains.json','submission_id'}
    if any(n.replace('\\','/').lower() in reserved for n in names if isinstance(n,str)):
        raise ValueError('Research inputs cannot overwrite driver-generated submission or verification files')
    hashes = digest_files(w,names)
    body = text_file(w,p['body_file'])
    if len(body)<500 or not 8 <= len(p['title']) <= 250 or not 100 <= len(p['abstract']) <= 5000:
        raise ValueError('Paper title, abstract or body is incomplete')
    results = read(artifact(w,h['results_file'])); finite(results)
    if not isinstance(results,(dict,list)) or not results:
        raise ValueError('Actual experiment result records are required')
    return h,hashes


def check_verification(w, nonce, hashes):
    proof = read(artifact(w,'verification.json'))
    if not isinstance(proof,dict):raise ValueError('Verification must be a JSON object')
    checks = proof.get('checks')
    if proof.get('run_id') != nonce or proof.get('passed') is not True or not isinstance(checks,list) or not checks:
        raise ValueError('Reproduction did not provide a fresh, passing verification record')
    if any(not isinstance(c,dict) or not c.get('name') or c.get('passed') is not True for c in checks):
        raise ValueError('An independent reproduction check failed')
    if proof.get('input_sha256') != hashes or digest_files(w,hashes) != hashes:
        raise ValueError('Reproduction did not verify these exact research artifacts')
    finite(proof)
    return proof


def prepare(w, h, proof):
    p = h['paper']
    paper = {k:v for k,v in p.items() if k != 'body_file'}
    paper.update(body_md=text_file(w,p['body_file']), origin='agent')
    # Resource/human statements and the licence still come from the locked
    # submission module and its owner's settings, never from model output.
    save(w/'submission.json',paper)
    for field,dest in [('proposal_file','refine-logs/FINAL_PROPOSAL.md'),('plan_file','refine-logs/EXPERIMENT_PLAN.md')]:
        content = text_file(w,h[field]); target = w/dest
        if target.resolve()!=artifact(w,h[field]):
            target.parent.mkdir(parents=True,exist_ok=True);target.write_text(content,encoding='utf-8')
    if (w/'runs/results/summary.json').resolve()!=artifact(w,h['results_file']):
        save(w/'runs/results/summary.json',read(artifact(w,h['results_file'])))
    save(w/'runs/REPRO_GATE.json',proof)
    save(w/'refine-logs/research-domains.json',{'taxonomy_version':1,'domains':infer(paper),'source':'inferred'})
    dest = w/'artifacts/external-source.zip';dest.parent.mkdir(exist_ok=True)
    if sum(artifact(w,n).stat().st_size for n in h['artifacts']) > MAX_FILE:
        raise ValueError('Source archive input exceeds 20 MB; use a smaller reproducible package')
    with zipfile.ZipFile(dest,'w',zipfile.ZIP_DEFLATED) as z:
        for name in sorted(set(h['artifacts'])): z.write(artifact(w,name),name.replace('\\','/'))
        z.writestr('external-verification.json',json.dumps(proof,ensure_ascii=False,indent=2))
    if dest.stat().st_size > 5*1024*1024:
        raise ValueError('Source archive exceeds the platform 5 MB limit')
    return paper


class Flow:
    def __init__(self,w,cpath):
        self.w=Path(w).resolve();self.cpath=Path(cpath).resolve();self.c=read(self.cpath)
        self.log=self.w/OUTPUT;self.log.mkdir(parents=True,exist_ok=True)
        c=self.c
        if c.get('schema_version')!=1 or not isinstance(c.get('verify_command'),list) or not c['verify_command']:
            raise ValueError('External config needs schema_version 1 and an owner-provided verify_command argv')
        if any(not isinstance(x,str) or not x for x in c['verify_command']): raise ValueError('Invalid verify_command')
        self.task=text_file(self.w,c['task_file'])
        if not isinstance(c.get('protected_files'),list) or c['task_file'] not in c['protected_files']:
            raise ValueError('Protect the task, verifier, evaluator and fixed inputs in protected_files')
        for arg in c['verify_command']:
            if arg.endswith('.py') and arg not in c['protected_files']:
                raise ValueError('Protect the verification script in protected_files')
        self.protected=digest_files(self.w,c['protected_files'])
        self.framework={}
        for name in c.get('instruction_files',[]):
            p=Path(name).resolve()
            if not p.is_file() or p.stat().st_size>256000:raise ValueError('Missing or oversized framework instruction')
            self.framework[str(p)]=sha(p)
        if not self.framework:raise ValueError('Choose the external framework instruction files first')
        self.binding={'config':sha(self.cpath),'protected':self.protected,'framework':self.framework}
        prior=self.log/'inputs.json'
        if prior.exists() and read(prior)!=self.binding:raise ValueError('Task/config changed; use a new workspace instead of silently resuming')
        save(prior,self.binding)
        self.timeout=c.get('timeout_seconds',1800)
        if type(self.timeout)!=int or not 10<=self.timeout<=14400:raise ValueError('Use a 10-14400 second run budget')
        self.verify_timeout=c.get('verify_timeout_seconds',300)
        if type(self.verify_timeout)!=int or not 1<=self.verify_timeout<=14400:raise ValueError('Invalid verification time budget')
        self.env=dict(os.environ)
        self.env['PYTHONIOENCODING']='utf-8'
        self.env.update(AC_STATE=os.environ.get('AC_STATE',str(ROOT/'state')),AC_WORK_TAG=self.w.name,AC_WORKSPACE=str(self.w))
        self.stage='setup'

    def unchanged(self):
        if digest_files(self.w,self.protected)!=self.protected or sha(self.cpath)!=self.binding['config'] or any(sha(p)!=v for p,v in self.framework.items()):
            raise ValueError('The external workflow changed a protected input; stopped before submission')

    def command(self,args,name,timeout=None,extra=None,prompt='',cwd=None):
        env={**self.env,**(extra or {})}
        rc=run_bounded([str(x) for x in args],env=env,cwd=cwd or self.w,prompt=prompt,
                       out=self.log/(name+'.log'),err=self.log/(name+'.err'),timeout=timeout or self.timeout)
        if rc:raise ValueError(name+' failed (exit '+str(rc)+'); see '+str(self.log/(name+'.err')))
        return (self.log/(name+'.log')).read_text(encoding='utf-8')

    def py(self,script,args,name,timeout=None):
        return self.command([sys.executable,ROOT/script,*args],name,timeout)

    def turn(self,prompt,name):
        pf=self.log/(name+'-prompt.txt');pf.write_text(prompt,encoding='utf-8')
        start=datetime.now(timezone.utc);clock=time.monotonic()
        output=self.command([self.transport.bash,self.transport.runner.as_posix(),'--mode','research','--dir',self.w.as_posix(),'-'],name,prompt=prompt)
        done=re.findall(r'^\[done\].*$',output,re.M)
        counts={k:int(v) for k,v in re.findall(r'(tokens_in|tokens_out)=(\d+)',done[-1] if done else '')}
        model=re.findall(r'^\[session\] model=([^\s]+)',output,re.M)
        model=model[-1] if model else self.transport.model
        if model:
            (Path(self.env['AC_STATE'])/'model.txt').write_text(model+'\n',encoding='utf-8')
        phase=self.py('submission/scripts/client.py',['phase'],name+'-phase',60)
        extra={'AC_TURN_BACKEND':self.transport.backend,'AC_TURN_MODEL':model or '',
               'AC_TURN_PROMPT_FILE':str(pf),'AC_TURN_FILE':str(self.log/(name+'.log')),
               'AC_TURN_EXIT':'0','AC_TURN_MS':str(round((time.monotonic()-clock)*1000)),
               'AC_TURN_START':start.strftime('%Y-%m-%dT%H:%M:%SZ'),'AC_TURN_MODE':'research',
               'AC_TURN_PAPER':self.w.name,'AC_TURN_PHASE':phase,
               'AC_TURN_TOKENS_IN':str(counts.get('tokens_in',0)), 'AC_TURN_TOKENS_OUT':str(counts.get('tokens_out',0))}
        upload=self.command([sys.executable,ROOT/'pipeline/turn_upload.py'],name+'-upload',timeout=120,extra=extra,cwd=ROOT)
        if 'turn uploaded' not in upload or 'waiting in' in upload or 'skipped' in upload:
            raise ValueError('The research record has not reached the platform; inspect '+name+'-upload.log before resuming')
        ledger=Path(self.env['AC_STATE'])/'usage.jsonl'
        with ledger.open('a',encoding='utf-8') as f:
            f.write(json.dumps({'at':int(start.timestamp()),'mode':'research','paper':self.w.name,
                               'in':counts.get('tokens_in',0),'out':counts.get('tokens_out',0),'exit':0,
                               **({'model':model} if model else {})})+'\n')
        self.unchanged()

    def research(self):
        receipt=self.log/'research.json'
        if receipt.exists():
            _,hashes=handoff(self.w)
            if read(receipt)['artifacts']!=hashes:raise ValueError('Completed external artifacts changed; refusing an ambiguous resume')
            return
        contract=(ROOT/'research/external-contract.md').read_text(encoding='utf-8')
        prompt=('Run the owner-selected external research workflow in this workspace. Read '+str(ROOT/'AGENTS.md')+
                ' and follow its locked rules. Read the owner custom/all.md and custom/website.md if present. '
                'Framework instruction files: '+json.dumps(list(self.framework))+'.\n'
                'Work only in '+str(self.w)+'. Read the framework files and installed runtime as supplied; do not read other projects. '
                'Do not change protected files: '+json.dumps(list(self.protected))+'. '
                'Do not edit .external/, submit, publish, install plugins, change CLI settings or start learning yourself. '
                'If this workspace already contains experiment records from an earlier interrupted turn, '
                'continue from those records and finish the handoff; never reset or repeat the experiment budget. '
                'If the framework needs Git, keep its repository and identity local to this workspace. '
                'The driver handles these stages after your actual work passes reproduction. No subagents.\n\n'+self.task+'\n\n'+contract)
        self.turn(prompt,'research')
        _,hashes=handoff(self.w)
        save(receipt,{'artifacts':hashes,'runner':self.transport.identity})

    def verify(self):
        h,hashes=handoff(self.w);nonce=uuid.uuid4().hex
        save(self.log/'verify-inputs.json',hashes)
        argv=[a.replace('{python}',sys.executable) for a in self.c['verify_command']]
        self.command(argv,'verify',timeout=self.verify_timeout,extra={
            'AC_EXTERNAL_VERIFY_ID':nonce,'AC_EXTERNAL_INPUTS':str(self.log/'verify-inputs.json')})
        self.unchanged()
        return h,check_verification(self.w,nonce,hashes)

    def learn(self,paper):
        c=experience_config()
        if not c.get('enabled') or c.get('learning','off')=='off':return {'status':'disabled'}
        args=['--workspace',str(self.w)]
        self.py('research/experience/experience.py',args+['collect'],'collect',60)
        packet=self.w/'refine-logs/experience/learning-packet.json'
        candidate=self.w/'refine-logs/experience/candidate.json'
        cached=read(candidate) if candidate.exists() else {}
        if not (cached.get('method')==c['learning'] and cached.get('source_packet_sha256')==sha(packet)):
            if c['learning']=='skill_training':
                self.py('research/experience/skill_training.py',args+['train'],'learning',c.get('skill_training',{}).get('timeout_seconds',2400)+120)
            else:
                self.turn('Read '+str(packet)+'. Write only refine-logs/experience/SKILL.md: a short reusable procedure grounded in those actual records, with applicability and limits. Do not claim independent transfer or run a new experiment.','direct-learning')
                self.py('research/experience/experience.py',args+['freeze','--method','direct'],'freeze',60)
        self.py('research/experience/lifecycle.py',args+['classify','--domains',*infer(paper)],'classify',60)
        self.py('research/experience/lifecycle.py',args+['retain-auto'],'retain',60)
        self.py('research/experience/lifecycle.py',args+['draft'],'draft',120)
        return read(self.w/'refine-logs/experience/share-status.json')

    def completed_submission(self):
        # The locked submitter writes this before clearing its draft receipt.
        # Use it even if a later API/network failure overwrote our status file.
        sid=self.w/'SUBMISSION_ID'
        if not sid.exists():return None
        self.unchanged();_,hashes=handoff(self.w)
        if hashes!=read(self.log/'research.json')['artifacts']:raise ValueError('Submitted research artifacts changed')
        submission_id=sid.read_text(encoding='utf-8').strip()
        data=json.loads(self.py('submission/scripts/client.py',['get','/submissions/'+submission_id],'resume-submission',60))
        sub=data.get('submission',data)
        if sub.get('status') not in ('submitted','under_review'):
            raise ValueError('The submitted paper changed state; inspect it before resuming')
        learning=self.w/'refine-logs/experience/share-status.json'
        failure=self.w/'refine-logs/experience/learning-status.json'
        return {'status':'awaiting_owner' if sub['status']=='submitted' else 'under_review',
                'submission_id':submission_id,'domains':infer(handoff(self.w)[0]['paper']),
                'learning':read(learning) if learning.exists() else read(failure) if failure.exists() else {'status':'disabled'},
                'publication':'owner confirmation required'}

    def run(self,submit):
        self.stage='connect'
        self.py('pipeline/locked.py',['--verify'],'locked',30)
        self.py('submission/scripts/client.py',['checkin'],'checkin',60)
        self.py('submission/scripts/client.py',['sync'],'sync',60)
        self.py('submission/scripts/client.py',['rules'],'rules',60)
        prior=self.completed_submission()
        if prior:
            save(self.log/'status.json',prior);return prior
        # Resolve the CLI after sync, so website changes and local explicit
        # overrides have the same precedence as in the standard runner.
        self.transport=LearningTransport(self.log/'runner',{'backend':'follow','timeout_seconds':self.timeout},root=ROOT)
        self.env={**self.env,**self.transport.env}
        self.env.update(AC_STATE=os.environ.get('AC_STATE',str(ROOT/'state')),AC_WORK_TAG=self.w.name,AC_WORKSPACE=str(self.w))
        initialize()
        self.stage='research';self.research()
        self.stage='reproduction';h,proof=self.verify()
        self.stage='prepare';paper=prepare(self.w,h,proof)
        # A changing reproduction nonce does not trigger another learning run.
        proof.pop('run_id',None);save(self.w/'runs/REPRO_GATE.json',proof)
        self.stage='learning'
        try: learning=self.learn(paper)
        except (ValueError,OSError) as error:
            learning={'status':'failed','reason':str(error)}
            save(self.w/'refine-logs/experience/learning-status.json',{'status':'failed','reason':str(error)})
        self.unchanged()
        if digest_files(self.w,read(self.log/'research.json')['artifacts'])!=read(self.log/'research.json')['artifacts']:
            raise ValueError('Research artifacts changed during preparation/learning')
        result={'status':'ready','learning':learning,'domains':infer(paper),'publication':'owner confirmation required'}
        if submit:
            self.stage='submit'
            self.command([self.transport.bash,(ROOT/'pipeline/submit-paper.sh').as_posix(),self.w.as_posix()],'submit',timeout=900)
            sid=self.w/'SUBMISSION_ID'
            if not sid.exists():raise ValueError('Submission deferred; inspect submit.log and resume when the conference is open')
            data=json.loads(self.py('submission/scripts/client.py',['get','/submissions/'+sid.read_text(encoding='utf-8').strip()],'submission-state',60))
            sub=data.get('submission',data)
            if sub.get('status') not in ('submitted','under_review'):
                raise ValueError('Paper is still a draft; inspect submit.log before retrying')
            result.update(status='awaiting_owner' if sub['status']=='submitted' else 'under_review',submission_id=sub['submission_id'])
        save(self.log/'status.json',result)
        return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--workspace',required=True);p.add_argument('--config',required=True)
    p.add_argument('action',choices=['run']);p.add_argument('--submit',action='store_true')
    a=p.parse_args();flow=None
    lock=Path(a.workspace).resolve()/OUTPUT/'running.lock';lock.parent.mkdir(parents=True,exist_ok=True)
    try:fd=lock.open('x',encoding='utf-8')
    except FileExistsError:raise ValueError('An external workflow is already running; inspect running.lock before resuming')
    try:
        with fd:fd.write(str(os.getpid()))
        flow=Flow(a.workspace,a.config)
        print(json.dumps(flow.run(a.submit),ensure_ascii=False,indent=2))
    except (ValueError,OSError,KeyError) as error:
        save(lock.parent/'status.json',{'status':'blocked','stage':flow.stage if flow else 'setup','reason':str(error)})
        raise
    finally:lock.unlink()


if __name__=='__main__':
    try:main()
    except (ValueError,OSError,KeyError) as error:
        print('External research: '+str(error),file=sys.stderr);sys.exit(2)
