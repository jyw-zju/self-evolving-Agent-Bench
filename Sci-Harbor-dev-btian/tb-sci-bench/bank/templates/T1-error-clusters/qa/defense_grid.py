#!/usr/bin/env python3
"""T1 defense_grid: does the public draw re-link to the public source rows (修订十五)?

Attack (0674/0857 form): for every synthetic unit row, find the real row with the most equal fields; flag the
synthetic row when it differs from that best match (equal < threshold).  The attack is run against the
source half (the rows the synthesiser saw) and against the non-source half (never seen); a re-link gain
shows as higher precision / more exact matches on the source half.  Random flagging of the same number of
rows is the floor.

Usage: defense_grid.py --instance DIR --draw DRAW_DIR [--json OUT]
Adapter hook: defense_frame(real) -> (DataFrame of real units with public column names, unit column,
public table name, comparison columns).
"""
import argparse, json, os, sys
import numpy as np, pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'generator'))
import run as runner  # noqa: E402


def best_equal(S, R):
    """for each row of S (n x k codes) the max number of equal fields over the rows of R (m x k)."""
    out = np.zeros(len(S), int); arg = np.zeros(len(S), int)
    for i in range(0, len(S), 256):
        eq = (S[i:i + 256, None, :] == R[None, :, :]).sum(axis=2)
        out[i:i + 256] = eq.max(axis=1); arg[i:i + 256] = eq.argmax(axis=1)
    return out, arg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--instance', required=True); ap.add_argument('--draw', required=True); ap.add_argument('--json')
    a = ap.parse_args()
    spec, A = runner.load_instance(a.instance)
    real = A.load_real(spec)
    R, ucol, table, cols = A.defense_frame(real)
    meta = json.load(open(os.path.join(a.draw, 'truth', 'meta.json')))
    train = set(meta['train_units'])
    S = pd.read_csv(os.path.join(a.draw, 'public', f'{table}.csv'), dtype=str, keep_default_na=False)
    L = pd.read_csv(os.path.join(a.draw, 'truth', 'labels.csv'), dtype=str, keep_default_na=False)
    lab = set(L._row_id[L.table == table])
    R = R.astype(str)
    codes = {c: {v: i for i, v in enumerate(sorted(set(R[c]) | set(S[c])))} for c in cols}
    enc = lambda df: np.stack([df[c].map(codes[c]).values for c in cols], axis=1).astype(np.int32)
    Sx = enc(S)
    halves = {'source': R[R[ucol].isin(train)], 'nonsource': R[~R[ucol].isin(train)]}
    res = dict(table=table, n_cols=len(cols), n_syn=len(S), n_labeled_rows=len(lab),
               random_precision=round(len(lab) / len(S), 4))
    k = len(cols)
    for name, H in halves.items():
        be, _ = best_equal(Sx, enc(H))
        row = dict(n_ref=len(H), exact_matches=int((be == k).sum()), median_equal=float(np.median(be)))
        for thr in (k, k - 1, k - 2):
            fl = set(S._row_id[be < thr])
            row[f'flag_equal_lt_{thr}'] = dict(n=len(fl), precision=round(len(fl & lab) / len(fl), 4) if fl else None,
                                              labeled_found=len(fl & lab))
        res[name] = row
    s = json.dumps(res, indent=1)
    if a.json:
        open(a.json, 'w').write(s)
    print(s)


if __name__ == '__main__':
    main()
