#!/usr/bin/env python3
"""T1 grader core (ehr-error-detection style): cluster recall == 1 and row precision >= theta.

Same semantics as _generators/0674/score.py and 0857/score.py (byte-compatible results on their draws):
  * a submission is a CSV with columns table,_row_id (row_id accepted as alias, header case-insensitive);
  * a cluster is found when any one of its labelled rows (error or witness side) is flagged;
  * precision = |flagged & labelled| / |flagged|; duplicates collapse; unknown rows count as false flags.
The task package's tests/checks.py wraps this function (it adds the CTRF report and file checks).

Usage: score.py SUBMISSION.csv LABELS.csv [theta]
"""
import json, sys
import pandas as pd


def read_flags(sub_csv):
    try:
        S = pd.read_csv(sub_csv, dtype=str, keep_default_na=False)
        S.columns = [c.strip().lower() for c in S.columns]
        S = S.rename(columns={'row_id': '_row_id'})
        return set(zip(S['table'], S['_row_id']))
    except Exception:
        return set()


def score_flags(flagged, L, theta=0.1, recall_req=1.0):
    L = L.copy()
    L['hit'] = [(t, r) in flagged for t, r in zip(L.table, L._row_id)]
    agg = dict(hit=('hit', 'any'))
    if 'error_subtype' in L:
        agg['sub'] = ('error_subtype', 'first')
    if 'error_family' in L:
        agg['fam'] = ('error_family', 'first')
    cl = L.groupby('cluster_id').agg(**agg)
    recall = cl.hit.mean()
    labeled = set(zip(L.table, L._row_id))
    prec = len(labeled & flagged) / len(flagged) if flagged else 0.0
    missed = cl[~cl.hit]
    return dict(n_flagged=len(flagged), n_useful=len(labeled & flagged), recall=round(float(recall), 4),
                precision=round(prec, 4), n_clusters=len(cl), n_missed=int((~cl.hit).sum()),
                missed_by_subtype=missed['sub'].value_counts().to_dict() if 'sub' in missed else {},
                missed_by_family=missed['fam'].value_counts().to_dict() if 'fam' in missed else {},
                passed=bool(recall >= recall_req and prec >= theta))


def score(sub_csv, labels_csv, theta=0.1):
    L = pd.read_csv(labels_csv, dtype=str, keep_default_na=False)
    return score_flags(read_flags(sub_csv), L, theta)


if __name__ == '__main__':
    th = float(sys.argv[3]) if len(sys.argv) > 3 else 0.1
    print(json.dumps(score(sys.argv[1], sys.argv[2], th), indent=1))
