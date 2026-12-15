"""A second reference path using SQL and a source ledger. No answer from a solver is read."""
from pathlib import Path
import json,sqlite3
import judge
def check(path,reference,role,source):
 db=sqlite3.connect(':memory:')
 try:
  for t in ['observations','partitions','predictions','reports']:
   table=judge.rows(path,t);f=list(table[0])
   db.execute(f"CREATE TABLE {t} ("+', '.join(f)+')')
   db.executemany("INSERT INTO "+t+" VALUES ("+','.join('?'*len(f))+")",[tuple(q.values()) for q in table])
  assert db.execute('SELECT count(*),count(distinct obs_id),count(distinct series_id) FROM observations').fetchone()==(12,12,6)
  assert db.execute('SELECT count(*) FROM partitions').fetchone()[0]==36
  assert not db.execute('SELECT split_id,obs_id FROM partitions GROUP BY 1,2 HAVING count(*)<>1').fetchall()
  rows=db.execute("""select p.split_id,o.series_id,p.partition,p.obs_id
     from observations o join partitions p using(obs_id) where (p.split_id,o.series_id) in
      (select split_id,series_id from partitions join observations using(obs_id)
       group by split_id,series_id having count(distinct partition)>1)""").fetchall()
  bad={t[0] for t in rows}
  ledger={(source['split'],source['group'],p,i) for p in ('train','validation') for i in source[p]}
  assert set(rows)==ledger and len(rows)==2
  assert set(rows)=={(s,k,p,i) for s,z in reference['splits'].items() for k,t in z['crossing_groups'].items() for p,b in t.items() for i in b}
  ans=db.execute("""select r.report_id, r.split_id, count(v.obs_id),avg(abs(v.predicted-o.measured)), group_concat(case when v.predicted is null then p.obs_id end) from reports r join partitions p on r.split_id=p.split_id and p.partition='test' join observations o on p.obs_id=o.obs_id left join predictions v on v.report_id=r.report_id and v.obs_id=p.obs_id group by 1,2 order by 4,1""").fetchall()
  assert len(ans)==4 and [row[0] for row in ans]==reference['apparent_rank']
  assert [(q,k) for q,k,n,err,m in ans if k in bad]==[(source['switched_out'],source['split'])]
  assert [(q,m) for q,k,n,err,m in ans if m]!=[] and [(q,m) for q,k,n,err,m in ans if m]==[(source['stable_missing'],source['missing'])]
  for q,k,n,err,m in ans:
   ref=reference['reports'][q]
   assert abs(ref['available_mae']-err)<1e-8 and ((ref['full_mae'] is None)==(n==3))
   assert sorted(reference['splits'][k]['test_ids'])==source['test']
   assert source['reports'][q]==k
  keep=[q for q,k,n,err,m in ans if k not in bad and n==4]
  assert keep==reference['eligible_rank'] and source['stable_keep'] in keep and role['leak']==source['switched_out']
  return dict(reference_agrees=True,sql_rows=ans,crossing=sorted(rows),eligible=keep)
 finally:db.close()

def pair(root,project):
 source=json.loads((root/'sources'/(project+'-lineage.json')).read_bytes())
 cases={};diagnostics={}
 for form in 'PQ':
  d=root/'projects'/f'{project}-{form}'/'public';ref,role=judge.reference(d);cases[form]=[d,ref,role]
  view=source['controls']['forms'][form]
  assert {row['obs_id']:row for row in judge.rows(d,'observations')}=={x['obs_id']:{k:str(v) for k,v in x.items() if k!='source_row'} for x in source['observations']}
  diagnostics[form]=dict(reference=ref,role=role,sql=check(d,ref,role,view),controls=judge.controls(ref,role))
 p,q=cases.values()
 changed=sorted(x.name for x in p[0].iterdir() if x.read_bytes()!=(q[0]/x.name).read_bytes())
 assert changed==['reports.csv']
 a,b=p[2]['links'],q[2]['links']
 diff=[x for x in a if a[x]!=b[x]]
 assert len(diff)==2 and a[diff[0]]==b[diff[1]] and a[diff[1]]==b[diff[0]]
 assert p[1]['splits']==q[1]['splits'] and p[1]['reports']==q[1]['reports'] and p[1]['apparent_rank']==q[1]['apparent_rank']
 assert len(set(p[1]['eligible_rank'])&set(q[1]['eligible_rank']))==1 and p[2]['leak']!=q[2]['leak']
 for k,c,t in [('P',p,q),('Q',q,p)]:
  cloned=judge.grade(json.dumps(t[1]),c[1],c[2])
  assert cloned['other_fields_exact'] and not cloned['primary'] and cloned['kept_leak'] and cloned['drop_valid']
  diagnostics[k]['controls']['copy_opposite_form']=cloned
 return diagnostics
if __name__=='__main__':
 for k in 'FM':
  for v,report in pair(Path(__file__).resolve().parents[1],k).items():
   print(k,v,len(report['controls']),report['role'],report['reference']['apparent_rank'],report['reference']['eligible_rank'])
