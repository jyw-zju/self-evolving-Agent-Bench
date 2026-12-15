"""Server-only experiment runner; observable text, public broker, sealed attempts."""
from pathlib import Path,PurePosixPath
import json,os,sys,time,hashlib,subprocess,tempfile,traceback,concurrent.futures as cf,re,sqlite3,shutil,uuid,threading,csv,difflib
R=Path(__file__).resolve().parents[1];V=R.name
os.environ['ABC_STUDY_DIR']=str(R)
sys.path.insert(0,str(R/'code/engine'))
from study import solve, Session, Lab, public_prompt, text_turn, LEARN_INSTRUCTION
def read(p):return json.loads(p.read_bytes())
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def digest(s):return hashlib.sha256(s.encode()).hexdigest()
def dump(p,obj):
 p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(obj,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
def inv(p):return {f.relative_to(p).as_posix():sha(f) for f in sorted(p.rglob('*')) if f.is_file() and '__pycache__' not in f.parts}
dirs={k:next((R/'results').glob(prefix+'*/'+V)) for k,prefix in [('T','EvoLab-16'),('F','EvoLab-ESOL双'),('H','EvoLab-ESOL三')]}
pro={k:read(v/'protocol.json') for k,v in dirs.items()};cases={k:R/v for k,v in pro['T']['case_paths'].items()}
orig=R/'inputs/12.10三条件与难度复核';native=read(R/'inputs/EvoLab-16组科学迁移题包/index.json')['tasks'];idx={v['id']:v for v in native}
def grade(k,answer):
 z=subprocess.run([sys.executable,'-B',str(cases[k]/'private/grade.py'),str(answer)],capture_output=True,text=True,timeout=120)
 if z.returncode: raise ValueError('grader failure '+k+' '+z.stderr[-180:])
 return json.loads(z.stdout)
def sealpath(folder):
 x=read(folder/'seal.json');p=folder/x['attempt']
 if inv(p)!=x['files']:raise ValueError('seal mismatch '+str(folder))
 return p
def job(line,name,func):
 folder=dirs[line]/'runs'/name
 if (folder/'seal.json').exists():return sealpath(folder)
 folder.mkdir(parents=True,exist_ok=True)
 if (folder/'fault.json').exists():raise RuntimeError(read(folder/'fault.json')['reason'])
 for attempt in range(1,3):
  d=folder/f'attempt-{attempt}'
  if d.exists():continue
  d.mkdir();start=time.monotonic()
  try:
   with Session(model='gpt-5.6-luna',effort='medium',development_model=True) as s:
    dump(d/'session.json',s.preflight);func(s,d)
   dump(folder/'seal.json',dict(attempt=d.name,files=inv(d),seconds=round(time.monotonic()-start,2),thread=s.thread_id));print(line,name,'sealed',flush=True);return d
  except (OSError,TimeoutError,RuntimeError,ValueError) as e:
   msg=(type(e).__name__+' '+str(e))[:400];dump(d/'failure.json',{'reason':msg});print(line,name,msg,flush=True)
   if any(t in msg for t in ['quota','authentication','model_selection','unexpected','empty note','package','not a JSON','model rerouting','permission']):break
   time.sleep(4)
 dump(folder/'fault.json',{'reason':msg if 'msg' in locals() else 'attempt budget exhausted'});raise RuntimeError(read(folder/'fault.json')['reason'])
def note(line,tag,prompt):
 def make(s,d):
  txt=text_turn(s,d,prompt)
  if not txt.strip():raise ValueError('empty note')
  (d/'note.md').write_text(txt.strip()+'\n',encoding='utf8')
 return (job(line,tag,make)/'note.md').read_text()
def taskview(k):return {f.name:f.read_text(encoding='utf-8-sig') for f in sorted((cases[k]/'public').iterdir()) if f.is_file()}
def norm(s):return json.dumps(s,ensure_ascii=False)
generic='Write one concise reusable scientific field note (at most 450 words) for an unknown future task, using only the training material below. Explain when evidence warrants a check and what decision follows. Omit example-specific names, identifiers and numerical answers. Return only the note.'
rule='Act as an independent methods instructor. Read only these two public training packets. Write a single short, transferable methodological rule (one sentence, maximum 60 words) for a future scientist. No named examples, identifiers, numerical answers or assumed future task. Output the rule only.'
def frozen(line,key,txt):
 p=dirs[line]/'frozen'/key/'note.md';p.parent.mkdir(parents=True,exist_ok=True)
 if p.exists():assert p.read_text()==txt
 else:p.write_text(txt,encoding='utf8')
 return txt
def prepare_T(g):
 a={};b={}
 for role in ['A','B']:
  k=g+'-'+role;d=job('T',k+'-train',solve(k,None,public_dir=cases[k]/'public',instruction='task.md')); pub=taskview(k);a[role]=pub;b[role]=dict(pub,own_answer=(d/'report.md').read_text(),actions=read(d/'actions.json'),training_feedback=grade(k,d/'report.md'),training_reference=read(cases[k]/'private/reference-answer.json'))
 for arm,prompt in [('skill',LEARN_INSTRUCTION+'\n'+norm(b)),('rule',rule+'\n'+norm(a))]:
  frozen('T',g+'-'+arm,note('T',g+'-learn-'+arm,prompt))
def prepviews():
 demo={};tr={}
 for role in 'AB':
  k='05-'+role;folder=orig/'runs'/('05-'+role+'-train');x=read(folder/'seal.json');d=folder/x['attempt']
  assert all(sha(d/f)==h for f,h in x['files'].items())
  demo[role]=dict(public=taskview(k),standard_answer=read(cases[k]/'private/reference-answer.json'))
  tr[role]=dict(public=taskview(k),observable_actions_and_returns=read(d/'actions.json'),own_submission=(d/'report.md').read_text(),status='success' if grade(k,d/'report.md')['total']==idx[k]['maximum'] else 'failure')
 for name,val in [('demo',demo),('trace',tr)]:dump(dirs['F']/'training-views'/(name+'.json'),val)
 return demo,tr
def prepare_F(arm,demo,tr):
 if arm in ['demo-summary','trace-summary']:
  data=demo if arm=='demo-summary' else tr
  return frozen('F',arm,note('F','learn-'+arm,generic+'\n'+norm(data)))
 if arm=='gdpevo-creator':
  up=R/'upstream/GDPevo/evaluation/eval_workspace/codex_skill_creator_comparison'
  fixed=(up/'guides/agent_prompts.md').read_text().split('## Fewshot Skill Generation',1)[1].split('```text\n',1)[1].split('\n```',1)[0]
  fixed=fixed.replace('<opaque_uuid>',str(uuid.uuid4())).replace('<model_profile_id>','gpt56luna_medium')
  contract=(up/'creators/COMMON_CONTRACT.md').read_text()
  adapted=fixed.replace('train_005','train_002').replace('five','two'); revised=contract.replace('five','two')
  data={'creator_contract.md':revised}
  bundle=up/'creators/codex/upstream'
  for f in sorted(bundle.rglob('*')):
   if f.is_file():data['creator/'+f.relative_to(bundle).as_posix()]=f.read_text()
  for i,key in enumerate('AB',1):
   n=f'train_{i:03d}';data['train_tasks/'+n+'/input/prompt.txt']=demo[key]['public']['task.md']
   for name,text in demo[key]['public'].items():data['train_tasks/'+n+'/input/payloads/'+name]=text
   data['train_answers/'+n+'/answer.json']=demo[key]['standard_answer']
  adapter='The isolated file interface stages the following virtual file map. Produce files in one response as a JSON object mapping paths relative to /work/skill to exact UTF-8 contents. The host writes them once. Every relative attachment must exist. The test environment reads UTF-8 text and supports read-only SQLite; give standalone instructions or readable supporting Markdown, JSON or SQL. No shell, Python runtime, network calls or independent tools are offered to the solver.'
  a=dirs['F']/'adaptations';a.mkdir(exist_ok=True);(a/'gdpevo.diff').write_text(''.join(difflib.unified_diff((fixed+'\n'+contract).splitlines(True),(adapted+'\n'+revised+'\n'+adapter).splitlines(True))))
  msg=note('F','learn-'+arm,adapted+'\n'+adapter+'\n'+norm(data))
  src=msg.strip();src=re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$','',src)
  obj=json.loads(src);assert isinstance(obj,dict) and 'SKILL.md' in obj
  dest=dirs['F']/'frozen'/arm/'skill';dest.mkdir(parents=True,exist_ok=True)
  for n,t in obj.items():
   q=PurePosixPath(n)
   if q.is_absolute() or '..' in q.parts or '\\' in n or not isinstance(t,str) or q.suffix not in ('.md','.json','.txt','.sql'):raise ValueError('package reference/tool incompatible')
   p=dest/q;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(t,encoding='utf8')
  for n,t in obj.items():
   links=re.findall(r'\[[^\]]*\]\(([^)]+)\)',t)+re.findall(r'`((?:references|assets|scripts)/[\w./-]+)`',t)
   for l in links:
    q=(dest/n).parent/l.partition('#')[0]
    if l.startswith('#'):continue
    if not q.resolve().is_relative_to(dest.resolve()) or not q.is_file():raise ValueError('package attachment missing '+l)
  dump(dest.parent/'manifest.json',{n:{'sha256':sha(dest/n),'size':(dest/n).stat().st_size} for n in obj})
  # The broker stages all referenced attachments inline with their file names, outside the common C prompt.
  return frozen('F',arm,obj['SKILL.md']+''.join('\n\nFrozen attachment '+n+'\n'+obj[n] for n in sorted(obj) if n!='SKILL.md'))
 if arm=='reasoningbank':
  import runpy
  up=R/'upstream/reasoning-bank/WebArena'
  raw=runpy.run_path(str(up/'prompts/memory_instruction.py'))
  mem={}; fo=dirs['F']/'frozen'/arm;fo.mkdir(parents=True,exist_ok=True)
  for role,x in tr.items():
   templ=raw['SUCCESSFUL_SI' if x['status']=='success' else 'FAILED_SI'];adapt=templ.replace('expert in web navigation','expert in scientific data analysis')
   mem[role]=note('F','learn-memory-'+role,adapt+'\nReturn only the requested memory items.\n'+norm(x))
  dump(fo/'training-index.json',{k:dict(task=tr[k]['public']['task.md'],memory=m) for k,m in mem.items()})
  from retrieval import select
  sel=select(fo/'training-index.json',taskview('05-C1')['task.md'],R/'runtime',fo)
  return frozen('F',arm,mem[sel])
def zero():
 checks={};man=read(R/'input-manifest.json')
 for n,v in man.items():
  if n.startswith(('inputs/','upstream/')):assert sha(R/n)==v['sha256'],n
 with tempfile.TemporaryDirectory() as t:
  temp=Path(t);blank=temp/'blank.json';blank.write_text('{}')
  for k,p in cases.items():
   ref=p/'private/reference-answer.json';ng=idx[k]['negative'];neg=p/'private'/ng
   checks[k]={n:grade(k,f)['total'] for n,f in [('reference',ref),('blank',blank),('targeted',neg)]}
   assert checks[k]['reference']==idx[k]['maximum'] and checks[k]['blank']==0 and checks[k]['targeted']<idx[k]['maximum'],k
  public=temp/'public';public.mkdir();(public/'allowed.txt').write_text('visible-sample');(temp/'outside.txt').write_text('private-sample')
  lab=Lab(public);assert lab.read_lines('allowed.txt',1)['text']=='visible-sample'
  for k in ('../outside.txt',str(temp/'outside.txt'),'auth.json'):
   try:lab.read_lines(k,1)
   except ValueError:pass
   else:raise ValueError('broker accepted foreign file')
  for sql in ("ATTACH DATABASE ':memory:' AS other","SELECT load_extension('absent')"):
   try:lab.query(sql)
   except (ValueError,sqlite3.DatabaseError):pass
   else:raise ValueError('broker accepted external operation')
  lab.close()
 legacy_notes=pro['H']['notes']
 for a,n in legacy_notes.items():
  f=R/n['filename'];assert sha(f)==n['sha256_bytes'] and digest(f.read_text())==n['sha256_injected'];frozen('H',a,f.read_text())
 for k in ['05-A','05-B','05-C1','05-C2']:
  withlab=Lab(cases[k]/'public');h=digest(public_prompt(withlab,'task.md'));withlab.close()
  # Windows manifest and currently staged bytes; original test views hashed before conclusions.
  hroot=orig/'runs'/(k+'-train')
  if hroot.exists():x=read(hroot/'seal.json');assert read(hroot/x['attempt']/'view.json')['common_sha256']==h
  elif k.startswith('05-C'): assert h in [c['view'] for c in read(dirs['H']/'reuse-audit.json')['candidates'] if c['id'].startswith(k) and c['source']==orig.name]
  checks[k]['common_public_prompt_sha256']=h
 for l,d in dirs.items():dump(d/'preflight.json',{'grader':checks,'broker':'public read allowed; absolute, traversal, auth name and unsafe SQL denied','cli':'0.167.0 Linux; Windows training 0.174.0-alpha.17; identical observable broker and budget','history':0,'note-hashes':legacy_notes})
 print('zero checks passed',flush=True)
def attempt(line,s):
 arm=s['condition'];k=s['task'];notev=None
 if arm!='base':
  key=(k[:2]+'-'+arm) if line=='T' else arm
  f=dirs[line]/'frozen'/key/'note.md'
  if not f.is_file():raise ValueError('frozen state unavailable '+key)
  notev=f.read_text()
 return job(line,s['id'],solve(k,notev,public_dir=cases[k]/'public',instruction='task.md'))
def line_run(line):
 d=dirs[line];problems={}
 if line=='T':
  with cf.ThreadPoolExecutor(3) as pool:
   jobs={pool.submit(prepare_T,g):g for g in ('13','15','11')}
   for f,g in jobs.items():
    try:f.result()
    except Exception as e:problems[g]=str(e)
 elif line=='F':
  demo,tr=prepviews()
  with cf.ThreadPoolExecutor(2) as pool:
   jobs={pool.submit(prepare_F,a,demo,tr):a for a in ['demo-summary','trace-summary','gdpevo-creator','reasoningbank']}
   for f,a in jobs.items():
    try:f.result()
    except Exception as e:problems[a]=str(e) or type(e).__name__
 lockpath=d/'state-lock.json';states=inv(d/'frozen')
 if lockpath.exists(): assert read(lockpath)==states
 else:dump(lockpath,states)
 dump(d/'learning-issues.json',problems)
 # Deterministic launch sequence. Each valid result seals before the next starts within the line.
 slots=pro[line]['slots']
 for s in slots:
  try:
   if inv(d/'frozen')!=states:raise ValueError('changed state')
   attempt(line,s)
  except Exception as e:
   problems[s['id']]=str(e);print(line,s['id'],'fault',str(e)[:150],flush=True)
   if any(m in str(e).lower() for m in ('quota','authentication','model_selection')):
    for other in slots[slots.index(s)+1:]:problems[other['id']]='same unavailable backend: '+str(e)
    break
 dump(d/'execution-issues.json',problems)
 return problems
if __name__=='__main__':
 if sys.argv[1]=='check': zero()
 else:line_run(sys.argv[1])
