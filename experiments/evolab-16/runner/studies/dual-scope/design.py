"""Freeze protocol, source contracts and allowed training views before paid execution."""
import sys,json,hashlib,collections
from pathlib import Path
from validate import ROOT,CODE,path,check
import trial,solver_adapter as sa,new_methods as nm
ARM=['base','trace-rel','trace-ctrl','ace-rel','ace-ctrl','rule']
PRESCRIBED=('Determine the target records and independent units for the current brief first. Check whether those units '
            'participated in development and whether the requested records were all delivered. Base eligibility only on '
            'evidence that constrains the current brief.')
CAP=450
def read(p):return json.loads(p.read_bytes())
def keep(path,content):
    if isinstance(content,str):content=content.encode('utf8')
    if path.exists():
        if path.read_bytes()!=content:raise ValueError('identity drift '+path.name)
    else:trial.write_atomic(path,content)
def state_id(arm,r):
    return None if arm=='base' else 'rule' if arm=='rule' else f'{arm}-r{r}'
def plan():
    train=[];learning=[];slots=[]
    for r in range(1,4):
        for group in ['05','07']:
            for role in 'AB':
                train.append(dict(id=f'{group}-{role}-r{r}',task=f'{group}-{role}',rep=r,prior=True))
    seq=[(1,'trace-rel'),(2,'ace-ctrl'),(3,'ace-rel'),(1,'trace-ctrl'),(2,'trace-rel'),(1,'ace-rel'),
         (2,'ace-rel'),(1,'ace-ctrl'),(3,'trace-ctrl'),(3,'trace-rel'),(2,'trace-ctrl'),(3,'ace-ctrl')]
    for r,arm in seq:
        n=state_id(arm,r)
        group='05' if arm.endswith('-rel') else '07'
        steps=['A-reflect','A-curate','B-reflect','B-curate'] if arm.startswith('ace') else ['summary']
        learning.append(dict(id=n,group=group,method=arm.split('-')[0],rep=r,view=f'{group}-r{r}',steps=steps))
    # 12 successive waves; each of the 6 arms occurs once per wave. Each arm sees each task once per rep.
    layouts=[['M-L','G-R','M-R','G-L'],['G-L','M-R','G-R','M-L'],['M-R','G-L','M-L','G-R']]
    for r,order in enumerate(layouts,1):
        for wave in range(4):
            for j in range(6):
                k=(j+2*wave+r-1)%6;arm=ARM[k]
                item=order[(wave+k)%4]
                proj,side=item.split('-')
                slots.append(dict(id=f'S{len(slots)+1:02d}-{proj}{side}-r{r}-{arm}',order=len(slots)+1,
                      wave=(r-1)*4+wave+1,project=proj,side=side,task=f'{item}-r{r}',rep=r,arm=arm,state=state_id(arm,r)))
    assert len(set(x['id'] for x in slots))==len(slots)==72
    assert len(set((x['task'],x['arm']) for x in slots))==72
    assert len(set(x['id'] for x in learning))==12
    return dict(version=ROOT.name,model='gpt-5.6-luna',effort='medium',cli='codex-cli 0.167.0',
       account='per-session CLI ChatGPT ownership check, no credential copying',workers=6,steps=6,seconds=900,learning_timeout=500,
       objective='Two independent data sources, shared training pair. Within-solver offline, frozen-update development validation. No general agent ranking.',
       conditions={'base':'public packet only','trace-rel':'neutral summary using group 05',
       'trace-ctrl':'same summary with group 07','ace-rel':'pinned ACE-inspired A then B offline replay, group 05',
       'ace-ctrl':'same ACE replay, group 07','rule':'preregistered organizer instruction, not expert validated'},
       rule=PRESCRIBED, note_policy=dict(words=CAP,selection='first output, strip and take first 450 whitespace-delimited words if longer; keep empty notes, no best-of selection. Same note per method/source/rep on all 4 tests. Log lengths and costs separately.',
       ace='Reflect on each record without ground truth, curate ADD-only, apply sequentially. No exposure of B solver to A state. On malformed completed step log method failure, retain prior valid entries/empty as frozen state. No repair model retries. No extra references.'),
       history='Reused original 05 and negative control 07 A/B, reps 1-3. Actual public actions, reports and binary outcome only. 07 labels all successes, label distribution unmatched.',
       test_order='Each wave has all six arms in planned submission order; runtime completion varies. New isolated ephemeral thread per slot, fixed read-only broker. No other tasks, prior answers or feedback; no C scoring before all 72 sealed.',
       primary='Per project and rep, fraction of A1 A2 B1 B2 with exact scoped evidence AND correct admission in both L and R. Equal project and rep weights. Raw per submission = 0..6 jointly correct reports. Report P/N preservation separately.',
       format='Exact unambiguous JSON, list of keyed rows, TSV/CSV/table via code/grade.py. Unit and unique target ID interchangeable if unambiguous. No guessed values, keyword credit or manual score edits. Unparseable or absent records zero. Invalid/empty results retained.',
       estimates=['trace-rel - base','ace-rel - base','trace-rel - trace-ctrl','ace-rel - ace-ctrl','ace-rel - trace-rel','(ace-rel - ace-ctrl) - (trace-rel - trace-ctrl)','rule - base'],
       diagnostics='A/B, fixed safeguards, paired evidence, paired decision, decision errors given correct evidence, raw formats. Three matched blocks are not independent projects. Report leave-one-block-out. No model selection on outcomes.',
       continuation='Consider expansion only if a method beats base and own control on both projects, method direction agrees across projects, guards do not deteriorate materially. Mark sign reversals after omitting a block as unstable.',
       faults='Sealed idempotency and single-writer lock. At most two transport attempts per id, one additional pre-session retry on verified double account/read RPC startup outage. Pause for service or account errors. No scientific answer retries. Resume against fixed hashes. Score only at complete coverage.',
       planned_new_solver=72,planned_new_learning_calls=30,prior_training_count=12,training=train,learning=learning,slots=slots)
def clip(raw):
    import re
    words=list(re.finditer(r'\S+',raw.strip()))
    return raw.strip()[:words[CAP-1].end()] if len(words)>CAP else raw.strip()

def check_session(a):
    m=read(a/'session.json')
    assert m['account_owner_matched'] and m['cli']=='codex-cli 0.167.0' and m['model']=='gpt-5.6-luna' and m['auth_type']=='chatgpt'
    assert m['effort']=='medium' and m['ephemeral'] and m['read_only'] and not any(m[x] for x in
     ('network_access','history_turns','dynamic_tools','mcp_servers','instruction_sources','provider_fallback_allowed','refresh_token_copied'))
    assert {'shell_tool','unified_exec','browser_use','multi_agent','memories'}.issubset(m['native_tools_disabled'])
    assert read(a.parent/'seal.json')['thread']==m['thread_id']
    return m
def views():
    d=ROOT/'train'
    for name,h in read(d/'source-index.json')['sha256'].items():assert trial.sha(ROOT/name)==h
    result={}
    for g in ('05','07'):
        for r in (1,2,3):
            b=f'{g}-r{r}'
            src=read(d/'source_views'/(b+'-E4.json'))
            transform={}
            for z in 'AB':
                k=g+'-'+z; ident=k+'-r'+str(r);row=src[z]
                a=trial.sealed(d/'runs'/ident)
                check_session(a)
                pub=d/'tasks'/k/'public'
                sa.replay_tools(pub,a)
                assert set(row)=={'public','own_submission','tools','status'}
                assert {k:trial.text_hash(v) for k,v in row['public'].items()}==trial.tree(pub)
                assert row['own_submission']==(a/'report.md').read_bytes().decode()
                fb=read(d/'feedback'/(ident+'.json'))
                actions=read(a/'actions.json')
                assert row['tools']==[dict(request=x['action'],result=x['response']) for x in actions if 'response' in x]
                assert row['status']==('success' if fb['raw']==fb['max'] else 'failure')
                transform[z]=dict(public=row['public'],own_submission=row['own_submission'],
                       observable_actions_and_returns=actions,status=row['status'])
            result[b]=transform
            trial.pin(ROOT/'views'/(b+'.json'),transform)
    return result
def prepare():
    nm.verified_sources()
    spec=plan()
    trial.pin(ROOT/'protocol.json',spec)
    if (ROOT/'lock.json').exists():check_locked()
    checks=check()
    trial.pin(ROOT/'preflight.json',checks)
    vv=views()
    keep(ROOT/'frozen/rule.md',PRESCRIBED)
    lock={'directories':{k:trial.tree(ROOT/k) for k in ('code','packs','train','views','sources')},
          'files':{k:trial.sha(ROOT/k) for k in ('protocol.json','preflight.json','frozen/rule.md')}}
    trial.pin(ROOT/'lock.json',lock)
    print('Frozen inputs and controls checked.',len(vv),'A/B views, 12 variants, 72 slots.',flush=True)
def check_locked():
    lock=read(ROOT/'lock.json')
    for k,s in lock['directories'].items():
        if trial.tree(ROOT/k)!=s:raise ValueError('locked directory changed '+k)
    for k,h in lock['files'].items():assert trial.sha(ROOT/k)==h
    assert plan()==read(ROOT/'protocol.json')
if __name__=='__main__':prepare()
