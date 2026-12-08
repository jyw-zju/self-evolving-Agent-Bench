"""Restore the frozen public C from a case's authorized source or prepared public inputs."""
import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from zipfile import ZipFile


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def verify(folder, manifest):
    for name, expected in manifest.items():
        path = folder / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Missing or changed file: {name}")


def export_workbook(workbook, dest):
    with ZipFile(workbook) as z:
        strings = ["".join(v.itertext()) for v in ET.fromstring(z.read("xl/sharedStrings.xml"))]
        titles = ET.fromstring(z.read("xl/workbook.xml")).findall(".//{*}sheet")
        notes = []
        for index, sheet in enumerate(titles, 1):
            tree = ET.fromstring(z.read(f"xl/worksheets/sheet{index}.xml"))
            rows = []
            for row in tree.findall(".//{*}row"):
                values = {}
                for cell in row.findall("{*}c"):
                    value = cell.find("{*}v")
                    if value is None:
                        continue
                    col = 0
                    for ch in re.match("[A-Z]+", cell.attrib["r"])[0]:
                        col = col * 26 + ord(ch) - 64
                    values[col] = strings[int(value.text)] if cell.get("t") == "s" else value.text
                rows.append(values)
            width = max(max(row, default=0) for row in rows)
            name = f"sheet{index}.csv"
            with (dest / name).open("w", encoding="utf-8", newline="") as out:
                csv.writer(out).writerows([[row.get(i, "") for i in range(1, width+1)] for row in rows])
            notes.append(f"{name} = {workbook.name} / {sheet.attrib['name']}, {len(rows)-1} data rows. Blank cells retained.")
        (dest / "workbook.md").write_bytes(("\r\n".join(notes)+"\r\n").encode())


def inline_csv(case, folder):
    name = "sheet3.csv" if case == "0012" else "conifer_mortality_traits.csv"
    with (folder / name).open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if case == "0012":
        fields = list(rows[0])
        rows.sort(key=lambda row: row["year"])
    else:
        fields = ["Species", "group", "beetle", "dead.number", "total.number", "LLS"]
        rows.sort(key=lambda row: row["Species"])
        for row in rows:
            if row["LLS"]:
                row["LLS"] = str(float(row["LLS"]))
    text = io.StringIO(newline="")
    writer = csv.DictWriter(text, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return text.getvalue().rstrip("\n")


def restore(case, source, output, evaluator=None):
    case_dir = Path(__file__).resolve().parent / case / "C"
    expected = load(case_dir / "input-sha256.json")
    output = output.resolve()
    if output.exists() or output.is_relative_to(source.resolve()):
        raise ValueError("Use a new output directory outside the source materials.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        pack = Path(tmp) / "C"
        public = pack / "public"
        public.mkdir(parents=True)
        if (source / "task.md").is_file() and all((source / n).is_file() for n in expected):
            verify(source, expected)
            for n in expected:
                shutil.copyfile(source / n, public / n)
        else:
            originals = load(case_dir / "source-sha256.json")
            verify(source, originals)
            for n in originals:
                path = source / n
                if path.suffix == ".xlsx":
                    export_workbook(path, public)
                else:
                    name = path.name if path.name in expected else path.name + ".txt"
                    shutil.copyfile(path, public / name)
            text = (case_dir / "task.md").read_text(encoding="utf-8")
            if case in ("0012", "0092"):
                text = text.replace("{{SOURCE_CSV}}", inline_csv(case, public))
            (public / "task.md").write_bytes(text.replace("\n", "\r\n").encode())
        verify(public, expected)
        if evaluator is not None:
            private_files = load(case_dir / "evaluation-sha256.json")
            verify(evaluator, private_files)
            private = pack / "private"
            private.mkdir()
            for n in private_files:
                shutil.copyfile(evaluator / n, private / n)
        pack.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=["0012", "0092", "0107"])
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--evaluator", type=Path, help="optional authorized local directory of frozen grading files")
    args = parser.parse_args()
    restore(args.case, args.source, args.output, args.evaluator)
    print("Verified:", args.output)
