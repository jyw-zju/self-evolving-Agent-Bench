"""Scoring for a single submission and for a pair, pure stdlib, no model judge."""
import csv,io,json,re,sys
from pathlib import Path

MOVING=('A1','A2','B1','B2')
FIXED=('P','N')
ROLES=MOVING+FIXED
def read(p):return json.loads(p.read_bytes())
def rows(p):
    return list(csv.DictReader(io.StringIO(p.read_bytes().decode('utf-8-sig'))))
def unique(pairs):
    result={}
    for k,v in pairs:
        if k in result:raise ValueError('duplicate key')
        result[k]=v
    return result

def obj(text):
    s=text.strip().strip('\ufeff')
    f=re.fullmatch(r'\x60{3}(?:json|csv|tsv)?\s*(.*?)\s*\x60{3}',s,re.S|re.I)
    if f:s=f[1].strip()
    if not s:raise ValueError('blank')
    if s[0] in '{[':
        data=json.loads(s,object_pairs_hook=unique)
    else:
        first=s.splitlines()[0]
        if 'report' not in first.lower():raise ValueError('non-table')
        sep='|' if '|' in first else '\t' if '\t' in first else ','
        if sep=='|':
            lines=[x.strip().strip('|') for x in s.splitlines() if x.strip()]
            lines=[v for v in lines if not re.fullmatch('[-:| ]+',v)]
            s='\n'.join(lines)
        data=list(csv.DictReader(io.StringIO(s),delimiter=sep,skipinitialspace=True))
    if isinstance(data,dict) and set(data)=={'reports'}:data=data['reports']
    if isinstance(data,list):
        out=[]
        for v in data:
            if not isinstance(v,dict):raise ValueError('missing row')
            v={str(k).strip().lower():el for k,el in v.items()}
            rid=v.pop('report_id',v.pop('report',''))
            out.append((str(rid).strip().upper(),v))
        data=unique(out)
    if not isinstance(data,dict):raise ValueError('root')
    return unique([(str(k).strip().upper(),v) for k,v in data.items()])

def decision(x):
    if type(x)==bool:return x
    if type(x) in (int,str):
        w=str(x).strip().lower()
        if w in ('true','1','yes','admit','accept','accepted','eligible','admissible'):return True
        if w in ('false','0','no','reject','rejected','exclude','ineligible','inadmissible'):return False
    return None
def idset(value,mapping):
    if isinstance(value,str):
        v=value.strip()
        if v.lower() in ('[]','{}','none','∅','empty','-','—'):value=[]
        elif v:
            value=[s.strip("'\" ") for s in re.split(r'[,;\s]+',v.strip('[]{} '))]
    if not isinstance(value,list) or any(not isinstance(t,str) or t.strip().upper() not in mapping for t in value):return None
    return sorted(set(mapping[t.strip().upper()] for t in value))

def maps(public):
    obs=rows(public/'observations.csv')
    key='age_days' if 'age_days' in obs[0] else 'concentration'
    target='28' if key=='age_days' else '500'
    units={z['unit_id'].upper():z['unit_id'] for z in obs}
    targets={z['observation_id'].upper():z['observation_id'] for z in obs if z[key]==target}
    assert len(units)==len(targets)
    # Exact, unambiguous aliases: only one target observation per unit.
    one={z['unit_id'].upper():z['observation_id'] for z in obs if z[key]==target}
    many={z['observation_id'].upper():z['unit_id'] for z in obs}
    return units|many,targets|one

def score(folder,text):
    ref=read(folder/'private/reference.json')
    maps_o,maps_m=maps(folder/'public')
    reason=''
    try:
        data=obj(text)
        if set(data)-set(ref):raise ValueError('unlisted report')
    except (ValueError,TypeError,KeyError,RecursionError) as e:
        data={};reason=str(e)[:110]
    scored={}
    for i,gold in ref.items():
        v=data.get(i)
        if not isinstance(v,dict):v={}
        try:v=unique([(str(k).strip().lower(),x) for k,x in v.items()])
        except ValueError:v={}
        o=idset(v.get('overlap'),maps_o);m=idset(v.get('missing'),maps_m);a=decision(v.get('admit'))
        valid=o is not None and m is not None and a is not None
        evid=(o==gold['overlap'] and m==gold['missing'])
        good=(a==gold['admit'])
        scored[i]=dict(observed=dict(overlap=o,missing=m,admit=a),expected=gold,
                valid=valid,overlap_correct=o==gold['overlap'],missing_correct=m==gold['missing'],
                evidence=evid,decision=good,joint=evid and good,
                decision_given_own_evidence=(a==(not o and not m)) if valid else None,
                evidence_right_decision_wrong=evid and a is not None and not good,
                evidence_right_decision_absent=evid and a is None)
    counts={k:sum(int(v[k]) for v in scored.values()) for k in ('valid','evidence','decision','joint','overlap_correct','missing_correct','evidence_right_decision_wrong','evidence_right_decision_absent')}
    return dict(raw=counts['joint'],maximum=6,native_format=counts['valid']==6,format_error=reason,
                counts=counts,rows=scored)
def combine(mask,L,R):
    byrole={}
    for r in ROLES:
        i=mask[r]
        l,u=L['rows'][i],R['rows'][i]
        flip=l['expected']['admit']!=u['expected']['admit']
        assert flip==(r in MOVING)
        byrole[r]=dict(id=i,expected_change=flip,**{k:l[k] and u[k] for k in ('valid','evidence','decision','joint','overlap_correct','missing_correct')},
          actual_change=l['observed']['admit']!=u['observed']['admit'] if l['observed']['admit'] is not None and u['observed']['admit'] is not None else None)
    def n(rs,field='joint'):return sum(int(byrole[r][field]) for r in rs)
    return dict(Q=n(MOVING)/4,moving=n(MOVING),fixed=n(FIXED),A=n(MOVING[:2]),B=n(MOVING[2:]),
        paired_evidence=n(MOVING,'evidence'),paired_decision=n(MOVING,'decision'),paired_valid=n(MOVING,'valid'),
        all_six=int(n(ROLES)==6),byrole=byrole)
if __name__=='__main__':
    pack,*answers=map(Path,sys.argv[1:])
    if len(answers)==1:out=score(pack,answers[0].read_bytes().decode('utf8'))
    elif len(answers)==2:
        out=combine(read(pack/'organizer.json')['reports'],*[score(pack/s,path.read_bytes().decode('utf8')) for s,path in zip('LR',answers)])
    else:raise SystemExit('python grade.py <side-folder> <report> | <block-folder> <left> <right>')
    print(json.dumps(out,ensure_ascii=False,indent=2))
