"""Organizer-only adapters for the three published five-condition cohorts."""
import ast
import hashlib
import importlib.util
import json
import math
import os
from functools import lru_cache
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace


FIVE = "five12-20261210-7921fe13"
ESOL = "frozen-16-20261210-fA5ZLg7I"
V2 = "v2-05-15-51-20261211-9d34e6"
GROUPS = {1, 2, 3, 4, 6, 7, 8, 9, 10, 12, 14, 16}
NATIVE_SHA = "3cdc0b07eaf84942c8cad6c91dcc96c4d5ea64d906f242660845f180ab0ebac7"
ESOL_REPORT_SHA = "7d5e6427260b078122a41f9769b09cc49a3fab642b8ddb31cd11225b151e2274"
V2_SCORE_SHA = "261b569846adf058fb5dd9d8cf0461ef79baca89caa568996f56f5fccafa9109"
MAXIMA_SHA = "3568a66bf50e785bca22bf7ab9724db04305a6b3c5bdfa109660694039b0a5d6"


def _read(path):
    return json.loads(path.read_bytes())


def _jsonb(obj):
    return (json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf8")


def _verified(path, expected):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("Official scoring implementation changed: " + str(path))
    return data


@lru_cache(maxsize=4)
def _native(path):
    _verified(path, NATIVE_SHA)
    _verified(path.with_name("native_contracts.json"), MAXIMA_SHA)
    spec = importlib.util.spec_from_file_location("five12_native_grading", path)
    module = importlib.util.module_from_spec(spec)
    # Avoid writing bytecode in the source cohort. All functions are from the pinned file.
    exec(compile(path.read_bytes(), str(path), "exec"), module.__dict__)
    return module


def _functions(path, digest, names, namespace, constants=()):
    # Importing these old CLI scripts would read their original job configuration.
    # Load their unmodified scoring functions without running the old organizer.
    tree = ast.parse(_verified(path, digest), filename=str(path))
    parts = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            parts.append(node)
        if isinstance(node, ast.Assign) and any(isinstance(n, ast.Name) and n.id in constants for n in node.targets):
            parts.append(node)
    if len(parts) != len(names) + len(constants):
        raise ValueError("Pinned grading function missing: " + str(path))
    exec(compile(ast.Module(body=parts, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


@lru_cache(maxsize=4)
def _esol_criterion(path, case):
    return _functions(path, ESOL_REPORT_SHA, {"evidence", "safe"},
                      {"read": _read, "cases": {"05-C1": case}})["evidence"]


@lru_cache(maxsize=4)
def _v2_criterion(path):
    env = {"trial": SimpleNamespace(read_json=_read), "legacy": SimpleNamespace(jsonb=_jsonb),
           "json": json, "Path": Path, "tempfile": tempfile, "sys": sys,
           "os": os, "subprocess": subprocess}
    return _functions(path, V2_SCORE_SHA,
                      {"unique", "bad_constant", "decode_object", "submitted_answer", "native_grade"},
                      env, {"DECODER"})


def _root(base, dirname, desktop_parent):
    direct = base / dirname
    return direct if direct.is_dir() else base / desktop_parent / dirname


def catalog(base):
    """Map task IDs to organizer records. base is the server trials root or local Desktop."""
    base = Path(base).resolve()
    five = _root(base, FIVE, "EvoLab-十二组五条件扩展实验")
    esol = _root(base, ESOL, "EvoLab-ESOL双方法迁移实验")
    if not (esol / "materials/05-C1").is_dir():
        esol = esol / "results/EvoLab-ESOL双方法迁移实验" / ESOL
    v2 = _root(base, V2, "EvoLab-05与15-v2全条件实验")
    native_path = five / "engine/legacy/native.py"
    native = _native(native_path)
    tasks = {}
    rows = _read(five / "pack/index.json")["tasks"]
    for item in rows + _read(v2 / "pack/index.json")["tasks"]:
        key = item["id"]
        if key.endswith("-v2"):
            family = "v2"
            case = v2 / "pack" / item["path"]
            impl = v2 / "code/score_v2.py"
        elif key in {"05-A", "05-B", "05-C1"}:
            family = "esol"
            case = esol / "materials" / key
            impl = esol / "replay/report.py"
        elif item["group"] in GROUPS:
            family = "five12"
            case = five / "pack" / item["path"]
            impl = native_path
        else:
            continue
        entry = item["public_entry"]
        if not (case / "public" / entry).is_file() or not (case / "private/grade.py").is_file():
            raise FileNotFoundError("Missing frozen materials for " + key + ": " + str(case))
        tasks[key] = dict(key=key, group=f"{int(item['group']):02d}", role=item["role"],
                          family=family, case=case, entry=entry, hint=native.submission_hint(case, key),
                          public=case/"public", maximum=item["maximum"], impl=impl, native=native_path,
                          public_hashes=item.get("public_hashes", item.get("public_sha256")))
    if len(tasks) != 49 or sum(t["role"].startswith("C") for t in tasks.values()) != 19:
        raise ValueError("Unexpected cohort size")
    return tasks


def reference(info):
    return _read(info["case"] / "private/reference-answer.json")


def score(info, attempt_path):
    """Read an attempt with report.md, plus actions/response for the two strict v2 C cases."""
    case, key, family = info["case"], info["key"], info["family"]
    attempt = Path(attempt_path)
    native = _native(info["native"])
    if family == "five12":
        outcome = native.score(case, key, attempt)
        primary = outcome["round2_diagnostics"]["primary"]
    elif family == "v2" and info["role"] == "C":
        official = _v2_criterion(info["impl"])
        obj, status = official["submitted_answer"](attempt)
        outcome = official["native_grade"](case, obj)
        primary = outcome["primary"]
        outcome = {**outcome, "submission_status": status}
    else:
        text = (attempt / "report.md").read_text(encoding="utf-8-sig")
        if family == "v2":
            text, _, _ = native.submission(text, key)
        outcome = native._run(case, text)
        primary = outcome["total"] == info["maximum"]
        if key == "05-C1":
            try:
                answer = json.loads(text)
            except ValueError:
                answer = {}
            if not isinstance(answer, dict):
                answer = {}
            diagnostics = _esol_criterion(info["impl"], case)(answer, key, outcome)
            primary = diagnostics["primary"]
            outcome = {**outcome, "joint_diagnostics": diagnostics}
    raw, maximum = outcome["total"], info["maximum"]
    if not math.isfinite(raw) or not 0 <= raw <= maximum or type(primary) is not bool:
        raise ValueError(f"Invalid score from {key}: {raw}, {maximum}, {primary}")
    return {"raw": raw, "max": maximum, "primary": primary, "details": outcome}
