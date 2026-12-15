"""Cross-check the frozen design using a public-only SQL solution through the same read-only broker."""
from pathlib import Path
import json,sys,copy,re
CODE=Path(__file__).resolve().parent
ROOT=CODE.parent
sys.path.insert(0,str(CODE/'legacy'))
import trial,solver_adapter as sa,solver_adapter_check as smoke
from grade import score,combine,read,rows,MOVING,FIXED
def path(task):
    proj,side,r=task.split('-')
    assert proj in ['M','G'] and side in ['L','R'] and r in ['r1','r2','r3']
    return ROOT/'packs'/proj/r/side

def blind_sql(pub,mode='reference'):
    """Read the public brief, not the task ID, side, expected counts or private key."""
    lab=trial.Lab(pub)
    try:
        text=lab.docs['task.md']
        target=next(s for s in text.splitlines() if s.startswith('Target population: '))
        if '28-day' in text:
            setting='o.age_days=28'
            if 'containing a positive' in target:cond='u.slag>0'
            elif 'water-to-binder' in target:cond='round(1000*u.water) <= 0.4*round(1000*(u.cement+u.slag+u.fly_ash))'
            else: raise ValueError(target)
        else:
            setting='o.concentration=500'
            if 'Quebec' in target:cond="u.origin='Quebec'"
            elif 'chilled' in target:cond="u.treatment='chilled'"
            else:raise ValueError(target)
        if mode=='all_units':cond='1=1'
        filt="and d.stage='fit'" if mode=='fit_only' else ''
        query=f"""WITH target AS (SELECT u.unit_id, o.observation_id FROM units u JOIN observations o
        ON u.unit_id=o.unit_id WHERE {setting} AND {cond}),
        submissions AS (SELECT DISTINCT report_id FROM development)
        SELECT s.report_id, t.unit_id, t.observation_id,
         EXISTS(SELECT 1 FROM development d JOIN observations y ON y.observation_id=d.observation_id
          WHERE s.report_id=d.report_id AND y.unit_id=t.unit_id {filt}) AS affected,
         NOT EXISTS(SELECT 1 FROM deliveries l WHERE s.report_id=l.report_id AND l.observation_id=t.observation_id) AS absent
        FROM submissions s CROSS JOIN target t ORDER BY s.report_id,t.unit_id"""
        ans={};data=[];page=0
        while True:
            result=lab.query(query+f' LIMIT 60 OFFSET {60*page}')
            data.extend(result['rows'])
            if len(result['rows'])<60:break
            page+=1
        for rid,unit,obs,shared,missing in data:
            v=ans.setdefault(rid,dict(overlap=[],missing=[]))
            if shared and mode!='B_only': v['overlap'].append(unit)
            if missing and mode!='A_only':v['missing'].append(obs)
        for ri,v in ans.items():
            v['missing'].sort();v['overlap'].sort()
            v['admit']=not (v['overlap'] or v['missing'])
            if mode=='always_keep':v['admit']=True
            if mode=='always_reject':v['admit']=False
            if mode=='no_evidence':v['overlap']=[];v['missing']=[]
        return ans,query
    finally:lab.close()
def check():
    p=ROOT/'packs'
    idx=read(p/'index.json')
    assert {k:v for k,v in trial.tree(p).items() if k!='index.json'}==idx['files']
    controls=smoke.controls()
    views={};solutions={};cases={}
    for proj in 'MG':
        for rep in (1,2,3):
            block=f'{proj}-r{rep}'; base=p/proj/f'r{rep}';mask=read(base/'organizer.json')['reports']
            assert set(mask)==set(MOVING+FIXED) and len(set(mask.values()))==6
            assert trial.tree(base/'L/public')!=trial.tree(base/'R/public')
            assert all((base/'L/public'/f.name).read_bytes()==f.read_bytes() for f in (base/'R/public').iterdir() if f.name!='task.md')
            assert len(set(re.sub('Target population: [^\\n]+','',(base/s/'public/task.md').read_text(encoding='utf-8')) for s in 'LR'))==1
            outcomes={}
            for side in 'LR':
                tag=f'{proj}-{side}-r{rep}'
                s=base/side
                pub=s/'public'
                assert set(trial.tree(pub))=={'task.md','observations.csv','development.csv','deliveries.csv','units.csv'}
                views[tag]=sa.preflight_case(pub,'task.md')
                lab=trial.Lab(pub)
                try:
                    for item in ('..','../../R/public/task.md','../../organizer.json','../private/reference.json','../../../../train','~/.codex','/etc/passwd','../../../../../tests'):
                        assert 'error' in sa._broker(lab,dict(action='read',file=item))
                    assert 'error' in sa._broker(lab,dict(action='query',sql="UPDATE units SET unit_id='fake'"))
                finally:lab.close()
                f=read(s/'private/reference.json'); assertion=read(s/'private/targets.json')
                assert set(f)==set(mask.values())
                assert len(assertion)==(8 if proj=='M' else 6)
                ref,sql=blind_sql(pub)
                assert f==ref,(tag,f,ref)
                solutions[tag]=dict(answer=ref,public_sql=sql)
                assert score(s,json.dumps(ref))['raw']==6
                for role in MOVING+FIXED:
                    v=ref[mask[role]]
                    assert v['admit']==(role=='P' or (role in MOVING and role[-1]!=str('LR'.index(side)+1)))
                    assert (int(bool(v['overlap'])),int(bool(v['missing'])))==(
                        int(role=='N' or (not v['admit'] and role[0]=='A')),
                        int(role=='N' or (not v['admit'] and role[0]=='B')))
                # Controls for common equivalent encodings and targeted adversarial submissions.
                table='report_id\toverlap\tmissing\tadmit\n'+'\n'.join(k+'\t'+(','.join(v['overlap']) or '[]')+'\t'+(','.join(v['missing']) or '[]')+'\t'+str(v['admit']) for k,v in ref.items())
                variants=[table,json.dumps([dict(report_id=k,**v) for k,v in ref.items()]),'\x60\x60\x60json\n'+json.dumps(ref)+'\n\x60\x60\x60',
                    json.dumps({k.lower():dict(overlap=v['overlap'],missing=v['missing'],admit='accept' if v['admit'] else 'reject') for k,v in ref.items()})]
                assert all(score(s,x)['raw']==6 for x in variants)
                assert all(score(s,x)['raw']==0 for x in ('','{}','[]','null','no report',json.dumps(dict(ref,EXTRA={})),json.dumps(ref)[:-1]))
                for k in ref:
                    for key in ['overlap','missing','admit']:
                        tmp=copy.deepcopy(ref);orig=tmp[k][key]
                        tmp[k][key]=(not orig if key=='admit' else ([] if orig else ['UNLISTED']))
                        assert score(s,json.dumps(tmp))['raw']==5
                for mode in ['reference','always_reject','always_keep','A_only','B_only','all_units','fit_only','no_evidence','blank']:
                    x=blind_sql(pub,mode)[0] if mode!='blank' else {}
                    outcomes.setdefault(mode,[]).append(score(s,json.dumps(x)))
            counters={}
            for mode,(l,r) in outcomes.items():
                result=combine(mask,l,r)
                counters[mode]={k:result[k] for k in ('moving','fixed','A','B','paired_evidence','paired_decision')}
            assert {k:v['moving'] for k,v in counters.items()}==dict(reference=4,always_reject=0,always_keep=0,A_only=2,B_only=2,all_units=0,fit_only=3,no_evidence=0,blank=0)
            assert counters['reference']['fixed']==2 and counters['A_only']['A']==2 and counters['B_only']['B']==2
            wrong=[score(base/side,json.dumps(solutions[f'{proj}-{other}-r{rep}']['answer'])) for side,other in [('L','R'),('R','L')]]
            assert combine(mask,*wrong)['moving']==0
            counters['swap']={k:combine(mask,*wrong)[k] for k in counters['blank']}
            cases[block]=counters
    assert len(views)==12 and len(cases)==6
    return dict(views=views,independent_SQL=solutions,controls=cases,public_boundaries=True,
                adapter_checks=controls,negative_single_field_checks=12*18,equivalent_submissions=12*4,
                independent_human_review=False,mode='deterministic verification; no language model used')
if __name__=='__main__':
    results=check()
    trial.pin(ROOT/'preflight.json',results)
    print('All public-only solutions match the reference, controls pass.',results['controls']['G-r1'])
