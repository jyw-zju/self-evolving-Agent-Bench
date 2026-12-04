Draft task pack produced by `bank.py scaffold`. Fill from the instance:
- instruction.md: data description, error definition (impossible / contradicts other records of the same unit / derived field disagrees with its source; recording conventions are not errors; both sides of a contradiction belong to it), delivery format, recall 1.0 and precision >= theta. No generation mechanism, no family list (修订二十一界限).
- environment/input/: tables + codebook from `generator/run.py --seed-file ...` (public/)
- tests/private/labels.csv, row_index.csv: from truth/ (make_delivery step of the instance)
- tests/checks.py: wraps templates/T1-error-clusters/grader/score.py
- authoring/provenance: construction_ledger, source_independence (defense_grid json), data_rights, emit_and_verify
- authoring/evidence: performance_panel (members with truth_free flags), shortcut_probes, decoys, negatives matrix
