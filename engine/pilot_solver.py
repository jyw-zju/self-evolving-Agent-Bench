"""A real pilot trial adapter using the same public SQLite tools as the local ABC study."""
import argparse
import json
import os
from pathlib import Path
import shutil


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for field in ("public","model","conditions","session","answer"):
        p.add_argument("--"+field,required=True)
    p.add_argument("--skill")
    args = p.parse_args()
    if args.conditions != "public-sql-v1-medium-6x900":
        p.error("freeze conditions as public-sql-v1-medium-6x900 for this adapter")
    public, answer = Path(args.public).resolve(), Path(args.answer).resolve()
    if any(f.is_file() and f.suffix.lower() not in {".csv",".txt",".md",".json",".tsv"} for f in public.rglob("*")):
        p.error("this solver supports UTF-8 tables and text only; choose an adapter able to read every input")
    instruction = next((name for name in ("task.md","instruction.md","task.txt") if (public/name).is_file()), None)
    if not instruction:
        p.error("missing public research goal")
    os.environ["ABC_STUDY_DIR"] = str(public.parent)
    from study import solve
    from local_model import Session
    trace = answer.with_suffix(".trace")
    trace.mkdir()
    skill = Path(args.skill).read_text(encoding="utf-8") if args.skill else None
    with Session(model=args.model, development_model=True) as model:
        (trace/"session.json").write_text(json.dumps(model.preflight),encoding="utf-8")
        solve("C",skill,public_dir=public,instruction=instruction)(model,trace)
    if not (trace/"report.md").read_text(encoding="utf-8").strip():
        raise RuntimeError("solver exhausted the budget without a report")
    shutil.copyfile(trace/"report.md",answer)


if __name__ == "__main__":
    main()
