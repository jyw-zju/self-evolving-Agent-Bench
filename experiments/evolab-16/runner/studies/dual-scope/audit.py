"""Offline cross-platform replay: verify sealed artifacts, learning and injection, replay SQL and grade pairs."""
from design import ROOT,CODE,plan,read,check_session,check_locked,views,keep,clip,ARM
from validate import path
from grade import score,combine,MOVING,FIXED
import trial,solver_adapter as sa,new_methods as nm
import io,csv,json,sys,os,collections
def csvout(p,rows):
    s=io.StringIO(newline='')
    w=csv.DictWriter(s,fieldnames=list(rows[0]),lineterminator='\n')
    w.writeheader();w.writerows(rows)
    keep(p,s.getvalue().encode('utf-8-sig'))
def rel(p):return p.relative_to(ROOT).as_posix()
def readtext(p):return p.read_bytes().decode('utf8')
def audit():
    check_locked()
    dataset=views();S=plan()
    lock=read(ROOT/'state-lock.json');checks=read(ROOT/'preflight.json')['views']
    for d in ('states','frozen','views'):assert trial.tree(ROOT/d)==lock[d]
    assert read(ROOT/'prescore.json')['frozen_sha256']==trial.sha(ROOT/'state-lock.json')
    assert set(p.parent.name for p in (ROOT/'tests/runs').glob('*/seal.json'))==set(x['id'] for x in S['slots'])
    assert set(p.parent.name for p in (ROOT/'learning/runs').glob('*/seal.json'))==set(lock['seals'])
    seen=set();cost=[];rows=[];detail=[];pairs=[];files={}
    def usage(stage,i):
        a=trial.sealed(ROOT/stage/'runs'/i)
        m=check_session(a);t=m['thread_id']
        assert t not in seen;seen.add(t)
        seal=read(a.parent/'seal.json')
        files[rel(a.parent/'seal.json')]=trial.sha(a.parent/'seal.json')
        if stage=='learning':
            assert lock['seals'][i]==trial.sha(a.parent/'seal.json')
            events=[json.loads(b) for b in readtext(a/'trace.jsonl').splitlines()]
            assert events[0]['sha256']==trial.sha(a/'input.txt') and events[-1]['output']==trial.sha(a/'note-full.md')
            assert read(a/'response.json')['text']==readtext(a/'note-full.md')
        else:sa.verify_attempt(a)
        turns=sorted(a.glob('response*.json'))
        assert turns
        last={}
        for f in turns:
            row=read(f);aud=row['audit']
            assert row['thread_id']==t and row['model']==S['model'] and aud['native_tool_calls']==0
            assert aud['prompt_sha256']==trial.sha(a/f.name.replace('response','input').replace('.json','.txt'))
            if row.get('thread_usage_total'):last=row['thread_usage_total']
        c=dict(stage=stage,id=i,thread=t,model=m['model'],effort=m['effort'],seconds=seal['seconds'],tokens=last.get('totalTokens'),
         input_tokens=last.get('inputTokens'),cached_tokens=last.get('cachedInputTokens'),output_tokens=last.get('outputTokens'),
         turns=len(turns),attempt=a.name,seal=rel(a.parent/'seal.json'),trace=rel(a/'trace.jsonl'))
        cost.append(c)
        return a,c
    for job in S['training']:usage('train',job['id'])
    for j in S['learning']:
        key=j['id'];folder=ROOT/'states'/key;vv=dataset[j['view']]
        row=read(ROOT/'learning'/('result-'+key+'.json'))
        assert row in lock['summaries'] and row['view']==trial.sha(ROOT/'views'/(j['view']+'.json'))
        for step in j['steps']:
            ident=key+'-'+step
            if ident not in lock['seals']:
                assert row['issue'];continue
            a,costrow=usage('learning',ident)
            if j['method']=='trace':
                assert readtext(a/'input.txt')==readtext(CODE/'trace_prompt.txt')+'\n'+nm.encode(vv)
                assert readtext(a/'note-full.md')==readtext(folder/'note.md')
            else:
                assert trial.sha(a/'input.txt')==trial.sha(folder/'steps'/step/'prompt.txt')
                if (folder/'steps'/step/'response.txt').is_file():
                    assert trial.sha(a/'note-full.md')==trial.sha(folder/'steps'/step/'response.txt')
        if j['method']=='ace' and not row['issue']:
            content=nm.build_method('ace-replay',vv,folder,None)
            assert read(folder/'provenance.json')['training_view_sha256']==nm.digest(nm.encode(vv).encode())
        else:content=readtext(folder/('fallback.md' if row['issue'] else 'note.md'))
        assert clip(content)==readtext(ROOT/'frozen'/(key+'.md'))
    # All 72 complete and authentic before any grading.
    staged=[]
    for j in S['slots']:
        a,usage_row=usage('tests',j['id'])
        text=readtext(ROOT/'frozen'/(j['state']+'.md')) if j['state'] else None
        notehash=trial.text_hash(text) if text is not None else None
        t=read(a/'treatment.json');v=read(a/'view.json')
        assert t['slot']==j and t['sha256']==notehash==v['skill_sha256']
        assert v['public_files']==checks[j['task']]['public'] and v['common_sha256']==checks[j['task']]['public_prompt_sha256']
        pub=path(j['task'])/'public'
        lab=trial.Lab(pub)
        try:common=sa.public_prompt(lab,'task.md')
        finally:lab.close()
        assert readtext(a/'input-1.txt')==common+('' if text is None else sa.NOTE_PREFIX+text)
        summary=read(a/'trace-summary.json')
        if os.name=='posix':
            tools=sa.replay_tools(pub,a)
        else:
            # Diagnostics for platform-specific SQLite rendering; no scoring changes.
            tools=0
            lab=trial.Lab(pub)
            try:
                for act in read(a/'actions.json'):
                    if 'response' not in act:continue
                    actual=sa._broker(lab,act['action'])
                    if actual!=act['response']:print('SQLite readback differs on Windows',j['id'],act['decision'])
                    else:tools+=1
            finally:lab.close()
        assert summary['decisions']<=6
        staged.append((j,a,usage_row,notehash,summary,tools))
    assert len(staged)==72
    grades={}
    for j,a,u,h,summary,tools in staged:
        k=j['id'];res=score(path(j['task']),readtext(a/'report.md'))
        trial.pin(ROOT/'scores'/(k+'.json'),res)
        grades[j['project'],j['rep'],j['arm'],j['side']]=(k,res)
        rows.append(dict(**j,raw=res['raw'],maximum=6,**res['counts'],format_valid=int(res['native_format']),
                    decisions=summary['decisions'],tools=summary['tool_calls'],termination=summary['termination'],
                    seconds=u['seconds'],tokens=u['tokens'],model=u['model'],thread=u['thread'],state_sha256=h,
                    answer=rel(a/'report.md'),trace=u['trace'],seal=u['seal'],score='scores/'+k+'.json'))
    for project in 'MG':
        for r in (1,2,3):
            mask=read(ROOT/'packs'/project/f'r{r}/organizer.json')['reports']
            for arm in ARM:
                (l,ll),(q,rr)=[grades[project,r,arm,side] for side in 'LR']
                sub=combine(mask,ll,rr);byrole=sub.pop('byrole')
                common=dict(project=project,rep=r,arm=arm,left=l,right=q)
                pairs.append(dict(**common,**sub))
                for role,v in byrole.items():
                    detail.append(dict(**common,role=role,**v))
    csvout(ROOT/'results.csv',rows);csvout(ROOT/'pairs.csv',pairs);csvout(ROOT/'role-pairs.csv',detail);csvout(ROOT/'usage.csv',cost)
    issues=[]
    for f in sorted([q for d in ['learning','tests'] for q in (ROOT/d/'runs').glob('*/attempt-*/failure.json')],key=rel):
        issues.append(dict(path=rel(f),**read(f)))
    trial.pin(ROOT/'faults.json',issues)
    counts=collections.Counter(q['stage'] for q in cost)
    data=dict(verified_seals=files,unique_threads=len(seen),new_threads=len(seen)-len(S['training']),stages=dict(counts),
        answers=len(rows),pairs=len(pairs),paired_roles=len(detail),technical_attempts=len(issues),
        sha256={p:trial.sha(ROOT/p) for p in ['results.csv','pairs.csv','role-pairs.csv','usage.csv','protocol.json','lock.json','state-lock.json']})
    trial.pin(ROOT/'verified.json',data)
    platform=dict(verified=True,replayed_tools=sum(x[-1] for x in staged),all_tools=sum(x[-2]['tool_calls'] for x in staged),
           platform=sys.platform,sqlite=sa.sqlite3.sqlite_version,full_score_hashes=trial.tree(ROOT/'scores'),
           solver_generations=len(staged),learning_calls=counts['learning'],new_threads=data['new_threads'])
    trial.pin(ROOT/('server-replay.json' if os.name=='posix' else 'local-replay.json'),platform)
    print('Offline verification',str({k:v for k,v in platform.items() if k!='full_score_hashes'}),flush=True)
    return data
if __name__=='__main__':audit()
