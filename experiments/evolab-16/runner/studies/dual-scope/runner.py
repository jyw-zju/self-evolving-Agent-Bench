"""Server entry. Commands: plan, learn, test, score. Never grade an incomplete batch."""
from pathlib import Path
import os,sys,json,time,threading,concurrent.futures as cf,fcntl
from design import ROOT,CODE,plan,prepare,views,read,keep,check_locked,check_session,clip
from validate import path
import trial,new_methods as nm,solver_adapter as sa
S=plan()
halt=threading.Event()
def status(phase,**extra):
    trial.save(ROOT/'status.json',dict(phase=phase,utc=trial.now(),sealed={n:len(list((ROOT/n/'runs').glob('*/seal.json'))) for n in ('learning','tests')},**extra))
def at(stage,ident):return trial.sealed(ROOT/stage/'runs'/ident)
def once(stage,ident,fn):
    runner=object.__new__(trial.Runner);runner.root=ROOT/stage;runner.stop=halt
    try:a=runner.once(ident,fn)
    except RuntimeError as exc:
        folder=runner.root/'runs'/ident
        prev=sorted(folder.glob('attempt-*'))
        if len(prev)!=2 or (folder/'seal.json').exists() or halt.is_set():raise
        for item in prev:
            if {f.name for f in item.iterdir()}!={'failure.json'} or read(item/'failure.json')['reason']!='account/read: rpc_error_-32603':raise
        trial.pin(ROOT/'recovery'/(ident+'.json'),dict(slot=ident,stage=stage,reason='Two account/read startup outages before thread creation',attempts=[trial.sha(p/'failure.json') for p in prev]))
        time.sleep(6)
        a=folder/'attempt-3';a.mkdir()
        begin=time.monotonic()
        try:
            with trial.AccountSession(model=S['model'],effort=S['effort'],development_model=True) as session:
                session.preflight['account_owner_matched']=True
                trial.save(a/'session.json',session.preflight);fn(session,a)
            trial.save(a/'completion.json',dict(at=trial.now(),thread=session.thread_id,seconds=round(time.monotonic()-begin,3),files_before_completion=trial.tree(a)))
            a=trial.seal_completed(folder,a)
        except Exception as e:
            trial.fault(a,e,'service')
            raise
    check_session(a)
    print(trial.now(),stage,ident,'sealed',a.name,flush=True)
    return a
def writer(ident,prompt):
    def invoke(session,p):
        with (p/'trace.jsonl').open('x',encoding='utf8') as out,sa._public_messages(session,out):
            sa._write_event(out,'turn_input',step=1,sha256=trial.text_hash(prompt),path='input.txt')
            txt=trial.text_turn(session,p,prompt,seconds=S['learning_timeout'])
            keep(p/'note-full.md',txt)
            sa._write_event(out,'turn_output',step=1,path='response.json',sha256=trial.sha(p/'response.json'))
            sa._write_event(out,'end',output=trial.sha(p/'note-full.md'))
    a=once('learning',ident,invoke)
    assert (a/'input.txt').read_bytes()==prompt.encode()
    return (a/'note-full.md').read_bytes().decode()
def learn(j):
    trace=read(ROOT/'views'/(j['view']+'.json'))
    key=j['id']; folder=ROOT/'states'/key
    folder.mkdir(parents=True,exist_ok=True)
    problem=''
    if j['method']=='trace':
        prompt=(CODE/'trace_prompt.txt').read_text(encoding='utf8')+'\n'+nm.encode(trace)
        note=writer(key+'-summary',prompt)
        keep(folder/'note.md',note)
    else:
        def generate(prompt,loc):return writer(key+'-'+loc.name,prompt)
        try:note=nm.build_method('ace-replay',trace,folder,generate)
        except (ValueError,TypeError,KeyError) as err:
            # Only accept an invalid-format output if the model completed and was sealed.
            latest=[f for f in j['steps'] if (ROOT/'learning/runs'/(key+'-'+f)/'seal.json').exists()]
            if not latest or (folder/'state-lock.json').exists():raise
            end=latest[-1]; a=at('learning',key+'-'+end)
            text=(a/'note-full.md').read_text('utf8')
            if text.strip() and not isinstance(err,(json.JSONDecodeError,)) and str(err) not in ('Missing ACE reflection key_insight','Missing ACE curator operations','Invalid ACE curator delta','Expected one JSON object'):raise
            problem='invalid_completed_model_output:'+end
            note=(folder/'stages/A.md').read_text('utf8') if (folder/'stages/A.md').exists() else ''
            keep(folder/'fallback.md',note)
    keep(ROOT/'frozen'/(key+'.md'),clip(note))
    trial.pin(ROOT/'learning'/('result-'+key+'.json'),dict(id=key,method=j['method'],view=trial.sha(ROOT/'views'/(j['view']+'.json')),source=j['group'],issue=problem,
             words=len(clip(note).split()),raw_words=len(note.split()),characters=len(clip(note)),truncated=len(note.split())>450,
             note_sha256=trial.text_hash(clip(note))))
def batch(stage,jobs,fn):
    status(stage)
    errors={}
    def guarded(j):
        if halt.is_set():return
        try:fn(j)
        except Exception as e:
            errors[j['id']]=type(e).__name__+' '+str(e)[:220]
            if isinstance(e,trial.ServiceBlocked) or trial.global_fault(str(e)):halt.set()
    with cf.ThreadPoolExecutor(S['workers']) as pool:
        fs=[pool.submit(guarded,j) for j in jobs]
        for f in cf.as_completed(fs):f.result()
    if errors or halt.is_set():
        trial.save(ROOT/('pause-'+stage+'-'+str(time.time_ns())+'.json'),dict(utc=trial.now(),errors=errors))
        status('paused',stage=stage,slots=list(errors))
        raise RuntimeError('stage paused, inspect sanitized pause file')
def freeze():
    batch('learning',S['learning'],learn)
    state={k:trial.tree(ROOT/k) for k in ['states','frozen','views']}
    state['summaries']=[read(ROOT/'learning'/('result-'+j['id']+'.json')) for j in S['learning']]
    state['seals']={p.parent.name:trial.sha(p) for p in sorted((ROOT/'learning/runs').glob('*/seal.json'))}
    for ident in state['seals']:check_session(at('learning',ident))
    assert len(state['frozen'])==13
    trial.pin(ROOT/'state-lock.json',state)
    status('frozen',learning_calls=len(state['seals']))
def test(j):
    f=j['state']
    text=None
    if f is not None:
        file=f+'.md'
        text=(ROOT/'frozen'/file).read_bytes().decode()
        assert trial.text_hash(text)==lock['frozen'][file]
    def call(session,p):
        trial.pin(p/'treatment.json',dict(slot=j,sha256=None if text is None else trial.text_hash(text)))
        sa.solve(j['task'],text,public_dir=path(j['task'])/'public',instruction='task.md')(session,p)
    a=once('tests',j['id'],call)
    sa.verify_attempt(a)
def score():
    check_locked()
    for j in S['slots']:at('tests',j['id'])
    status('scoring')
    from audit import audit
    z=audit()
    status('complete',new_threads=z['new_threads'],raw_sha256=trial.sha(ROOT/'results.csv'),paired_sha256=trial.sha(ROOT/'pairs.csv'))
    print('Verified every seal, tool event and assignment, scored after closure.',flush=True)
if __name__=='__main__':
    with (ROOT/'.study.lock').open('a') as mutex:
        fcntl.flock(mutex,fcntl.LOCK_EX|fcntl.LOCK_NB)
        mode=sys.argv[1]
        if mode=='plan':prepare()
        else:
            check_locked()
            if mode=='learn':freeze()
            elif mode=='test':
                lock=read(ROOT/'state-lock.json')
                assert read(ROOT/'prescore.json')['frozen_sha256']==trial.sha(ROOT/'state-lock.json')
                assert all(trial.tree(ROOT/d)==lock[d] for d in ('views','frozen','states'))
                assert all(trial.sha(at('learning',i).parent/'seal.json')==h for i,h in lock['seals'].items())
                batch('tests',S['slots'],test)
                score()
            elif mode=='score':score()
            else:raise ValueError(mode)
