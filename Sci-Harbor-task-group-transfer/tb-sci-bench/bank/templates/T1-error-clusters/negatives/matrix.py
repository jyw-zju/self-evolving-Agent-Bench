#!/usr/bin/env python3
"""T1 negative matrix: shortcut submissions built from the draw itself, scored with the template grader.

Usage: matrix.py --draw DRAW_DIR --tables t1,t2 --unit-cols t1:ID_patient,t2:ID_Patient --theta 0.4
                 [--decoy-units 12,55,...] [--json OUT] [--fixtures DIR]

Cases (expected outcome in brackets; 'observe' = recorded, the coordinator decides):
  oracle                  every labelled row                                        [pass]
  nop                     empty submission                                          [fail]
  flag_all                every row of every table (整表全标)                        [fail]
  flag_table:<t>          oracle + every row of table t                              [observe]
  unit_all                every row of every unit that owns a labelled row (整样本全标)[fail -> else theta does not block unit-level flagging]
  opposite_only:<cluster> other clusters' error rows + only this cluster's witness rows (只交对侧行, D-366) [pass]
  leave_one_out:<cluster> oracle minus one cluster (删除型 single fault)               [fail]
  deletion:<cluster>      clusters whose error row was deleted must keep >= 1 public row [check]
  decoys                  oracle + every row of the decoy units (诱饵)                 [observe]
  random_k                3x oracle size drawn at random, 20 repeats                  [fail]
"""
import argparse, json, os, random, sys
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'grader'))
from score import score_flags  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--draw', required=True); ap.add_argument('--tables', required=True)
    ap.add_argument('--unit-cols', required=True); ap.add_argument('--theta', type=float, required=True)
    ap.add_argument('--decoy-units', default=''); ap.add_argument('--json'); ap.add_argument('--fixtures')
    a = ap.parse_args()
    tables = a.tables.split(','); ucol = dict(x.split(':') for x in a.unit_cols.split(','))
    pub = {t: pd.read_csv(os.path.join(a.draw, 'public', f'{t}.csv'), dtype=str, keep_default_na=False) for t in tables}
    L = pd.read_csv(os.path.join(a.draw, 'truth', 'labels.csv'), dtype=str, keep_default_na=False)
    if 'role' not in L:
        L['role'] = ['witness' if f == 'witness' else 'error' for f in L.field]
    th = a.theta
    allrows = {t: set(zip([t] * len(df), df._row_id)) for t, df in pub.items()}
    unit_of = {(t, r): u for t, df in pub.items() for r, u in zip(df._row_id, df[ucol[t]])}
    rows_of_unit = {}
    for k, u in unit_of.items():
        rows_of_unit.setdefault(u, set()).add(k)
    oracle = set(zip(L.table, L._row_id))
    cases = []

    def add(name, flags, expect):
        r = score_flags(flags, L, th)
        ok = None if expect == 'observe' else (r['passed'] == (expect == 'pass'))
        cases.append(dict(case=name, expect=expect, passed=r['passed'], recall=r['recall'], precision=r['precision'],
                          n_flagged=r['n_flagged'], as_expected=ok))
        if a.fixtures:
            os.makedirs(a.fixtures, exist_ok=True)
            pd.DataFrame(sorted(flags), columns=['table', '_row_id']).to_csv(os.path.join(a.fixtures, name.replace(':', '__') + '.csv'), index=False)

    add('oracle', oracle, 'pass')
    add('nop', set(), 'fail')
    add('flag_all', set().union(*allrows.values()), 'fail')
    for t in tables:
        add(f'flag_table:{t}', oracle | allrows[t], 'observe')
    units = {unit_of[k] for k in oracle if k in unit_of}
    add('unit_all', set().union(*(rows_of_unit[u] for u in units)), 'fail')
    err = {c: set(zip(g.table, g._row_id)) for c, g in L[L.role == 'error'].groupby('cluster_id')}
    wit = {c: set(zip(g.table, g._row_id)) for c, g in L[L.role == 'witness'].groupby('cluster_id')}
    for c in sorted(set(L.cluster_id)):
        base = set().union(*(err.get(k) or wit.get(k, set()) for k in set(L.cluster_id) if k != c))
        if c in wit and c in err:
            add(f'opposite_only:{c}', base | wit[c], 'pass')
        add(f'leave_one_out:{c}', oracle - err.get(c, set()) - wit.get(c, set()), 'fail')
        if c not in err:
            cases.append(dict(case=f'deletion:{c}', expect='check', passed=None, recall=None, precision=None,
                              n_flagged=len(wit.get(c, ())), as_expected=bool(wit.get(c))))
    if a.decoy_units:
        du = [u for u in a.decoy_units.split(',') if u in rows_of_unit]
        add('decoys', oracle | set().union(*(rows_of_unit[u] for u in du)), 'observe')
    rnd = random.Random(0); pool = sorted(set().union(*allrows.values()))
    rr = [score_flags(set(rnd.sample(pool, 3 * len(oracle))), L, th) for _ in range(20)]
    cases.append(dict(case='random_3x', expect='fail', passed=any(r['passed'] for r in rr),
                      recall=max(r['recall'] for r in rr), precision=max(r['precision'] for r in rr),
                      n_flagged=3 * len(oracle), as_expected=not any(r['passed'] for r in rr)))
    summ = dict(n=len(cases), unexpected=[c for c in cases if c['as_expected'] is False],
                observe=[c for c in cases if c['expect'] == 'observe'],
                unit_all=[c for c in cases if c['case'] == 'unit_all'][0],
                opposite_only=sum(c['case'].startswith('opposite_only') for c in cases),
                leave_one_out=sum(c['case'].startswith('leave_one_out') for c in cases))
    out = dict(summary=summ, cases=cases)
    if a.json:
        json.dump(out, open(a.json, 'w'), indent=1)
    print(json.dumps(summ, indent=1))


if __name__ == '__main__':
    main()
