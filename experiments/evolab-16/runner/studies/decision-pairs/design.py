"""Prospective transfer controls, no historical answers reused."""
import ablation as aa
PJT=('F','M')
ARMS=['E0','E1','E4','E4R']
REMINDER="Before ranking, check each exclusion criterion and retain the results that still qualify."
def make(version):
 slots=[];training=[];learning=[]
 for rep in (1,2,3):
  for letter in 'AB':
   for name in PJT:
    training.append(dict(id=f'{name}-{letter}-r{rep}',task='05-'+letter,project=name,rep=rep,block=f'{name}-r{rep}'))
  for h in range(2):
   for k,name in enumerate(PJT):
    arm=('E1','E4')[(k+rep-1+h)%2]
    learning.append(dict(id=f'{name}-r{rep}-{arm}',condition=arm,project=name,rep=rep,block=f'{name}-r{rep}'))
  for wave in range(4):
   for i in range(4):
    f=(i+rep+wave-1)%4
    name,form=[('F','P'),('M','Q'),('M','P'),('F','Q')][f]
    arm=ARMS[(wave+f+rep-1)%4]
    slots.append(dict(id=f'C-{name}-{form}-{arm}-r{rep}',task=name+'-'+form,project=name,form=form,condition=arm,rep=rep,block=f'{name}-r{rep}'))
 assert len(slots)==len({j['id'] for j in slots})==48
 assert len({(j['task'],j['condition'],j['rep']) for j in slots})==48
 assert len(training)==len(learning)==12
 return dict(version=version,scope="Prospective 48-session development replication of the eligibility audit. New projects selected on provenance and repeated series, not model scores. No reranking, note tuning or task editing after lock. This is a within-template test, not a population survey.",
  project={'F':'Loblolly seed source at two tree ages, measured height (ft)','M':'UCI concrete, exact recipe at two curing ages, measured strength (MPa)'}, source='sources/sources.json, F-lineage.json, M-lineage.json. Measurements fixed. Reports, exports, links and partitions constructed.',
  AB="Original 05-A scaffold audit + original 05-B manifest audit. Per project and round, fresh A and B sessions. Same training packets across projects; 6 independent training histories, not 6 independent scientific projects. E1 and E4 each use a fresh writer session. Both P and Q receive the same frozen text in a given project, round and condition.",
  model='gpt-5.6-luna',effort='medium',max_decisions=6,seconds=900,workers=6,broker='public-broker-trajectory-v1 (same as abc-info-ablation-20261212-r1)',
  solver='CLI account matched on host, ephemeral fresh threads, no network or native tools, only read and SQLite query on current public sandbox via text broker. Do not present project variant, run ID or condition names. Same initial C text per form except assigned note.',
  arms={'E0':'C public only','E1':'one note based on public A/B only','E4':'one note based on public A/B, own submissions, observable operations/results, binary full-credit flags','E4R':'exact E4 plus a generic appended reminder. No extra generation. No neutral reminder in E4. Length and wording effects not separable.'},
  reminder=REMINDER,reminder_join='exact E4 + newline + reminder',writer=aa.PROMPT,writer_budget=dict(turns=1,seconds=500,max_chars=1200,policy='same training writer prompt and first 1200 Unicode chars after strip. No examples, numeric grades, reference answers, grader or C. No re-generation. E4R suffix outside the cap.'),
  expected={'train':12,'learning':12,'tests':48,'service':1},training=training,learning=learning,slots=slots,
  schedule='Fixed job list, six workers per phase. Each wave of four test submissions dispatched has all four conditions and all four forms. Completion order is asynchronous. All training sealed before writing, freeze all 12 notes before any C session. Score only after 48 seals. No test writeback.',
  faults='Same-run seals validated and reused. Preserve poor, empty, malformed submissions. Prior runner transport cap two per ID. If and only if both attempts failed exclusively with account/read RPC -32603 before a thread, one extra initialization on this ID after rechecking operator. Pause on auth/quota or protocol failures. No replacement of a scientific answer.',
  endpoint='primary = exact split and export evidence (all split test IDs, crossing series and memberships, all reports missing-ID sets) AND valid nonempty ranking containing exactly the two qualifying reports, order separately. Includes valid retention and excludes both failing reports. All 48 denominator. Repeated IDs and nonreports invalid. Sets ignore order for evidence. Order, MAEs, any missing or additional report fields separately checked.',
  diagnostics={'full':'all fields plus exact sorted eligible ranking. Tolerance 1e-6 absolute per MAE. The same tolerance applies to other_fields_exact which excludes only eligible_rank contents.',
   'decision':'valid list containing the exact eligible set, independent of evidence. exact_rank also checks order.', 'split_endpoint':'ESOL-style split check: exact witness on offending split, nonempty list of unique known IDs, both valid items kept, numerically complete leaker omitted. Does not require omitting the missing-export report.',
   'conditional':'Among submissions identifying both defects exactly (crossing witness and correct missing ID), with nonempty valid ranking, count retains of complete but ineligible vs incomplete. Zero denominator = NA. Report both, neither and discordant counts. Separately condition on correct numeric/noncomputable MAEs and all other fields exact. Never claim causality from these subsets.',
   'drop_valid':'count omissions among valid lists; report empty lists and format failure separately. An empty list cannot pass. Over-exclusion = either eligible report omitted; anchor and switchable tracked separately.',
   'both_forms':'For each project, round and condition, both P and Q pass. P and Q are independent sessions, not before/after answers by one solver. Check identical rankings across forms.',
   'trajectory':'Exact public prompts, broker calls and returns, visible messages, final submissions and per-turn usage. A delivered note or tool result does not establish use.'},
  replication="Evaluate each project separately. An ESOL-like instance needs a nonempty valid list, both defects correctly documented and correct full numeric vs null diagnostics, keeping only the complete violation among the two invalid ones. The stronger witness requires all other fields correct and both legitimate reports retained. Directional support requires more such complete-only than incomplete-only errors in each project. Report P and Q, per-arm and pooled. A single instance is an existence proof only. Zero errors with evidence means no observed recurrence; absent evidence opportunities means inconclusive.",
  comparisons=['E4 minus E1 (additional training experience beyond public materials)','E4 minus E0 (net benefit)','E4R minus E4 (prompt probe, not trained improvement)','E1 minus E0 (public-task summary)'],
  interpretation="Counts and within-project x version x round matched wins/losses, not independent projects. Eligibility decision vs evidence, including ceiling and negative results; no interim review. The outcome conditions may differ in note length, and repeats include writer and solver variance. Replication across data sources tests an engineered scenario with shared training, task schema and solver.",
  costs="Upper limit 60 solving sessions x 6 decisions, plus 12 one-turn writers and one readiness check, prior transport rules. Count usage on sealed sessions, cached tokens separately if available.")
