#!/usr/bin/env python3
"""T1 generator runner: spec + adapter -> one draw (public tables, labels, meta).

Usage:
  python3 -I run.py --instance <instances/<id>/> --seed-file <private seed file> --out DIR [--emit-clean]
  python3 -I run.py --instance <dir> --seed 31 --out DIR             # evidence draws (non-private seeds)

The instance dir holds spec.json (validated against spec.schema.json) and adapter.py.
"""
import argparse, importlib.util, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import numpy as np  # noqa: E402
import core  # noqa: E402


def load_instance(inst_dir):
    spec = json.load(open(os.path.join(inst_dir, 'spec.json')))
    path = os.path.join(inst_dir, spec.get('adapter', 'adapter.py'))
    mod_name = 'adapter_' + os.path.basename(os.path.normpath(inst_dir)).replace('-', '_')
    s = importlib.util.spec_from_file_location(mod_name, path)
    A = importlib.util.module_from_spec(s)
    sys.modules[mod_name] = A
    s.loader.exec_module(A)
    return spec, A


def generate(inst_dir, seed, out, emit_clean=False, seed_sha=None, plan_override=None):
    spec, A = load_instance(inst_dir)
    plan = dict(plan_override or spec['plan'])
    g = spec.get('synthesis', {})
    rng = np.random.default_rng(seed)
    real = A.load_real(spec)
    units = A.unit_frame(real)
    sub = units.sample(frac=g.get('sample_frac', 0.5), random_state=int(rng.integers(1 << 30))).reset_index(drop=True)
    syn = A.synthesise(sub, g.get('n', 2000), rng, spec, real)
    T = A.build_tables(syn, sub, real, rng, spec)
    unit = spec.get('unit', 'pid')
    if emit_clean:
        core.write_clean({t: df.copy() for t, df in T.items()}, out, unit)
    I = core.Injector(T, syn, rng, unit=unit, strict=spec.get('strict_pick', True))
    if hasattr(A, 'prepare'):
        A.prepare(I, real, sub, spec)
    for name, k in plan.items():
        if k:
            I.current = name
            A.REG[name].inject(I, k)
    I.current = None
    core.add_witnesses(I, {n: st.witness for n, st in A.REG.items.items() if st.witness},
                       getattr(A, 'RESOLVERS', {}))
    decoys = A.plant_decoys(I.T, syn, rng, I.used) if hasattr(A, 'plant_decoys') else []
    es = core.EmitSpec(**spec.get('emit', {}))
    meta = dict(instance=spec['instance'], seed_sha256=seed_sha, n=g.get('n'), sample_frac=g.get('sample_frac', 0.5),
                decoys=[(k, str(p)) for k, p in decoys], short_picks=I.short,
                train_units=sorted(str(x) for x in A.train_unit_ids(sub)) if hasattr(A, 'train_unit_ids') else None)
    labels, meta = core.emit(I, rng, out, es, meta, drop_cols=spec.get('drop_cols', []))
    meta['n_subtypes'] = int(labels.error_subtype.nunique()); meta['n_families'] = int(labels.error_family.nunique())
    meta['registry'] = A.REG.summary(plan)
    json.dump(meta, open(os.path.join(out, es.truth_dir, 'meta.json'), 'w'), indent=1, default=str)
    return meta


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--instance', required=True)
    ap.add_argument('--out', required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--seed', type=int)
    g.add_argument('--seed-file')
    ap.add_argument('--emit-clean', action='store_true')
    a = ap.parse_args()
    if a.seed_file:
        seed, sha = core.read_seed(a.seed_file)
    else:
        seed, sha = a.seed, None
    meta = generate(a.instance, seed, a.out, a.emit_clean, sha)
    print(json.dumps({k: v for k, v in meta.items() if k not in ('train_units', 'registry')}, indent=1, default=str))


if __name__ == '__main__':
    main()
