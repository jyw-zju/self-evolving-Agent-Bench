"""{{INSTANCE}} adapter for the T1 template (material {{CASE}}, source {{SOURCE}}).

Fill in the material-dependent parts; everything else comes from templates/T1-error-clusters/generator/core.py.
Checklist (TEMPLATE.md section 3):
  load_real(spec) -> real tables (read-only)             unit_frame(real) -> one row per unit to resample
  synthesise(sub, n, rng, spec, real) -> unit frame        build_tables(syn, sub, real, rng, spec) -> {table: df}
  prepare(I, real, sub, spec) (optional shared state)      plugins: @REG.subtype(name, family, detection, domain_knowledge,
                                                            reference=..., witness=(...))  + @REG.detector / @REG.counterpart
  RESOLVERS (witness resolvers)                            plant_decoys(T, syn, rng, used) -> [(kind, unit)]
  clean_census(T) / domain_reference_checks(T) (D-372, D-377): rules that must hit 0 on the clean base
"""
import os, sys
import numpy as np, pandas as pd
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'templates', 'T1-error-clusters', 'generator'))
import core  # noqa: E402

SRC = '{{SOURCE}}/data_original/'
REG = core.Registry()
RESOLVERS = {}


def load_real(spec):
    raise NotImplementedError


def unit_frame(real):
    raise NotImplementedError


def synthesise(sub, n, rng, spec, real):
    raise NotImplementedError


def build_tables(syn, sub, real, rng, spec):
    raise NotImplementedError


def plant_decoys(T, syn, rng, used):
    return []
