"""Run in the isolated study namespace. Keep the original account, broker, ephemeral and seal contracts."""
import concurrent.futures as cf
import csv,fcntl,io,json,sys,threading,time,os,hashlib,subprocess
from pathlib import Path
CODE=Path(__file__).resolve().parent; ROOT=CODE.parent; BASE=ROOT.parent
PREV=BASE/'abc-info-ablation-20261212-r1'
LEGACY=BASE/'five12-20261210-7921fe13/engine/legacy'
sys.path.insert(0,str(LEGACY))
import trial,native
import ablation as aa,design,judge,controls
import solver_adapter as adapter
import solver_adapter_check as smoke
from health import main as service_check
read=trial.read_json;spec=design.make(ROOT.name)
stop=threading.Event()
examples={};states={}
TRAIN=['05-A','05-B']
CAT={k:ROOT/('training' if k in TRAIN else 'projects')/k for k in TRAIN+sorted({v['task'] for v in spec['slots']})}
def require(ok,reason):
 if not ok:raise ValueError(reason)
def keep(p,b):
 if p.is_file():require(p.read_bytes()==b,'frozen bytes changed '+str(p))
 else:trial.write_atomic(p,b)
def pin_json(p,v):keep(p,trial.json_bytes(v))
def pin_text(p,s):keep(p,s.encode('utf8'))
def csvfile(p,rows):
 s=io.StringIO();w=csv.DictWriter(s,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
 keep(p,s.getvalue().encode('utf-8-sig'))

def prepare():
 prev=read(PREV/'source-lock.json')
 for f in ('solver_adapter.py','solver_adapter_check.py','health.py','ablation.py','casebook.py'):
  require(trial.sha(CODE/f)==prev['code'][f],'previous adapter mismatch '+f)
 deps={p:h for p,h in {**prev['reused'],**prev['dependencies']}.items() if '/engine/legacy/' in p}
 for p,h in deps.items():require(trial.sha(BASE/p)==h,'old engine drift '+p)
 prior=read(PREV/'case-lock.json');priorviews=read(PREV/'preflight.json')['views']
 views={};checks={}
 for k,case in CAT.items():
  views[k]=adapter.preflight_case(case/'public','task.md')
  if k in TRAIN:
   require(prior[k]['files']==trial.tree(case) and priorviews[k]==views[k], 'AB prompt or pack drift')
   for tag,name in [('ref','reference-answer.json'),('target','targeted-error.json'),('empty',None)]:
    res=native._run(case,(case/'private'/name).read_text('utf-8-sig') if name else '{}')
    checks[k+tag]=res['total']
    require(res['total']==2 if tag=='ref' else (res['total']==0 if tag=='empty' else res['total']<2),'AB controls')
 for p in 'FM':
  for f,v in controls.pair(ROOT,p).items():
   pin_json(ROOT/'private'/(p+'-'+f+'.json'),v)
 pin_json(ROOT/'preflight.json',dict(views=views,training=checks,broker=smoke.controls(),c_controls=64))
 pin_json(ROOT/'protocol.json',spec)
 pin_json(ROOT/'source-lock.json',dict(dependencies=deps,previous={k:trial.sha(PREV/k) for k in ['protocol.json','source-lock.json','case-lock.json','preflight.json']},
  files={k:trial.tree(ROOT/k) for k in ['code','training','sources','projects','private']},protocol=trial.sha(ROOT/'protocol.json'),preflight=trial.sha(ROOT/'preflight.json')))
 if not (ROOT/'registered.json').exists():
  require(not (ROOT/'train').exists() and not (ROOT/'tests').exists(),'late registration')
  pin_json(ROOT/'registered.json',dict(utc=trial.now(),protocol=trial.sha(ROOT/'protocol.json'),source_lock=trial.sha(ROOT/'source-lock.json'),planned_slots=48))
 registration=read(ROOT/'registered.json')
 require(registration['protocol']==trial.sha(ROOT/'protocol.json') and registration['source_lock']==trial.sha(ROOT/'source-lock.json'),'registration drift')
 print('locked',registration['utc'],registration['protocol'],'64 C controls plus six original A/B controls checked',flush=True)

def at(stage,i):return trial.sealed(ROOT/stage/'runs'/i)
def status(phase,**kw):
 trial.save(ROOT/'status.json',dict(phase=phase,utc=trial.now(),counts={s:len(list((ROOT/s/'runs').glob('*/seal.json'))) for s in ['train','learning','tests']},**kw))

def once(stage,ident,action):
 u=trial.Runner.__new__(trial.Runner);u.root=ROOT/stage;u.stop=stop
 folder=u.root/'runs'/ident
 previous=sorted(folder.glob('attempt-*'))
 if not (folder/'seal.json').exists() and len(previous)==2 and all({q.name for q in a.iterdir()}=={'failure.json'} and read(a/'failure.json')['reason']=='account/read: rpc_error_-32603' and read(a/'failure.json')['kind']=='transport' for a in previous):
  # Old host can error before a session exists. One predeclared additional authenticated opening only, same ID.
  with (folder/'.worker.lock').open('a') as lock:
   fcntl.flock(lock,fcntl.LOCK_EX)
   require(not stop.is_set() and not (folder/'seal.json').exists(),'stop during recovery')
   p=folder/'attempt-3';p.mkdir()
   start=time.monotonic()
   try:
    with trial.AccountSession(model=spec['model'],effort=spec['effort'],development_model=True) as session:
     session.preflight['account_owner_matched']=True;trial.save(p/'session.json',session.preflight)
     action(session,p)
    trial.save(p/'completion.json',dict(at=trial.now(),thread=session.thread_id,seconds=round(time.monotonic()-start,3),files_before_completion=trial.tree(p)))
    return trial.seal_completed(folder,p)
   except Exception as e:
    trial.fault(p,e,'recovery')
    raise
 return u.once(ident,action)
def solve(key,note=None):return adapter.solve(key,note,public_dir=CAT[key]/'public',instruction='task.md')
def train(j):
 once('train',j['id'],solve(j['task']))
def training_view(block):
 data={}
 for role in 'AB':
  uid=block[0]+'-'+role+'-'+block.split('-')[1];key='05-'+role
  a=at('train',uid);adapter.verify_attempt(a);text=(a/'report.md').read_bytes().decode('utf8')
  grade=native._run(CAT[key],text)
  pin_json(ROOT/'train/feedback'/(uid+'.json'),grade)
  data[role]=dict(public=trial.stage_input(CAT[key]),own_submission=text,tools=aa.tool_events(read(a/'actions.json')),status='success' if grade['total']==2 else 'failure')
 return data
def learn(j):
 uid=j['id'];view=aa.project(examples[j['block']],j['condition'])
 pin_json(ROOT/'views'/(uid+'.json'),view)
 msg=aa.prompt(view)
 def one(session,p):
  reply=trial.text_turn(session,p,msg,seconds=500)
  pin_text(p/'note-full.md',reply)
 a=once('learning',uid,one)
 require((a/'input.txt').read_bytes()==msg.encode(),'writer input drift')
 raw=(a/'note-full.md').read_bytes().decode()
 pin_text(ROOT/'frozen'/(uid+'.md'),aa.frozen(raw))
def freeze():
 for j in spec['learning']:
  uid=j['id'];p=at('learning',uid);raw=(p/'note-full.md').read_bytes().decode()
  actual=aa.frozen(raw)
  for tag,val in [(uid,actual)]+([(uid+'R',actual+'\n'+design.REMINDER)] if j['condition']=='E4' else []):
   pin_text(ROOT/'frozen'/(tag+'.md'),val)
   states[tag]=dict(writer=uid,prompt=trial.sha(p/'input.txt'),view=trial.sha(ROOT/'views'/(uid+'.json')),note=trial.text_hash(val),length=len(val),truncated=len(raw.strip())>1200)
 require(len(states)==18,'missing state')
 pin_json(ROOT/'state-lock.json',states)
 if not (ROOT/'freeze.json').exists():
  require(not (ROOT/'tests').exists(),'late freeze')
  pin_json(ROOT/'freeze.json',dict(utc=trial.now(),notes_lock=trial.sha(ROOT/'state-lock.json'),protocol=trial.sha(ROOT/'protocol.json'),train_seals={j['id']:trial.sha(ROOT/'train/runs'/j['id']/'seal.json') for j in spec['training']}))
def note(j):
 if j['condition']=='E0':return None
 uid=j['block']+'-'+j['condition'];data=(ROOT/'frozen'/(uid+'.md')).read_bytes().decode()
 require(trial.text_hash(data)==states[uid]['note'],'injection mismatch')
 return data
def test(j):
 msg=note(j)
 def one(session,p):
  pin_json(p/'treatment.json',dict(**j,sha256=None if msg is None else trial.text_hash(msg)))
  solve(j['task'],msg)(session,p)
 once('tests',j['id'],one)
def batch(stage,jobs,fn):
 status(stage);errors={}
 def work(j):
  if stop.is_set():return
  try:
   fn(j)
   print('sealed',stage,j['id'],flush=True)
  except Exception as e:
   errors[j['id']]=type(e).__name__+': '+str(e)[:200]
   if isinstance(e,trial.ServiceBlocked) or trial.global_fault(str(e)):stop.set()
 with cf.ThreadPoolExecutor(spec['workers']) as pool:list(pool.map(work,jobs))
 if errors or stop.is_set():
  trial.save(ROOT/('pause-'+stage+'-'+str(time.time_ns())+'.json'),dict(utc=trial.now(),errors=errors))
  status('paused',stage=stage,errors=list(errors))
  raise RuntimeError('paused '+stage)
 for j in jobs:at(stage,j['id'])
def start():
 service_check()
 batch('train',spec['training'],train)
 for b in sorted(set(j['block'] for j in spec['training'])):examples[b]=training_view(b)
 batch('learning',spec['learning'],learn)
 freeze()
 batch('tests',spec['slots'],test)
 status('scoring')
 replay()
def replay():
 for j in spec['slots']:at('tests',j['id'])
 states.update(read(ROOT/'state-lock.json'))
 require(trial.sha(ROOT/'state-lock.json')==read(ROOT/'freeze.json')['notes_lock'],'changed state')
 views=read(ROOT/'preflight.json')['views']
 seen=set();charges=[];rows=[]
 for stage,key in [('train','training'),('learning','learning'),('tests','slots')]:
  for j in spec[key]:
   uid=j['id'];p=at(stage,uid)
   receipt=read(p.parent/'seal.json');m=read(p/'session.json')
   require(m['model']==spec['model'] and m['effort']==spec['effort'] and m['account_owner_matched'] and m['ephemeral'] and not m['history_turns'] and not m['network_access'] and m['read_only'] and not m['mcp_servers'] and not m['dynamic_tools'] and not m['instruction_sources'] and not m['provider_fallback_allowed'] and not m['refresh_token_copied'],'session contract')
   require(m['thread_id'] not in seen and receipt['thread']==m['thread_id'],'not unique')
   seen.add(m['thread_id'])
   for f in sorted(p.glob('response*.json')):
    r=read(f)
    require(r['thread_id']==m['thread_id'] and r['model']==spec['model'] and r['audit']['native_tool_calls']==0 and r['audit']['prompt_sha256']==trial.sha(p/f.name.replace('response','input').replace('.json','.txt')),'response presentation')
   usage=r['thread_usage_total'] or {}
   cost=dict(stage=stage,id=uid,tokens=usage.get('totalTokens'),input=usage.get('inputTokens'),cached=usage.get('cachedInputTokens'),output=usage.get('outputTokens'),seconds=receipt['seconds'],attempt=p.name,seal=trial.sha(p.parent/'seal.json'))
   charges.append(cost)
   if stage=='learning':
    require((p/'input.txt').read_bytes()==aa.prompt(aa.project(training_view(j['block']),j['condition'])).encode(),'writer input reconstruction')
    continue
   text=note(j) if stage=='tests' else None
   v=read(p/'view.json');k=j['task']
   require(v['common_sha256']==views[k]['public_prompt_sha256'] and v['skill_sha256']==(trial.text_hash(text) if text is not None else None),'solver view drift')
   cost['tools']=adapter.replay_tools(CAT[k]/'public',p)
   if stage=='train':continue
   ref=read(ROOT/'private'/(k+'.json'))
   grade=judge.grade((p/'report.md').read_text(encoding='utf8'),ref['reference'],ref['role'])
   pin_json(ROOT/'scores'/(uid+'.json'),grade)
   rows.append(dict(**j,**{key:(json.dumps(val,separators=(',',':')) if isinstance(val,(list,dict)) else val) for key,val in grade.items()},
    tokens=cost['tokens'],seconds=cost['seconds'],tools=cost['tools'],termination=read(p/'trace-summary.json')['termination'],
    note_sha256=v['skill_sha256'],seal=cost['seal'],answer=(p/'report.md').relative_to(ROOT).as_posix(),trace=(p/'trace.jsonl').relative_to(ROOT).as_posix()))
 require(len(seen)==72 and len(rows)==48,'coverage')
 pin_json(ROOT/'usage.json',charges);csvfile(ROOT/'results.csv',rows)
 if not (ROOT/'finished.json').exists():pin_json(ROOT/'finished.json',dict(scored_utc=trial.now(),result_hash=trial.sha(ROOT/'results.csv'),sealed_study_sessions=len(seen)))
 status('complete',unique_threads=len(seen),operations=sum(c.get('tools',0) for c in charges))
 print('all sessions checked, tool responses replayed and results saved',flush=True)
if __name__=='__main__':
 with (ROOT/'.run.lock').open('a') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  prepare()
  if sys.argv[1]=='execute':start()
  elif sys.argv[1]=='replay':replay()
  elif sys.argv[1]!='plan':raise ValueError(sys.argv[1])
