"""Round 2 native-pack scoring. Only submission_hint is intended for solver sessions."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


GROUPS = (1, 2, 3, 4, 6, 7, 8, 9, 10, 12, 14, 16)
FOCAL = {"12-C": ["K", "M"], "14-C": ["D", "E"], "16-C": ["u", "v", "w"]}
# Frozen role maxima from the consolidated index. The organizer's preflight rechecks
# all 40 values against index.json; the runtime need not mount the entire index.
MAXIMA = {}


def read(path):
    return json.loads(Path(path).read_bytes())


def load_pack(pack_root):
    return {row["id"]: row for row in read(Path(pack_root) / "index.json")["tasks"]
            if row["group"] in GROUPS}


def case_dir(pack_root, item):
    pack = Path(pack_root).resolve()
    path = (pack / item["path"]).resolve()
    if not path.is_relative_to(pack):
        raise ValueError("Case outside pack")
    return path


def _maxima():
    global MAXIMA
    if not MAXIMA:
        MAXIMA = read(Path(__file__).with_name("native_contracts.json"))["maxima"]
    return MAXIMA


def reference(case_dir, task_id):
    return read(Path(case_dir) / "private" / "reference-answer.json")


def submission_hint(case_dir, task_id):
    if task_id == "02-C":
        return ('For file transport, submit a single report object {"files":{"answer.json":'
                '<flat answer object>,"memo.md":"<your separate reproducible memo>"}}. '
                'You may also submit the flat answer followed by a newline and the memo '
                'in a single report string. The two files will be preserved.')
    return ""


def contract(item):
    return submission_hint(None, item["id"])


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def submission(raw, task_id):
    """Decode transport only. A second answer never supersedes the first; never run attachments."""
    text = raw.lstrip("\ufeff").strip()
    files = {}
    if task_id == "02-C":
        try:
            top = json.loads(text)
        except ValueError:
            top = None
        if isinstance(top, dict) and "files" in top:
            payload = top["files"]
            if (len(top) != 1 or not isinstance(payload, dict) or
                    set(payload) - {"answer.json", "memo.md"} or "answer.json" not in payload):
                return "{}", {}, "invalid file bundle"
            answer = payload["answer.json"]
            answer = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
            memo = payload.get("memo.md", "")
            if not isinstance(memo, str):
                return "{}", {}, "memo must be text"
            try:
                obj = json.loads(answer)
                if not isinstance(obj, dict):
                    raise ValueError()
            except ValueError:
                return "{}", {}, "answer.json must contain one object"
            files["answer.json"] = answer
            if "memo.md" in payload:
                files["memo.md"] = memo
            # The unmodified grader accepts exactly this serialization. It still
            # detects ambiguity, e.g. a second answer at the start of a memo line.
            return answer + ("\n" + memo if memo else ""), files, None
        fence = re.fullmatch(r"^~~~(?:json)?[ \t]*\r?\n(.*?)\r?\n~~~(.*)$".replace("~~~", chr(96)*3),
                             text, flags=re.I | re.S)
        try:
            if fence:
                answer, memo = fence.group(1), fence.group(2).strip()
                obj = json.loads(answer)
            else:
                obj, end = json.JSONDecoder().raw_decode(text)
                answer, memo = text[:end], text[end:].strip()
            if isinstance(obj, dict):
                files["answer.json"] = answer
                if memo:
                    files["memo.md"] = memo
        except ValueError:
            pass
        return text, files, None
    try:
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("object required")
    except (ValueError, RecursionError):
        # Some original graders do not catch JSONDecodeError. An empty object is
        # their verified zero-submission control. Keep invalid raw bytes in report.md.
        return "{}", {}, "missing or invalid JSON object"
    files["answer.json"] = text
    if task_id == "03-C":
        for name in ("evidence", "verdict"):
            query = parsed.get(name + "_sql")
            if isinstance(query, str):
                files[name + ".sql"] = query
    return text, files, None


def _run(case, text):
    with tempfile.TemporaryDirectory() as d:
        answer = Path(d) / "submission.txt"
        answer.write_bytes(text.encode("utf8"))
        child = subprocess.run([sys.executable, "-B", str(case / "private/grade.py"), str(answer)],
                               cwd=case, capture_output=True, encoding="utf8", timeout=180,
                               env={**os.environ, "PYTHONIOENCODING": "utf8"})
    if child.returncode:
        raise RuntimeError("Native grader error; preserve the sealed answer: " + child.stderr[-850:])
    result = json.loads(child.stdout)
    if type(result.get("total")) not in (int, float) or not math.isfinite(result["total"]):
        raise ValueError("Native grader returned an invalid total")
    return result


def _matches(x, y, tol):
    if type(y) in (float, int):
        return type(x) in (float, int) and math.isfinite(x) and abs(x - y) <= tol
    if isinstance(y, list):
        return isinstance(x, list) and all(isinstance(v, str) for v in x) and sorted(x) == sorted(y)
    return type(x) is type(y) and x == y


def diagnostic(task_id, case, obj, result, files):
    maximum = _maxima()[task_id]
    diag = {"native_maximum": maximum, "primary": result["total"] == maximum,
            "primary_definition": "native total equals native maximum",
            "unit": "one submitted answer", "total_in_primary_denominator": 1}
    if task_id in FOCAL:
        keys = FOCAL[task_id]
        diag.update(primary=all(result["detail"][key]["joint"] for key in keys),
                    primary_definition="joint evidence and decision on every focal ID",
                    focal_keys=keys, all_rows=result["detail"])
    elif task_id == "03-C":
        diag.update(primary=bool(result["pass"]), primary_definition="native end-to-end pass",
                    evidence_correct=result["A"], standard_intermediate_inference=result["B"],
                    own_intermediate_inference=result["B_self"],
                    missed=len(result["actual"]["false_negative"]), false_positives=len(result["actual"]["false_positive"]),
                    unsubmitted=result["actual"]["unsubmitted_count"], hidden=result["hidden_controls"],
                    evidence_errors=result["evidence_errors"], own_assessable=result["conditional"]["assessable"],
                    own_profile_count=result["conditional"]["total"])
    elif task_id == "02-C":
        diag["native_parts"] = result["scores"]
        diag["memo_present"] = bool(files.get("memo.md", "").strip())
        diag["memo_scored"] = False
        diag["format_error"] = result.get("format_error")
    elif task_id in ("01-C", "08-C1", "08-C2", "09-C", "10-C1", "10-C2"):
        con = read(case / "private/contract.json")
        details = {}
        for key, expected in con["expected"].items():
            found = obj.get(key)
            if task_id.startswith("08") and key in ("ref_X", "ref_Y"):
                if isinstance(found, list) and len(found) == 1 and isinstance(found[0], str):
                    found = found[0]
            details[key] = key in obj and _matches(found, expected, con["tolerance"])
        diag["correct_by_field"] = details
    elif task_id == "07-C":
        reasons = result["scores"]["enthalpies"]["reason"]
        diag["correct_by_field"] = {"ambient_rows": result["scores"]["series"]["earned"] == 1,
                                    "association_kJ_mol": "Association enthalpy is within tolerance." in reasons,
                                    "dissociation_kJ_mol": "Dissociation enthalpy is within tolerance." in reasons,
                                    "ordering": "Correct direction." in reasons}
    elif task_id in {"04-C1", "04-C2", "06-C", "02-C2"}:
        diag["native_parts"] = result["scores"]
        if task_id == "04-C2":
            diag["submitted_recipes"] = obj.get("recipes")
            diag["submitted_mixture"] = obj.get("mixture")
        if task_id == "06-C":
            submitted = obj.get("records")
            submitted = submitted if isinstance(submitted, dict) else {}
            diag["by_candidate"] = {}
            for key, ref in reference(case, task_id)["records"].items():
                row = submitted.get(key)
                row = row if isinstance(row, dict) else {}
                props = row.get("proposals")
                props = props if isinstance(props, dict) else {}
                comparisons = {}
                for proposal, exp in ref["proposals"].items():
                    got = props.get(proposal)
                    got = got if isinstance(got, dict) else {}
                    comparisons[proposal] = {f: f in got and type(got[f]) is type(v) and got[f] == v
                                             and (not isinstance(v, list) or all(type(i) is int for i in got[f]))
                                             for f, v in exp.items()}
                diag["by_candidate"][key] = {"disposition_and_candidate": all(
                    k in row and type(row[k]) is type(ref[k]) and row[k] == ref[k] for k in ("candidate", "disposition")),
                    "proposals": comparisons}
    return diag


def _score(case, task_id, raw):
    case = Path(case).resolve()
    text, files, err = submission(raw, task_id)
    result = _run(case, text)
    if not 0 <= result["total"] <= _maxima()[task_id]:
        raise ValueError("Native total outside locked scale")
    try:
        ans = json.loads(files.get("answer.json", "{}"))
    except ValueError:
        ans = {}
    diag = diagnostic(task_id, case, ans if isinstance(ans, dict) else {}, result, files)
    diag.update(transport_issue=err, files={k: {"sha256_utf8": _sha(v), "utf8_bytes": len(v.encode("utf8"))}
                                           for k, v in files.items()})
    result["round2_diagnostics"] = diag
    return result


def score(case_dir, task_id, attempt_dir):
    """Always read the sealed original, including blank submissions. Does not mutate attempt."""
    return _score(case_dir, task_id, (Path(attempt_dir) / "report.md").read_text(encoding="utf-8-sig"))


def grade(pack_root, item, answer_file):
    return _score(case_dir(pack_root, item), item["id"], Path(answer_file).read_text(encoding="utf-8-sig"))


def artifacts(task_id, report):
    """Derived, allowlisted raw deliverables. Write downstream of seal; never run a memo."""
    return submission(report, task_id)[1]
