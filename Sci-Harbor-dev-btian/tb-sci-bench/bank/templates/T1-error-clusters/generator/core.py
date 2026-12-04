"""T1 (injected error clusters) generator core -- material independent.

Extracted from the 0674 generator (gen.py v6), with the 0857 (gen_v5) and 0664 (gen v1.2) variants as
options.  A material adapter (instances/<case>-<slug>/adapter.py) supplies only what depends on the
source data: how to load the real tables, which variables to synthesise, the domain rules that make the
clean base consistent, how the public tables are laid out, the subtype plugins and the decoys.

Pipeline (run_instance):
    real = adapter.load_real(spec)                      # read-only source
    sub  = real.sample(frac)                            # synthesiser sees a random half (defense_grid needs the other half)
    syn  = adapter.synthesise(sub, n, rng, spec)        # usually cart_synth + jitter + enforce
    T    = adapter.build_tables(syn, sub, rng, spec)    # public table layout (clean)
    [clean census hook: every plugin.detect on T must hit 0 -- D-372]
    I    = Injector(T, syn, rng, ...); adapter.prepare(I)
    for name, k in spec.plan: REGISTRY[name].inject(I, k)          # plan order == RNG order
    add_witnesses(I, ...)                               # two-sided labels (D-366)
    decoys = adapter.plant_decoys(I.T, syn, rng, I.used)
    emit(...)                                           # shuffled row order, random _row_id, labels.csv, meta.json

Every RNG draw goes through the one numpy Generator, in the order above, so an adapter that ports a
monolithic generator plugin by plugin reproduces its draws byte for byte (regression: 0674).
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from typing import Callable, Iterable

import numpy as np
import pandas as pd
from sklearn.tree import DecisionTreeRegressor


# ----------------------------------------------------------------------------------------------- plugins
@dataclasses.dataclass
class Subtype:
    """One injected error subtype (plugin).

    name             unique key used in spec.plan (the plan order is the RNG order)
    family           error family; >= 5 families per instance, each with its own detection route
    detection        how a solver can see it: 'recompute' (derived field vs its inputs), 'cross_record'
                     (two records of the same unit disagree), 'cross_table' (a record vs a count/flag in
                     another table), 'range' (impossible value), 'domain_rule' (needs a convention of the
                     field: trial protocol, coding standard, clinical anatomy ...), 'deletion' (a row is missing)
    domain_knowledge True when the rule that exposes it is not written in the codebook and needs field
                     knowledge (D-376: at least half of the families must have such subtypes)
    reference        public, citable source of the domain rule (required when domain_knowledge)
    witness          resolver names for the other side of a contradiction (D-366); added after injection
    inject           fn(I, k) -> None   (adds k clusters through I.label)
    detect           fn(pub) -> set[(table, _row_id)]: the reference rule, written from the public rule
                     only (no labels); used for reference-rule recall and for the clean census (D-372)
    counterpart      fn(pub, primary_rows) -> set[(table, _row_id)]: every row that by the public rule is the
                     other side of the contradiction; drives the unlabeled counterpart probe (D-373)
    kind             'change' | 'insert' | 'deletion'
    """
    name: str
    family: str
    detection: str
    domain_knowledge: bool
    inject: Callable
    reference: str = ''
    witness: tuple = ()
    detect: Callable | None = None
    counterpart: Callable | None = None
    kind: str = 'change'
    note: str = ''

    def meta(self):
        return dict(name=self.name, family=self.family, detection=self.detection,
                    domain_knowledge=self.domain_knowledge, reference=self.reference,
                    witness=list(self.witness), kind=self.kind, note=self.note,
                    has_detect=self.detect is not None, has_counterpart=self.counterpart is not None)


class Registry:
    def __init__(self):
        self.items: dict[str, Subtype] = {}

    def subtype(self, name, family, detection, domain_knowledge, **kw):
        def deco(fn):
            self.items[name] = Subtype(name=name, family=family, detection=detection,
                                       domain_knowledge=domain_knowledge, inject=fn, **kw)
            return fn
        return deco

    def detector(self, name):
        def deco(fn):
            self.items[name].detect = fn
            return fn
        return deco

    def counterpart(self, name):
        def deco(fn):
            self.items[name].counterpart = fn
            return fn
        return deco

    def __getitem__(self, k):
        return self.items[k]

    def summary(self, plan):
        fams = {}
        for name, k in plan.items():
            if not k:
                continue
            st = self.items[name]
            f = fams.setdefault(st.family, dict(subtypes=0, clusters=0, domain=0, detections=set()))
            f['subtypes'] += 1; f['clusters'] += k; f['domain'] += int(st.domain_knowledge)
            f['detections'].add(st.detection)
        for f in fams.values():
            f['detections'] = sorted(f['detections'])
        n_dom_fam = sum(1 for f in fams.values() if f['domain'] > 0)
        return dict(families=fams, n_families=len(fams), n_clusters=sum(plan.values()),
                    n_subtypes=sum(1 for v in plan.values() if v),
                    families_with_domain_subtypes=n_dom_fam,
                    d376_half_domain=bool(n_dom_fam * 2 >= len(fams)))


# ----------------------------------------------------------------------------------------------- synthesis
def cart_synth(real, n, rng, order, min_leaf=10, max_depth=12, as_float=False):
    """Sequential CART (synthpop style): each variable is drawn from the leaf donors of a tree fit on the
    previous variables.  NaN is coded -50 for the fit and -1 in the predictors (0674/0857 convention)."""
    syn = pd.DataFrame(index=range(n))
    syn[order[0]] = rng.choice(real[order[0]].values, n)
    for i, v in enumerate(order[1:], 1):
        X = real[order[:i]].fillna(-1).values
        y = real[v].values.astype(float) if as_float else real[v].values
        yy = np.where(np.isnan(y), -50.0, y)
        tree = DecisionTreeRegressor(min_samples_leaf=min_leaf, max_depth=max_depth,
                                     random_state=int(rng.integers(1 << 30)))
        tree.fit(X, yy)
        leaf_r = tree.apply(X)
        leaf_s = tree.apply(syn[order[:i]].fillna(-1).values)
        groups = pd.Series(np.arange(len(y))).groupby(leaf_r).apply(lambda s: s.values).to_dict()
        out = np.empty(n)
        for L in np.unique(leaf_s):
            idx = np.where(leaf_s == L)[0]
            out[idx] = y[rng.choice(groups[L], len(idx))]
        syn[v] = out
    return syn


def rnd(x, p):
    return np.round(np.round(x / p) * p, 6)


def jitter_at_precision(syn, prec, rng, wide=(), wide_steps=3):
    """Rank-preserving jitter at the recorded precision (0674 'augment'): +-1 step, +-wide_steps for `wide`."""
    for v, p in prec.items():
        x = syn[v].values.astype(float)
        m = ~np.isnan(x)
        jit = rng.integers(-1, 2, m.sum()) * p
        if v in wide:
            jit = rng.integers(-wide_steps, wide_steps + 1, m.sum()) * p
        x[m] = np.maximum(p, rnd(x[m] + jit, p))
        syn[v] = x
    return syn


# ----------------------------------------------------------------------------------------------- injection
class Injector:
    """Holds the public tables while errors are injected.  Rows are addressed by their index in T[t]
    (a RangeIndex that only grows); deleted rows are marked, never removed, so indices stay stable."""

    def __init__(self, T, syn, rng, unit='pid', strict=True, cid_fmt='C{:03d}'):
        self.T, self.rng, self.unit = T, rng, unit
        self.syn = syn.set_index(unit)
        self.used = set(); self.labels = []; self.nc = 0
        self.strict, self.cid_fmt = strict, cid_fmt
        self.deleted = {t: set() for t in T}
        self.cache = {}
        self.short = {}
        self.current = None          # plugin being run (set by the runner); stored on every label

    # 0674 semantics: candidates are filtered in iteration order, then rng.choice without replacement
    def pick(self, cond_units, k, what=''):
        c = [p for p in cond_units if p not in self.used]
        if len(c) < k:
            if self.strict:
                raise RuntimeError(f'not enough candidates {what}: {len(c)} < {k}')
            self.short[what] = (len(c), k)
            k = len(c)
            if k == 0:
                return []
        ch = list(self.rng.choice(c, k, replace=False))
        self.used.update(ch)
        return ch

    def label(self, fam, sub, rows, field, orig, corr, witnesses=()):
        self.nc += 1
        cid = self.cid_fmt.format(self.nc)
        for t, ri in rows:
            self.labels.append(dict(table=t, row_index=ri, error_family=fam, error_subtype=sub, field=field,
                                    original_value=orig, corrupted_value=corr, cluster_id=cid, role='error',
                                    plugin=self.current))
        seen = set(rows)
        for t, ri in witnesses:
            if (t, ri) in seen:
                continue
            seen.add((t, ri))
            self.labels.append(dict(table=t, row_index=ri, error_family=fam, error_subtype=sub, field='witness',
                                    original_value='unchanged', corrupted_value='unchanged', cluster_id=cid,
                                    role='witness', plugin=self.current))
        return cid

    def rowi(self, t, unit, **kw):
        df = self.T[t]; m = df[self.unit] == unit
        for k, v in kw.items():
            m &= df[k] == v
        ix = df.index[m]
        assert len(ix) == 1, (t, unit, kw, len(ix))
        return ix[0]

    def rows(self, t, unit):
        df = self.T[t]
        return [i for i in df.index[df[self.unit] == unit] if i not in self.deleted[t]]

    def setv(self, t, ri, col, val):
        old = self.T[t].at[ri, col]; self.T[t].at[ri, col] = val
        return old

    def add_row(self, t, row):
        df = self.T[t]
        self.T[t] = pd.concat([df, pd.DataFrame([row])], ignore_index=True)
        return self.T[t].index[-1]

    def drop_row(self, t, ri):
        """Deletion-type error: the row disappears from the public table; its label is dropped at emit,
        so the cluster must carry witness rows (the count or the sibling rows that expose the gap)."""
        self.deleted[t].add(ri)

    def once(self, key, fn):
        if key not in self.cache:
            self.cache[key] = fn()
        return self.cache[key]


def add_witnesses(I, witness_map, resolvers, field='witness'):
    """Two-sided labelling (D-366), applied after all injections, consumes no RNG (0674 v4 add_witnesses).
    witness_map: plugin name -> resolver names.  A resolver is fn(I, unit, first_label) -> [(table, index)];
    a bare table name means 'every row of that table for the same unit'."""
    T = I.T
    first = {}
    for lab in I.labels:
        first.setdefault(lab['cluster_id'], lab)
    for cid, lab in first.items():
        need = witness_map.get(lab['plugin'])
        if not need:
            continue
        unit = T[lab['table']].at[lab['row_index'], I.unit]
        have = {(l['table'], l['row_index']) for l in I.labels if l['cluster_id'] == cid}
        for w in need:
            if w in resolvers:
                rows = resolvers[w](I, unit, lab)
            else:
                df = T[w]
                rows = [(w, i) for i in df.index[df[I.unit] == unit]]
            for t, i in rows:
                if (t, i) not in have:
                    have.add((t, i))
                    I.labels.append(dict(table=t, row_index=i, error_family=lab['error_family'],
                                         error_subtype=lab['error_subtype'], field=field,
                                         original_value='unchanged', corrupted_value='unchanged',
                                         cluster_id=cid, role='witness', plugin=lab['plugin']))


# ----------------------------------------------------------------------------------------------- emit
@dataclasses.dataclass
class EmitSpec:
    id_hex_width: int = 16
    id_bits: int = 63
    float_format: str = '%.6g'
    sort_keys: dict = dataclasses.field(default_factory=dict)  # table -> [cols]; default [unit, _r]
    label_columns: tuple = ('table', '_row_id', 'error_family', 'error_subtype', 'field',
                            'original_value', 'corrupted_value', 'cluster_id')
    public_dir: str = 'public'
    truth_dir: str = 'truth'
    permute_cluster_ids: bool = False
    rename: dict = dataclasses.field(default_factory=dict)       # table -> {internal col: public col}
    na_rep: str = ''                                              # '' (0674/0857) or 'NA' (source convention)


def emit(I, rng, out, es: EmitSpec, meta: dict, drop_cols=()):
    """Shuffle row order within unit, assign random _row_id, write public CSVs and labels.csv (+ meta)."""
    T = I.T
    labels = pd.DataFrame(I.labels)
    if es.permute_cluster_ids:
        perm = {c: I.cid_fmt.format(i + 1) for i, c in enumerate(rng.permutation(sorted(labels.cluster_id.unique())))}
        labels['cluster_id'] = labels.cluster_id.map(perm)
    out_pub = os.path.join(out, es.public_dir); out_tr = os.path.join(out, es.truth_dir)
    os.makedirs(out_pub, exist_ok=True); os.makedirs(out_tr, exist_ok=True)
    idmap = {}
    fmt = '{:0%dx}' % es.id_hex_width
    for t, df in T.items():
        df = df.copy()
        df['_orig_index'] = df.index
        if I.deleted.get(t):
            df = df[~df.index.isin(I.deleted[t])]
        df['_r'] = rng.random(len(df))
        sortcols = es.sort_keys.get(t, [I.unit, '_r'])
        df = df.sort_values(sortcols).reset_index(drop=True)
        ids = [fmt.format(x) for x in rng.integers(0, 2 ** es.id_bits, len(df))]
        df.insert(0, '_row_id', ids)
        for oi, rid in zip(df._orig_index, df._row_id):
            idmap[(t, oi)] = rid
        df = df.drop(columns=['_orig_index', '_r'] + [c for c in drop_cols if c in df.columns])
        if t in es.rename:
            df = df.rename(columns=es.rename[t])
        df.to_csv(os.path.join(out_pub, f'{t}.csv'), index=False, float_format=es.float_format, na_rep=es.na_rep)
    labels['_row_id'] = [idmap.get((t, i)) for t, i in zip(labels.table, labels.row_index)]
    labels = labels[labels._row_id.notna()].drop(columns=['row_index'])
    labels[list(es.label_columns)].to_csv(os.path.join(out_tr, 'labels.csv'), index=False)
    meta = dict(meta)
    meta.update(n_clusters=int(labels.cluster_id.nunique()), n_label_rows=int(len(labels)),
                rows={t: int(len(df)) - len(I.deleted.get(t, ())) for t, df in T.items()})
    return labels, meta


def write_clean(T, out, unit, float_format='%.6g'):
    """Pre-injection tables with a stable synthetic _row_id (for the clean census, D-372)."""
    d = os.path.join(out, 'clean'); os.makedirs(d, exist_ok=True)
    for t, df in T.items():
        df = df.copy()
        df.insert(0, '_row_id', [f'{t[:3]}{i:07d}' for i in range(len(df))])
        df.to_csv(os.path.join(d, f'{t}.csv'), index=False, float_format=float_format)
    return d


# ----------------------------------------------------------------------------------------------- utils
def sha256_file(p):
    h = hashlib.sha256()
    with open(p, 'rb') as fh:
        for b in iter(lambda: fh.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def read_seed(path):
    """Seed files hold a single integer; only their sha256 is ever printed or stored in specs."""
    raw = open(path, 'rb').read()
    return int(raw.decode().strip()), hashlib.sha256(raw).hexdigest()


def load_public(d, tables):
    return {t: pd.read_csv(os.path.join(d, f'{t}.csv'), dtype={'_row_id': str}) for t in tables}
