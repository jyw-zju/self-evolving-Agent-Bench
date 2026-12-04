#!/usr/bin/env python3
"""T1 QA: clean census (D-372/D-377), reference-rule recall, unlabeled counterpart probes (D-373), D-366 check.

Usage:
  census.py --instance DIR --draw DRAW_DIR [--theta 0.4] [--json OUT]
DRAW_DIR is a run.py output made with --emit-clean (DRAW/clean/, DRAW/public/, DRAW/truth/labels.csv).

Reports
  clean     every plugin.detect + adapter.domain_reference_checks on the pre-injection tables -> hits must be 0
  rules     per plugin on the public draw: clusters of that plugin hit (recall), unlabeled hits
  union     union of all reference rules as one submission: recall, precision, passed at theta
  probes    for every cluster, plugin.counterpart(public, error rows) -> rows that by the public rule are the
            other side; each must already be a row of that cluster (else: unlabeled counterpart, fix labels)
            and 'all other clusters' error rows + this cluster's counterpart rows only' is scored (must pass recall)
  natural   domain_reference_checks on the public draw: hits outside labels are natural/decoy anomalies
"""
import argparse, json, os, sys
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'generator'))
sys.path.insert(0, os.path.join(HERE, '..', 'grader'))
import run as runner  # noqa: E402
from score import score_flags  # noqa: E402


def load_dir(d, tables):
    return {t: pd.read_csv(os.path.join(d, f'{t}.csv'), dtype={'_row_id': str}, na_values=['NA']) for t in tables}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--instance', required=True); ap.add_argument('--draw', required=True)
    ap.add_argument('--theta', type=float, default=0.1); ap.add_argument('--json')
    a = ap.parse_args()
    spec, A = runner.load_instance(a.instance)
    tables = spec['tables']; plan = spec['plan']
    L = pd.read_csv(os.path.join(a.draw, 'truth', 'labels.csv'), dtype=str, keep_default_na=False)
    if 'role' not in L:
        L['role'] = ['witness' if f == 'witness' else 'error' for f in L.field]
    pub = load_dir(os.path.join(a.draw, 'public'), tables)
    rep = dict(instance=spec['instance'], draw=a.draw)

    # ---- clean census
    cdir = os.path.join(a.draw, 'clean')
    if os.path.isdir(cdir):
        clean = load_dir(cdir, tables)
        rep['clean'] = {n: len(A.REG[n].detect(clean)) for n in plan if plan[n] and A.REG[n].detect}
        if hasattr(A, 'domain_reference_checks'):
            rep['clean_domain'] = {k: len(v) for k, v in A.domain_reference_checks(clean).items()}
        rep['clean_ok'] = all(v == 0 for v in rep['clean'].values()) and all(v == 0 for v in rep.get('clean_domain', {}).values())

    # ---- reference rules on the public draw
    labeled = set(zip(L.table, L._row_id))
    cl_of = L.groupby(['table', '_row_id']).cluster_id.apply(set).to_dict()
    union = set(); rules = {}
    for n, k in plan.items():
        if not k or A.REG[n].detect is None:
            continue
        hit = A.REG[n].detect(pub); union |= hit
        mine = set(L.cluster_id[L.error_subtype == n])
        found = {c for r in hit & labeled for c in cl_of[r]} & mine
        rules[n] = dict(clusters=len(mine), found=len(found), unlabeled_hits=len(hit - labeled))
    rep['rules'] = rules
    rep['union'] = score_flags(union, L, a.theta)
    rep['union_unlabeled'] = sorted(map(list, union - labeled))[:20]
    rep['missing_detectors'] = [n for n, k in plan.items() if k and A.REG[n].detect is None]

    # ---- counterpart probes (D-373) and two-sided check (D-366)
    err_rows = L[L.role == 'error']
    base = {}
    for c, g in err_rows.groupby('cluster_id'):
        base[c] = set(zip(g.table, g._row_id))
    for c, g in L.groupby('cluster_id'):          # deletion clusters keep only witness rows
        if c not in base:
            base[c] = set(zip(g.table, g._row_id))
    probes = []; bad = []
    for c, g in L.groupby('cluster_id'):
        n = g.error_subtype.iloc[0]
        cp = A.REG[n].counterpart if n in A.REG.items else None
        if cp is None:
            continue
        rows = base[c]
        cand = cp(pub, rows)
        mine = set(zip(g.table, g._row_id))
        miss = cand - mine
        flags = set().union(*(v for k, v in base.items() if k != c)) | cand
        res = score_flags(flags, L, a.theta) if cand else None
        probes.append(dict(cluster=c, subtype=n, candidates=len(cand), unlabeled=len(miss),
                           opposite_only_recall=res['recall'] if res else None))
        if miss or (res and res['recall'] < 1):
            bad.append(dict(cluster=c, subtype=n, unlabeled=sorted(map(list, miss))[:5],
                            recall=res['recall'] if res else None))
    rep['probes'] = dict(n_clusters_probed=len(probes), n_candidates=sum(p['candidates'] for p in probes),
                         failures=bad)
    if hasattr(A, 'domain_reference_checks'):
        nat = A.domain_reference_checks(pub)
        rep['natural'] = {k: dict(hits=len(v), unlabeled=len(v - labeled)) for k, v in nat.items()}
    s = json.dumps(rep, indent=1, default=str)
    if a.json:
        open(a.json, 'w').write(s)
    print(s)


if __name__ == '__main__':
    main()
