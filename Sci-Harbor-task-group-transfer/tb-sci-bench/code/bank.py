#!/usr/bin/env python3
"""bank.py -- question bank v3 (template + material).  Design: docs/文献与数据起手利用率低的原因与题库优化建议-20261115.md §6, §10.

Locations (revision 23):
  templates   tb-sci-bench/bank/templates/<T>/          generic skeletons (in the skill, no case data)
  experience  <project>/experiments/bank-v3/<T>/        EXPERIENCE.md + experience_log.jsonl (case numbers live here)
  materials   <project>/experiments/bank-v3/materials/  registry.jsonl + <case>.json
  instances   $BANK_INSTANCES (default: <scratch>/tb-eval/bank-instances/)  private adapters, specs, seeds;
              never committed (generators and seeds go only to authorised reviewers)


Subcommands (doc 20261115 section 6.3):
  screen   <case...>                       read source metadata + table headers, score template fit,
                                           write materials/<case>.json and upsert materials/registry.jsonl
  match    --template T1 [-n 20]           list candidate materials by fit (excludes used, NC-ND, excluded)
  scaffold --template T1 --case C --slug S  create instances/<C>-<S>/ (spec.json, adapter.py, pack_draft/)
                                           and instances/<C>-<S>.json (the instance record)
  record   --instance <C>-<S> --stage S --outcome continue|stop|accepted --reason TEXT [--criterion ID]
                                           append the outcome to the instance record and to the template's
                                           experience_log.jsonl; unknown criteria go to the 'pending' list

Single-writer rule: every write is a whole-file rewrite of one material/instance file or an append of one
JSON line, so concurrent coordinators touching different cases do not collide (registry.jsonl upserts
take an flock).  The pilot stores JSON; section 8 of the design doc moves the same records to Parquet.
"""
import argparse, csv, datetime as dt, fcntl, glob, hashlib, io, json, os, re, shutil, sys

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
PROJECT = os.environ.get('BANK_PROJECT', os.path.dirname(SKILL))
EXP = os.path.join(PROJECT, 'experiments', 'bank-v3')
SRC_ROOT = os.environ.get('BANK_SOURCE_ROOT', os.path.join(PROJECT, 'local-studies', 'sources'))
MAT = os.path.join(EXP, 'materials')
INST = os.environ.get('BANK_INSTANCES', os.path.join(PROJECT, 'local-studies', 'bank-instances'))
TPL = os.path.join(SKILL, 'bank', 'templates')
TEMPLATES = {'T1': 'T1-error-clusters'}

BIN_RE = re.compile(r'^(<|>|>=|<=)?\s*\d+(\.\d+)?\s*(-\s*\d+(\.\d+)?)?$')
KEY_RE = re.compile(r'(^|_)(id|pid|patient|subject|participant|seqn|sample|site|record)(_|$)', re.I)
TIME_RE = re.compile(r'(day|date|time|_d$|days|year|month|visit|fu\d)', re.I)


def now():
    return dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


# ------------------------------------------------------------------------------------------- screen
def sniff_table(path, max_rows=200000):
    """Header, row count and per-column value profile of a CSV/TSV (streamed, read-only)."""
    delim = '\t' if path.endswith(('.tsv', '.txt')) else ','
    with open(path, newline='', encoding='utf-8-sig', errors='replace') as fh:
        r = csv.reader(fh, delimiter=delim)
        try:
            header = next(r)
        except StopIteration:
            return None
        vals = [dict() for _ in header]
        n = 0
        for row in r:
            n += 1
            if n <= max_rows:
                for i, v in enumerate(row[:len(header)]):
                    d = vals[i]
                    if len(d) <= 60:
                        d[v] = d.get(v, 0) + 1
    cols = []
    for h, d in zip(header, vals):
        nonmiss = {k: c for k, c in d.items() if k not in ('', 'NA', 'NaN', 'nan', 'NULL', '.')}
        nu = len(nonmiss)
        numeric = all(re.fullmatch(r'-?\d+(\.\d+)?([eE]-?\d+)?', k) for k in nonmiss) if nonmiss else False
        binned = (not numeric) and nu >= 2 and nu <= 12 and sum(bool(BIN_RE.match(k.replace(' ', ''))) for k in nonmiss) >= max(2, nu - 1) \
            and any(ch in ''.join(nonmiss) for ch in '<>-')
        kind = ('id' if KEY_RE.search(h) and nu > 60 else 'binned' if binned else
                'coded' if nu <= 12 else 'continuous' if numeric else 'text')
        cols.append(dict(name=h, kind=kind, n_unique_seen=nu if nu <= 60 else '>60',
                         missing=sum(c for k, c in d.items() if k in ('', 'NA', 'NaN', 'nan', 'NULL', '.'))))
    return dict(file=os.path.basename(path), rows=n, n_cols=len(header), columns=cols)


def license_of(src):
    lic = []
    for f in ('download_manifest.json', 'download_record.json'):
        p = os.path.join(src, f)
        if not os.path.exists(p):
            continue
        txt = open(p, encoding='utf-8', errors='replace').read()
        for m in re.finditer(r'"license"\s*:\s*"([^"]+)"', txt):
            lic.append(m.group(1))
    lic = sorted(set(lic))
    flat = ' '.join(lic).upper().replace('-', ' ')
    data_lic = [l for l in lic if 'spdx' in l.lower() or 'CC0' in l.upper()]
    ncnd = ('NC ND' in flat or 'NONCOMMERCIAL NODERIV' in flat.replace('-', ''))
    data_ok = any('CC0' in l.upper() or re.search(r'CC.?BY.?4', l.upper()) for l in data_lic)
    return dict(found=lic, data_license=data_lic, nc_nd=ncnd and not data_ok, redistribution_ok=data_ok or (bool(lic) and not ncnd))


def score_T1(tables, lic):
    """Section 7.1 heuristics; returns fit 0..10 with reasons.  These are priors only -- the S0 census
    (opened data, natural anomalies, domain rules) replaces them."""
    why, s = [], 0
    if lic['nc_nd']:
        return 0, ['NC-ND license: excluded (resynthesis + injection is adaptation)']
    tabs = [t for t in tables if t]
    if len(tabs) >= 2:
        s += 2; why.append(f'{len(tabs)} tables (+2)')
    else:
        why.append('single table (0)')
    names = [{c['name'].lower() for c in t['columns'] if c['kind'] == 'id' or KEY_RE.search(c['name'])} for t in tabs]
    shared = set.intersection(*names) if len(names) >= 2 else set()
    if shared:
        s += 2; why.append(f'cross-table key {sorted(shared)} (+2)')
    coded = sum(sum(c['kind'] == 'coded' for c in t['columns']) for t in tabs)
    cont = sum(sum(c['kind'] == 'continuous' for c in t['columns']) for t in tabs)
    timec = sum(sum(bool(TIME_RE.search(c['name'])) for c in t['columns']) for t in tabs)
    s += min(2, coded // 10); why.append(f'{coded} coded fields (+{min(2, coded // 10)})')
    s += min(1, cont // 5); why.append(f'{cont} continuous fields (+{min(1, cont // 5)})')
    if timec >= 4:
        s += 1; why.append(f'{timec} time/visit fields (+1)')
    units = max((t['rows'] for t in tabs), default=0)
    if units >= 1000:
        s += 1; why.append(f'max table rows {units} (+1)')
    binned = sorted({c['name'] for t in tabs for c in t['columns'] if c['kind'] == 'binned'})
    if binned:
        s -= 1; why.append(f'binned fields {binned} (-1: recompute families from continuous values unavailable)')
    if not lic['redistribution_ok']:
        s -= 2; why.append('license not confirmed for adaptation (-2)')
    return max(0, min(10, s)), why


def screen(cases):
    os.makedirs(MAT, exist_ok=True)
    for case in cases:
        src = os.path.join(SRC_ROOT, case)
        data = os.path.join(src, 'data_original')
        files = sorted(os.listdir(data)) if os.path.isdir(data) else []
        tables = []
        for f in files:
            p = os.path.join(data, f)
            if f.lower().endswith(('.csv', '.tsv')) and os.path.getsize(p) < 2 * 1024 ** 3:
                tables.append(sniff_table(p))
        man = {}
        mp = os.path.join(src, 'download_manifest.json')
        if os.path.exists(mp):
            m = json.load(open(mp, encoding='utf-8'))
            man = dict(title=m.get('title'), domain=m.get('domain'), baseline_task=m.get('baseline_task'),
                       paper=(m.get('main_paper') or {}).get('doi'))
        lic = license_of(src)
        fit1, why1 = score_T1(tables, lic)
        sums = {}
        sp = os.path.join(src, 'SHA256SUMS')
        if os.path.exists(sp):
            sums = dict(sha256sums_sha256=hashlib.sha256(open(sp, 'rb').read()).hexdigest())
        prev = {}
        mpath = os.path.join(MAT, f'{case}.json')
        if os.path.exists(mpath):
            prev = json.load(open(mpath))
        rec = dict(case=case, screened_at=now(), source=src, **man, license=lic,
                   files=[dict(name=f, bytes=os.path.getsize(os.path.join(data, f))) for f in files], **sums,
                   tables=tables, fit=dict(T1=dict(score=fit1, why=why1), T2=None, T3=None, T4=None),
                   opened=prev.get('opened', False), s0=prev.get('s0'), natural_anomalies=prev.get('natural_anomalies'),
                   defense_grid=prev.get('defense_grid'), used_by=prev.get('used_by', []), excluded=prev.get('excluded'))
        json.dump(rec, open(mpath, 'w'), indent=1, ensure_ascii=False)
        reg = dict(case=case, domain=rec.get('domain'), license=';'.join(lic['data_license'] or lic['found']),
                   nc_nd=lic['nc_nd'], data_kinds=sorted({os.path.splitext(f)[1].lstrip('.') for f in files}),
                   n_tables=len(tables), fit={'T1': fit1}, opened=rec['opened'], used_by=rec['used_by'],
                   excluded=rec['excluded'], updated=rec['screened_at'])
        upsert_registry(reg)
        print(json.dumps(dict(case=case, T1=fit1, why=why1), ensure_ascii=False))


def upsert_registry(reg):
    path = os.path.join(MAT, 'registry.jsonl')
    with open(path, 'a+') as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        lines = [json.loads(l) for l in fh if l.strip()]
        lines = [l for l in lines if l['case'] != reg['case']] + [reg]
        lines.sort(key=lambda l: l['case'])
        fh.seek(0); fh.truncate()
        for l in lines:
            fh.write(json.dumps(l, ensure_ascii=False) + '\n')
        fcntl.flock(fh, fcntl.LOCK_UN)


def update_material(case, **kw):
    path = os.path.join(MAT, f'{case}.json')
    rec = json.load(open(path))
    rec.update(kw)
    json.dump(rec, open(path, 'w'), indent=1, ensure_ascii=False)
    reg = [json.loads(l) for l in open(os.path.join(MAT, 'registry.jsonl')) if l.strip()]
    for r in reg:
        if r['case'] == case:
            for k in ('opened', 'used_by', 'excluded'):
                if k in kw:
                    r[k] = kw[k]
            r['updated'] = now()
            upsert_registry(r)


# ------------------------------------------------------------------------------------------- match
def match(template, n):
    reg = [json.loads(l) for l in open(os.path.join(MAT, 'registry.jsonl')) if l.strip()]
    rows = [r for r in reg if not r.get('nc_nd') and not r.get('excluded') and not r.get('used_by')
            and (r.get('fit') or {}).get(template) is not None]
    rows.sort(key=lambda r: -r['fit'][template])
    for r in rows[:n]:
        print(f"{r['case']}  {template}={r['fit'][template]:>2}  tables={r['n_tables']}  license={r['license'] or '?'}  domain={r.get('domain')}")


# ------------------------------------------------------------------------------------------- scaffold
def scaffold(template, case, slug):
    tdir = os.path.join(TPL, TEMPLATES[template])
    iid = f'{case}-{slug}'
    idir = os.path.join(INST, iid)
    if os.path.exists(idir):
        sys.exit(f'exists: {idir}')
    mat = json.load(open(os.path.join(MAT, f'{case}.json')))
    os.makedirs(idir)
    keys = sorted({c['name'] for t in mat['tables'] for c in t['columns'] if c['kind'] == 'id'})
    spec = json.load(open(os.path.join(tdir, 'spec.template.json')))
    spec.update(instance=iid, materials=[case], unit='pid',
                tables=[os.path.splitext(t['file'])[0] for t in mat['tables']],
                source={'dir': mat['source'], 'files': [t['file'] for t in mat['tables']], 'key_candidates': keys})
    json.dump(spec, open(os.path.join(idir, 'spec.json'), 'w'), indent=1)
    sk = open(os.path.join(tdir, 'generator', 'adapter_skeleton.py')).read()
    sk = sk.replace('{{CASE}}', case).replace('{{INSTANCE}}', iid).replace('{{SOURCE}}', mat['source'])
    open(os.path.join(idir, 'adapter.py'), 'w').write(sk)
    pd_ = os.path.join(idir, 'pack_draft')
    shutil.copytree(os.path.join(tdir, 'pack_skeleton'), pd_)
    rec = dict(instance=iid, template=template, template_dir=os.path.relpath(tdir, SKILL), materials=[case],
               created=now(), spec='instances/' + iid + '/spec.json', seed_sha256=None, pack=None,
               version=None, stage='S1-scaffold', outcomes=[])
    json.dump(rec, open(os.path.join(INST, iid + '.json'), 'w'), indent=1)
    used = mat.get('used_by') or []
    if iid not in used:
        update_material(case, used_by=used + [iid])
    print(f'scaffolded {idir}\n  fill: adapter.py (load_real, unit_frame, synthesise, build_tables, plugins, decoys), spec.json plan')


# ------------------------------------------------------------------------------------------- record
def criteria_ids(template):
    p = os.path.join(EXP, TEMPLATES[template], 'EXPERIENCE.md')
    return set(re.findall(r'\b([CSK]\d+[a-z]?)\b', open(p).read())) if os.path.exists(p) else set()


def record(iid, stage, outcome, reason, criterion=None, evidence=None):
    path = os.path.join(INST, iid + '.json')
    rec = json.load(open(path))
    ent = dict(at=now(), stage=stage, outcome=outcome, reason=reason, criterion=criterion, evidence=evidence)
    rec['outcomes'].append(ent); rec['stage'] = stage
    json.dump(rec, open(path, 'w'), indent=1, ensure_ascii=False)
    tdir = os.path.join(EXP, TEMPLATES[rec['template']]); os.makedirs(tdir, exist_ok=True)
    known = criteria_ids(rec['template'])
    ent2 = dict(ent, instance=iid, classified=bool(criterion and criterion in known))
    with open(os.path.join(tdir, 'experience_log.jsonl'), 'a') as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.write(json.dumps(ent2, ensure_ascii=False) + '\n')
        fcntl.flock(fh, fcntl.LOCK_UN)
    print(json.dumps(ent2, ensure_ascii=False))
    if outcome == 'stop' and not ent2['classified']:
        print('PENDING: stop reason not mapped to a stop criterion of EXPERIENCE.md -> dispatcher decides (new criterion or one-off)')


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest='cmd', required=True)
    a = sp.add_parser('screen'); a.add_argument('cases', nargs='+')
    a = sp.add_parser('match'); a.add_argument('--template', default='T1'); a.add_argument('-n', type=int, default=20)
    a = sp.add_parser('scaffold'); a.add_argument('--template', default='T1'); a.add_argument('--case', required=True); a.add_argument('--slug', required=True)
    a = sp.add_parser('record'); a.add_argument('--instance', required=True); a.add_argument('--stage', required=True)
    a.add_argument('--outcome', required=True, choices=['continue', 'stop', 'accepted', 'withdrawn'])
    a.add_argument('--reason', required=True); a.add_argument('--criterion'); a.add_argument('--evidence')
    a = ap.parse_args()
    if a.cmd == 'screen':
        screen(a.cases)
    elif a.cmd == 'match':
        match(a.template, a.n)
    elif a.cmd == 'scaffold':
        scaffold(a.template, a.case, a.slug)
    else:
        record(a.instance, a.stage, a.outcome, a.reason, a.criterion, a.evidence)


if __name__ == '__main__':
    main()
