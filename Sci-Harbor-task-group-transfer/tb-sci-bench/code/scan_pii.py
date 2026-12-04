#!/usr/bin/env python3
"""List the personal information a task's shipped inputs carry.

Scans `environment/input/` for e-mail addresses and for column names that hold
donor demographics, then prints one line per finding. It reads text, JSON, CSV,
TSV and the column/attribute names of HDF5, Parquet and gzip'd files; it does
not unpack archives or read images.

The output is an inventory for `authoring/provenance/data_rights.json`, not a
verdict: a field it lists may be legitimate when the task scores it. `--json`
writes the same inventory as data.

Usage: python3 -I scan_pii.py <task-dir> [--json]
"""

from __future__ import annotations

import gzip
import io
import json
import re
import sys
from pathlib import Path
import sys as _sys
_sys.path.insert(0, str(Path(__file__).resolve().parent))
import pack_paths  # noqa: E402

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TEXT_SUFFIXES = {".md", ".txt", ".json", ".csv", ".tsv", ".yaml", ".yml", ".jsonl"}
BINARY_SUFFIXES = {".h5", ".hdf5", ".parquet", ".npz", ".npy"}
# Column names that carry a person's attributes. Kept narrow on purpose: a
# match is a prompt to check, and a broad list turns every pack into noise.
PII_COLUMNS = {
    "name", "first_name", "last_name", "full_name", "email", "e_mail", "mail",
    "phone", "address", "date_of_birth", "dob", "sex", "gender", "race",
    "ethnicity", "age", "age_years", "age_decade", "donor_id", "patient_id",
    "subject_id", "participant_id", "mrn", "medical_record_number",
    "ssn", "national_id", "passport", "customer", "designed_by",
}


def scan_text(name: str, text: str) -> list[str]:
    hits = []
    for m in EMAIL.finditer(text):
        hits.append(f"{name}: e-mail address ({m.group(0)})")
    return hits


def scan_table(name: str, header: list[str]) -> list[str]:
    hits = []
    for col in header:
        low = col.strip().strip('"').lower()
        if low in PII_COLUMNS:
            hits.append(f"{name}: column {col}")
    return hits


def scan_file(path: Path) -> list[str]:
    rel = path.name
    suffix = path.suffix.lower()
    try:
        if suffix == ".gz":
            inner = Path(path.stem).suffix.lower()
            raw = gzip.decompress(path.read_bytes())
            if inner == ".parquet":
                import pyarrow.parquet as pq
                return scan_table(rel, [f.name for f in pq.read_schema(io.BytesIO(raw))])
            if inner in (".csv", ".tsv"):
                first = raw.split(b"\n", 1)[0].decode("utf-8", "replace")
                sep = "\t" if inner == ".tsv" else ","
                return scan_table(rel, first.split(sep))
            return scan_text(rel, raw.decode("utf-8", "replace"))
        if suffix in TEXT_SUFFIXES:
            text = path.read_text(encoding="utf-8", errors="replace")
            hits = scan_text(rel, text)
            if suffix in (".csv", ".tsv"):
                first = text.split("\n", 1)[0]
                sep = "\t" if suffix == ".tsv" else ","
                hits += scan_table(rel, first.split(sep))
            return hits
        if suffix in (".h5", ".hdf5"):
            import h5py
            hits = []
            with h5py.File(path, "r") as fh:
                def visit(_name, obj):
                    if isinstance(obj, h5py.Dataset) and obj.ndim == 1 and obj.dtype.kind in "SO":
                        vals = [v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)
                                for v in obj[:2000]]
                        hits.extend(scan_text(f"{rel}:{obj.name}", ",".join(vals)))
                        hits.extend(scan_table(f"{rel}:{obj.name}", vals))
                fh.visititems(visit)
            return hits
        if suffix == ".parquet":
            import pyarrow.parquet as pq
            return scan_table(rel, [f.name for f in pq.read_schema(path)])
    except Exception as exc:  # unreadable formats are reported, not fatal
        return [f"{rel}: could not scan ({type(exc).__name__})"]
    return []


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    task = Path(sys.argv[1]).resolve()
    as_json = "--json" in sys.argv
    root = pack_paths.input_dir(task)
    if not root.is_dir():
        print(f"no input directory (environment/data/ or environment/input/) under {task}", file=sys.stderr)
        return 2
    findings: dict[str, list[str]] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        hits = scan_file(path)
        if hits:
            findings[str(path.relative_to(root))] = hits
    if as_json:
        print(json.dumps({"task": task.name, "findings": findings}, indent=1, ensure_ascii=False))
    else:
        if not findings:
            print("no personal information found")
        for rel, hits in findings.items():
            for hit in hits:
                print(hit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
