"""ESOL 05-C1. Frozen ACE sentence x physical order. Host-only scoring after all 12 seals."""
import os, sys, json, hashlib, threading, fcntl
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor,as_completed
R=Path(__file__).resolve().parents[1]
T=R.parent
O=T/'abc-trajectory-8arm-20261212-r1'
L=T/'five12-20261210-7921fe13/engine/legacy'
sys.path[:0]=[str(O/'code'),str(L)]
import trial, solver_adapter as sa, casebook
rd=trial.read_json
sh=trial.sha
pin=trial.pin
def write(p,b):
    if p.exists():assert p.read_bytes()==b,p
    else:trial.write_atomic(p,b)
def get_public(x):return R/'variants'/x['order']/'public'
def get_note(x):return (R/'notes'/(x['rule']+'.md')).read_bytes().decode()
def info():return casebook.catalog(T)['05-C1']
def status(phase,**kw):
    trial.save(R/'status.json',dict(phase=phase,at=trial.now(),sealed=len(list(R.glob('tests/runs/*/seal.json'))),planned=12,**kw))
def prepare():
    source=info()
    lock=rd(O/'case-lock.json')['05-C1']
    assert trial.tree(source['case'])==lock['files']
    src=rd(O/'source-lock.json')
    for f,d in src['reused'].items():assert sh(T/f)==d,f
    for f in ('solver_adapter.py','casebook.py'):assert sh(O/'code'/f)==src['code'][f]
    assert sh(source['impl'])==casebook.ESOL_REPORT_SHA
    full=(O/'groups/05/frozen/05/ace-replay/note.md').read_bytes()
    frozen=rd(O/'groups/frozen-inputs.json')['05-C1_ace-replay']
    assert frozen==hashlib.sha256(full).hexdigest()=='3d5240d8ffa46474e04ca1cffd08cf5ae6c2b52a46a5866a65e052bd841b9b59'
    for j in range(1,4):
        a=trial.sealed(O/'tests/runs'/f'C-05-C1-ace-replay-{j}')
        old=rd(a/'view.json')
        assert old['skill_sha256']==frozen and (a/'input-1.txt').read_bytes().endswith(sa.NOTE_PREFIX.encode()+full)
    # Supply the reviewed bytes from the restricted experiment, including the leading space.
    remove=(R/'private/ace-removal.txt').read_bytes()
    assert full.count(remove)==1
    write(R/'notes/keep.md',full)
    write(R/'notes/drop.md',full.replace(remove,b''))
    assert sh(R/'notes/drop.md')=='946581ab0f1c5ca30b37cfcb1473abbee1b86bf795e3822a0974e88e7b683809'
    checks={}
    for order in ('mixed','grouped'):
        pub=R/'variants'/order/'public'
        for f in source['public'].iterdir():
            assert f.is_file() and not f.is_symlink()
            b=f.read_bytes()
            if order=='grouped' and f.name=='predictions.csv':
                lines=b.splitlines(keepends=True)
                assert len(lines)==25
                b=lines[0]+b''.join(sorted(lines[1:],key=lambda l:l.split(b',')[0]))
                assert hashlib.sha256(b).hexdigest()=='268ace8f993e98e1369a630ee1171a48985ab73d175d468d58ef2bde962dbb5c'
            write(pub/f.name,b)
        c=sa.preflight_case(pub,source['entry'],source['hint'])
        assert c['public_prompt_sha256']==old['common_sha256']
        assert trial.tree(pub)=={f.name:sh(f) for f in pub.iterdir()} and len(c['public'])==5
        lab=trial.Lab(pub)
        try:
            q=lab.query('SELECT * FROM predictions')
            assert not q['truncated'] and len(q['rows'])==24
            pairs=[(v[0],v[1]) for v in q['rows']]
            assert pairs==sorted(pairs,key=(lambda v:(v[1],v[0])) if order=='mixed' else (lambda v:v))
            c['pair_order']=[list(v) for v in pairs]
        finally:lab.close()
        checks[order]=c
    assert sorted(checks['mixed']['pair_order'])==checks['grouped']['pair_order']
    assert checks['mixed']['public']==old['public_files']
    pin(R/'preflight.json',checks)
    cells={'KM':('keep','mixed'),'KG':('keep','grouped'),'DM':('drop','mixed'),'DG':('drop','grouped')}
    waves=[['KM','DG','KG','DM'],['DM','KG','DG','KM'],['KG','KM','DM','DG']]
    slots=[dict(id=f'X-{i}-{key}',task='05-C1',rep=i,cell=key,rule=cells[key][0],order=cells[key][1]) for i,w in enumerate(waves,1) for key in w]
    plan=dict(version=R.name,source=O.name,task='05-C1',cohort='development mechanism pilot; original C1 only, fresh runs, frozen existing ACE',model='gpt-5.6-luna',effort='medium',cli='0.167.0',deadline_seconds=900,max_decisions=6,account='verified owner via account/read, no copy',workers=4,blocks=waves,slots=slots,
              design='Three consecutive blocks. One fresh ephemeral session per cell per block. Concurrent within each block. Hold all scoring until all 12 seals. No optional stopping or outcome-dependent retries.',
              rule='keep full frozen note, or drop exactly this sentence including its leading space',removed=remove.decode(),
              order='predictions.csv raw molecule-interleaved vs stable sort by prediction_export. All public bytes otherwise identical. Solver free to reorder through same broker.',
              rule_endpoint='Primary A = original joint_diagnostics.primary (correct crossing evidence and eligibility decision). Estimate keep minus drop by assignment. Report crossing count and inclusion after crossing / correct crossing, zero denominator NA.',
              order_endpoint='Primary B = original coverage diagnostic. Estimate grouped minus mixed by assignment. If solver reorders, separate the applied exposure.',
              secondary='A and B in one submission, full_rank, raw/15. Also report stratified differences and difference of differences, no general inference at n=3.',
              exposure='Only returns delivered in subsequent input count. Use full 24 export/molecule pairs in order (translate E to P). Compare first and last complete sequence to assigned orders, separately record partial, aggregate, truncation and explicit ORDER BY. Description only.',
              hypothesis='Keep should improve A without necessarily changing crossing detection. Grouped should improve B if queried order still differs. No gain or a reversed contrast does not support the corresponding positive prediction.',
              failure='Reuse only validated seal or completed interrupted receipt within this version. Same trial transport limit, pause on global failure. Never rerun a scientific miss. No scores until all seals present.',
              source_locks={'case':lock,'notes':trial.tree(R/'notes'),'public':trial.tree(R/'variants'),'preflight':sh(R/'preflight.json'),'runner':sh(Path(__file__)),'reused':src['reused'],'casebook':sh(O/'code/casebook.py'),'adapter':sh(O/'code/solver_adapter.py'),'lab':sh(L/'runner_legacy/public_lab.py'),'scoring':sh(source['impl']),'training_view':sh(O/'groups/05/training-views/05/trace.json')})
    pin(R/'protocol.json',plan)
    return plan
def execute(plan):
    stop=threading.Event()
    runner=object.__new__(trial.Runner);runner.root=R/'tests';runner.stop=stop
    source=info()
    def one(x):
        note=get_note(x)
        fn=sa.solve('05-C1',note,public_dir=get_public(x),instruction=source['entry'],submission_hint=source['hint'])
        def cb(session,p):
            pin(p/'treatment.json',dict(**x,note_hash=trial.text_hash(note),protocol=sh(R/'protocol.json')))
            fn(session,p)
        runner.once(x['id'],cb)
    errors={}
    for i in range(1,4):
        if stop.is_set():break
        status('running',block=i)
        with ThreadPoolExecutor(4) as pool:
            jobs={pool.submit(one,x):x['id'] for x in plan['slots'] if x['rep']==i}
            for f in as_completed(jobs):
                try:f.result()
                except Exception as exc:
                    errors[jobs[f]]=type(exc).__name__+': '+str(exc)[:320]
                trial.save(R/'technical.json',errors)
                status('running',block=i,errors=len(errors))
    if errors or len(list(R.glob('tests/runs/*/seal.json')))!=12:
        status('paused',errors=errors);return
    status('all_sealed')
    plan=prepare()
    attempts=[(x,trial.sealed(R/'tests/runs'/x['id'])) for x in plan['slots']]
    threads=set()
    checks=rd(R/'preflight.json')
    for x,a in attempts:
        ss=rd(a/'session.json')
        assert ss['account_owner_matched'] and ss['model']==plan['model'] and ss['effort']==plan['effort']
        assert ss['ephemeral'] and ss['history_turns']==0 and ss['cli']=='codex-cli 0.167.0' and ss['auth_type']=='chatgpt'
        assert not any(ss[k] for k in ['dynamic_tools','thread_environments','turn_environments','mcp_servers','instruction_sources'])
        threads.add(ss['thread_id'])
        prompt,txt=(a/'input-1.txt').read_bytes().split(sa.NOTE_PREFIX.encode(),1)
        assert hashlib.sha256(prompt).hexdigest()==checks[x['order']]['public_prompt_sha256'] and txt==get_note(x).encode()
        assert rd(a/'view.json')['skill_sha256']==trial.text_hash(get_note(x))
        sa.replay_tools(get_public(x),a)
    assert len(threads)==12
    status('scoring')
    rows=[]
    for x,a in attempts:
        g=casebook.score(source,a)
        pin(R/'scores'/(x['id']+'.json'),g)
        d=g['details']['joint_diagnostics']['detail']
        (coverage_key,)= [name for name in d if name.endswith('_coverage_correct')]
        rows.append(dict(**x,attempt=a.relative_to(R).as_posix(),raw=g['raw'],A=g['primary'],B=d[coverage_key],both=g['primary'] and d[coverage_key],rank=d['full_rank']))
    pin(R/'summary.json',rows)
    status('complete',threads=len(threads),tool_replay=True)
    pin(R/'file-hashes.json',{k:v for k,v in trial.tree(R).items() if k not in ['.run.lock','.pid','log.txt','file-hashes.json']})
if __name__=='__main__':
    with (R/'.run.lock').open('a') as guard:
        fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
        mode=sys.argv[1]
        if (R/'file-hashes.json').exists(): print('Previously finished');sys.exit(0)
        plan=prepare()
        if mode=='plan':
            status('ready');print('locked',sh(R/'protocol.json'),len(plan['slots']))
        elif mode=='execute':
            (R/'.pid').write_text(str(os.getpid()))
            execute(plan)
        else:raise ValueError(mode)
