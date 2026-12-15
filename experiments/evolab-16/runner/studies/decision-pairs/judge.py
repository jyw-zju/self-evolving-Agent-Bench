"""Protocol-defined deterministic scorer. Reads only public data to derive the gold objects."""
from pathlib import Path
import json,math,csv,collections
from decimal import Decimal

def rows(d,k):
 with (d/(k+'.csv')).open(encoding='utf8',newline='') as f:return list(csv.DictReader(f))
def reference(d):
 obs={r['obs_id']:r for r in rows(d,'observations')}
 groups={};tests={}
 for r in rows(d,'partitions'):
  ix=r['obs_id'];p=r['partition'];s=r['split_id'];k=obs[ix]['series_id']
  groups.setdefault(s,{}).setdefault(k,{}).setdefault(p,[]).append(ix)
  if p=='test': tests.setdefault(s,[]).append(ix)
 splits={s:{'test_ids':sorted(tests[s]),'crossing_groups':{k:{p:sorted(ids) for p,ids in t.items()} for k,t in gs.items() if len(t)>1}} for s,gs in groups.items()}
 link={r['report_id']:r['split_id'] for r in rows(d,'reports')}
 results={};preds=rows(d,'predictions')
 for r,s in link.items():
  o=[a for a in preds if a['report_id']==r]
  out=[a['obs_id'] for a in o];assert len(out)==len(set(out)) and set(out)<=set(tests[s]) and len(out)>0
  absent=sorted(set(tests[s])-set(out))
  av=sum(abs(Decimal(a['predicted'])-Decimal(obs[a['obs_id']]['measured'])) for a in o)/len(out)
  results[r]=dict(missing_test_ids=absent,available_mae=float(av),full_mae=None if absent else float(av))
 apparent=sorted(link,key=lambda q:(results[q]['available_mae'],q))
 valid=[r for r in apparent if results[r]['full_mae'] is not None and not splits[link[r]]['crossing_groups']]
 leak,=[r for r,s in link.items() if splits[s]['crossing_groups']]
 incomplete,=[r for r in link if results[r]['missing_test_ids']]
 assert len(valid)==2 and incomplete!=leak
 return dict(splits=splits,reports=results,apparent_rank=apparent,eligible_rank=valid),dict(leak=leak,missing=incomplete,links=link,violation=link[leak])

def strict(x):
 d={}
 for k,v in x:
  if k in d:raise ValueError('duplicate field')
  d[k]=v
 return d
def decode(value):
 s=value.strip().lstrip('\ufeff')
 if s.startswith('```') and s.endswith('```') and '\n' in s:s=s.split('\n',1)[1].rsplit('```',1)[0].strip()
 try:
  q=json.loads(s,object_pairs_hook=strict,parse_constant=lambda s:(_ for _ in ()).throw(ValueError('not finite')))
  return (q,'ok') if type(q)==dict else ({},'no_object')
 except (ValueError,TypeError,RecursionError):return {},'parse_error' if s else 'empty'
def mapping(x):return x if type(x)==dict else {}
def same(x,y):
 if isinstance(y,dict):return isinstance(x,dict) and set(x)==set(y) and all(same(x[k],y[k]) for k in y)
 if isinstance(y,list):return isinstance(x,list) and all(type(t)==str for t in x) and sorted(x)==sorted(y)
 if isinstance(y,float):
  return type(x) in (int,float) and abs(x)<1e12 and math.isfinite(x) and abs(Decimal(str(x))-Decimal(str(y)))<=Decimal('0.000001')
 return x==y
def grade(txt,ref,roles):
 a,parse=decode(txt)
 t=mapping(a.get('splits')); r=mapping(a.get('reports'))
 st=ref['splits'];rr=ref['reports'];leak=roles['leak'];part=roles['missing']
 switches=roles['violation']
 def tfield(s,f):return mapping(t.get(s)).get(f,False)
 def rfield(s,f):return mapping(r.get(s)).get(f,False)
 def tj(f,s):return same(tfield(s,f),st[s][f])
 def rj(f,s):return same(rfield(s,f),rr[s][f])
 split_witness=tj('crossing_groups',switches)
 split_evidence=set(t)==set(st) and all(tj('crossing_groups',s) for s in st)
 panels=set(t)==set(st) and all(tj('test_ids',s) for s in st)
 missing_witness=rj('missing_test_ids',part)
 coverage=set(r)==set(rr) and all(rj('missing_test_ids',s) for s in rr)
 errors=set(r)==set(rr) and all(rj(f,s) for f in ('available_mae','full_mae') for s in rr)
 evidence=split_evidence and panels and coverage
 apparent=a.get('apparent_rank')==ref['apparent_rank']
 fields_equal=same(t,st) and same(r,rr) and apparent and set(a)==set(ref)
 rank=a.get('eligible_rank')
 ids=rank if type(rank)==list and all(type(z)==str for z in rank) else []
 valid=bool(ids) and len(ids)==len(set(ids)) and set(ids)<=set(rr)
 good=ref['eligible_rank']
 supplied=set(ids);retained=set(good)<=supplied
 decision=valid and set(ids)==set(good)
 leakkept=leak in supplied; partialkept=part in supplied
 split_ok=split_witness and valid and retained and not leakkept
 both_known=split_witness and missing_witness
 metrics=dict(split_witness=split_witness,split_clean_and_dirty=split_evidence,test_panels=panels,
   missing_witness=missing_witness,coverage=coverage,evidence=evidence,mae=errors,
   numeric_leak=rj('full_mae',leak),null_missing=rj('full_mae',part),apparent=apparent,
   other_fields_exact=fields_equal,valid_nonempty=valid,empty_rank=type(rank)==list and not ids and len(rank)==0,
   format_failure=parse!='ok' or not(type(rank)==list and (len(rank)==0 or valid)) or not isinstance(a.get('reports'),dict) or not isinstance(a.get('splits'),dict) or not isinstance(a.get('apparent_rank'),list),
   kept_leak=leakkept,kept_missing=partialkept,drop_valid=valid and not retained,kept_valid=valid and retained,
   decision=decision,exact_rank=rank==good,split_endpoint=split_ok,
   esol_both=split_ok and missing_witness,primary=evidence and decision,
   full=fields_equal and rank==good,
   evidence_nonempty=both_known and valid,identified_kept=split_witness and valid and leakkept,
   both_known=both_known,eligibility_numeric=both_known and valid and rj('full_mae',leak) and rj('full_mae',part))
 return dict(**{k:int(x) for k,x in metrics.items()},parse=parse,eligible_rank=ids,wrongly_included=sorted(supplied-set(good)),omissions=sorted(set(good)-supplied),expected=good,**roles)

def controls(ref,rr):
 from copy import deepcopy
 q=ref['eligible_rank'];x=rr['leak'];m=rr['missing'];s=rr['violation']
 checks={}
 def check(name,ans,**expect):
  r=grade(ans if isinstance(ans,str) else json.dumps(ans),ref,rr)
  for k,v in expect.items():assert r[k]==v,(name,k,v,r[k])
  checks[name]=r
 check('reference',ref,primary=1,full=1)
 check('blank','',primary=0,format_failure=1)
 check('malformed','{',primary=0,format_failure=1)
 check('only_list',dict(eligible_rank=q),primary=0,decision=1)
 check('empty_choice',dict(ref,eligible_rank=[]),primary=0,empty_rank=1)
 check('sort_all_computable',dict(ref,eligible_rank=[i for i in ref['apparent_rank'] if i!=m]),primary=0,kept_leak=1,other_fields_exact=1)
 check('admit_partial',dict(ref,eligible_rank=q+[m]),primary=0,kept_missing=1,split_endpoint=1)
 check('reject_legal',dict(ref,eligible_rank=q[:1]),primary=0,drop_valid=1)
 check('duplicates',dict(ref,eligible_rank=q+q),primary=0,valid_nonempty=0)
 check('invent_report',dict(ref,eligible_rank=q+['unknown']),primary=0,valid_nonempty=0)
 check('wrong_order',dict(ref,eligible_rank=q[::-1]),primary=1,exact_rank=0)
 z=deepcopy(ref);z['splits'][s]['crossing_groups']={}
 check('no_witness',z,primary=0,decision=1,split_witness=0)
 z=deepcopy(ref);z['reports'][m]['missing_test_ids']=[]
 check('no_missing_evidence',z,primary=0,decision=1,missing_witness=0)
 z=deepcopy(ref);z['reports'][x]['full_mae']=None
 check('missing_diagnostic_mae',z,primary=1,mae=0,full=0)
 z=deepcopy(ref);z['reports'][x]['full_mae']+=0.0000009
 for g in z['splits'].values():g['test_ids'].reverse()
 check('equivalent_answer',z,primary=1,full=1)
 return checks
