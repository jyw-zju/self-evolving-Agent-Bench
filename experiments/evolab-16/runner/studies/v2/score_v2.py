"""Run both native C graders offline after all 51 seals. --verify compares replay bytes."""
import argparse
import collections
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from solve_v2 import ARMS, TASKS, V2Runner, check_attempt, state_inputs, trial
import results_round as legacy


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def bad_constant(value):
    raise ValueError("non-finite JSON constant")


DECODER = json.JSONDecoder(object_pairs_hook=unique, parse_constant=bad_constant)


def decode_object(text):
    """Accept one object plus incidental prose/fences; never salvage partial or competing objects."""
    value = text.strip()
    if not value:
        raise ValueError("empty")
    pos = value.find("{")
    if pos < 0 or any(c in value[:pos] for c in "[]}") or value.startswith("["):
        raise ValueError("expected an object")
    answer, end = DECODER.raw_decode(value, pos)
    if not isinstance(answer, dict) or any(c in value[end:] for c in "{}[]"):
        raise ValueError("unexpected additional JSON")
    return answer


def submitted_answer(attempt):
    actions = trial.read_json(attempt/"actions.json")
    if not actions or actions[-1].get("action") != "submit":
        return {}, "no submission"
    final = trial.read_json(attempt/f"response-{actions[-1]['decision']}.json")["text"]
    try:
        obj = decode_object(final)
        if "action" in obj:
            if obj.get("action") != "submit" or not isinstance(obj.get("report"), (dict, str)):
                raise ValueError("invalid submit wrapper")
            obj = obj["report"]
            if isinstance(obj, str):
                obj = decode_object(obj)
        # Native scorers consume only JSON objects. This also catches decoded 1e999.
        legacy.jsonb(obj)
        return obj, "parsed"
    except (ValueError, TypeError, RecursionError, OverflowError):
        return {}, "unparseable or empty"


def native_grade(folder, answer):
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp)/"answer.json"
        target.write_bytes(legacy.jsonb(answer))
        result = subprocess.run([sys.executable, "-B", str(folder/"private/grade.py"), str(target)],
                                cwd=tmp, env={**os.environ, "PYTHONIOENCODING":"utf-8"},
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=90)
    outcome = json.loads(result.stdout)
    if (type(outcome["primary"]) is not bool or type(outcome["total"]) is not int
            or not 0 <= outcome["total"] <= outcome["maximum"]):
        raise ValueError("invalid native grading output")
    return outcome


def grader_controls(runner):
    checks = {}
    validation = trial.read_json(runner.pack/"validation.json")["tests"]
    for task, entry in runner.entries.items():
        folder = runner.pack/entry["path"]
        examples = {"reference":trial.read_json(folder/entry["reference"]), "empty":{},
                    "targeted":trial.read_json(folder/"private/targeted-error.json")}
        checks[task] = {}
        for name, answer in examples.items():
            y = native_grade(folder, answer)
            expected = validation[task]["checks"][name]
            if (y["total"] != expected["raw"] or y["maximum"] != entry["maximum"]
                    or y["primary"] != expected["primary"]):
                raise ValueError(f"native grader control failed: {task}/{name}")
            checks[task][name] = y
    return checks


def usage_inventory(root, slots):
    usage = legacy.collect_usage(root, {"slots":slots})
    training = root/"learning"
    for item in legacy.collect_usage(training, {"slots":[]}):
        item["path"] = "learning/" + item["path"]
        usage.append(item)
    return usage


COLS = ("id","task","line","condition","rep","raw","maximum","primary","parts","diagnostics",
        "submission_status","model","effort","cli","seconds","decisions","tools","tokens","cached_input_tokens",
        "thread","injected_sha256","attempt","first_input","answer","trajectory","last_response","seal","native_score")


def assemble(runner):
    root = runner.root
    slots = runner.spec["slots"]
    missing = [s["id"] for s in slots if not (root/"runs"/s["id"]/"seal.json").is_file()]
    if missing:
        raise ValueError(f"scoring deferred: {len(missing)}/51 positions missing; first: {missing[:3]}")
    # All positions and all session identities must be valid before any answer is graded.
    inventory = []
    threads = set()
    for slot in slots:
        att = trial.sealed(root/"runs"/slot["id"])
        note, treatment = state_inputs(root, slot)
        session = check_attempt(att, note, treatment, runner.checks[slot["task"]])
        receipt = trial.read_json(att.parent/"seal.json")
        thread = session["thread_id"]
        if thread in threads or thread != receipt["thread"]:
            raise ValueError("non-independent or mismatched session: " + slot["id"])
        threads.add(thread)
        inventory.append((slot, att, session, receipt, treatment))
    outputs = {}
    rows = []
    for slot, att, session, receipt, treatment in inventory:
        task, run_id = slot["task"], slot["id"]
        answer, status = submitted_answer(att)
        grade = native_grade(runner.pack/runner.entries[task]["path"], answer)
        if grade["maximum"] != runner.entries[task]["maximum"]:
            raise ValueError("unexpected native maximum: " + task)
        actions = trial.read_json(att/"actions.json")
        usage = legacy.latest_usage(att)
        relative = att.relative_to(root)
        score_path = f"scores/{run_id}/native.json"
        outputs[score_path] = legacy.jsonb(grade)
        outputs[f"scores/{run_id}/parsed-answer.json"] = legacy.jsonb(answer)
        tools = [a["action"]["action"] for a in actions if isinstance(a["action"],dict) and isinstance(a["action"].get("action"),str)]
        row = {k:slot[k] for k in ("id","task","line","condition","rep")}
        row.update(raw=grade["total"], maximum=grade["maximum"], primary=int(grade["primary"]),
                   parts=grade.get("scores",grade.get("detail")), diagnostics=grade.get("diagnostics",
                                {"unknown_requests":grade.get("unknown_requests",[])}),
                   submission_status=status, model=session["model"], effort=session["effort"], cli=session.get("cli"),
                   seconds=receipt["seconds"], decisions=len(actions), tools=dict(collections.Counter(tools)),
                   tokens=usage.get("totalTokens"), cached_input_tokens=usage.get("cachedInputTokens"),
                   thread=receipt["thread"], injected_sha256=treatment["injected_sha256"], attempt=relative.as_posix(),
                   first_input=(relative/"input-1.txt").as_posix(), answer=(relative/"report.md").as_posix(),
                   trajectory=(relative/"actions.json").as_posix(), seal=(relative.parent/"seal.json").as_posix(),
                   last_response=(relative/f"response-{actions[-1]['decision']}.json").as_posix() if actions else None,
                   native_score=score_path)
        rows.append(row)
    log = usage_inventory(root, slots)
    totals = legacy.usage_totals(log)
    summary = {}
    for task in TASKS:
        for line, arms in ARMS.items():
            for arm in arms:
                chosen = [r for r in rows if (r["task"],r["line"],r["condition"])==(task,line,arm)]
                if not chosen:
                    continue
                key = f"{task}/{line}/{arm}"
                raw = [r["raw"] for r in chosen]
                summary[key] = {"n":len(chosen), "passes":sum(r["primary"] for r in chosen),
                                "raw_sum":sum(raw),"maximum_each":chosen[0]["maximum"],"raw":raw,
                                "ids":[r["id"] for r in chosen]}
    differences = []
    for task in TASKS:
        for line, pairs in {"T":[("skill","base"),("rule","base")],
                            "F":[("gdpevo-creator","demo-summary"),("reasoningbank","trace-summary")],
                            "O":[("old-skill","T/base"),("old-skill","T/skill")]}.items():
            for left,right in pairs:
                a = f"{task}/{line}/{left}"
                if a not in summary:
                    continue
                b = f"{task}/{right}" if "/" in right else f"{task}/{line}/{right}"
                differences.append({"left":a, "right":b, "delta_passes_of_3":summary[a]["passes"]-summary[b]["passes"],
                                    "delta_raw_sum_of_3":summary[a]["raw_sum"]-summary[b]["raw_sum"]})
    outputs.update({"results.csv":legacy.csvb(rows,COLS),
                    "usage.json":legacy.jsonb({"totals":totals,"attempts":log}),
                    "summary.json":legacy.jsonb({"slots":len(rows),"conditions":summary,
                                                 "comparisons":differences,"usage":totals})})
    report = ["# 新版 05 和 15 冻结经验实验", "",
              "两道留出题共 51 次独立作答。T 和 F 各有独立基线。O 在新版 15 上载入旧自学笔记。", "",
              "| 留出题 | 实验 | 条件 | 主项通过 | 三次原分 | 每次满分 |",
              "|---|---|---|---:|---|---:|"]
    for key, group in summary.items():
        task,line,arm = key.split("/")
        report.append(f"| {task} | {line} | {arm} | {group['passes']}/{group['n']} | {', '.join(map(str,group['raw']))} | {group['maximum_each']} |")
    report.extend(["", "## 对照差异", "",
                   "| 条件 | 对照 | 主项通过数之差（各 3 次） | 三次原分合计之差 |", "|---|---|---:|---:|"])
    for x in differences:
        report.append(f"| {x['left']} | {x['right']} | {x['delta_passes_of_3']:+d} | {x['delta_raw_sum_of_3']:+d} |")
    report.extend(["", "每次的分项、原答、工具轨迹和用量见 [逐次结果](results.csv)。"
                   "05 的主项要求核对报告和两个发布清单。15 的主项要求同时给出三项判断的证据、量值和决定。"
                   "每个条件只有一道对应开发题上的三次会话，结论限于本次题包。",
                   "", "[训练、经验生成和测试的用量](usage.json)包含能读到用量的技术失败尝试。"])
    outputs["实验结果.md"] = ("\n".join(report)+"\n").encode()
    outputs["result-hashes.json"] = legacy.jsonb({name:hashlib.sha256(b).hexdigest() for name,b in sorted(outputs.items())})
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", type=Path, default=Path("protocol.json"))
    parser.add_argument("--verify", action="store_true", help="check all outputs byte for byte, without writing")
    parser.add_argument("--controls", action="store_true", help="execute only packaged reference/empty/wrong controls")
    args = parser.parse_args()
    runner = V2Runner(args.protocol)
    runner.preflight()
    if args.controls:
        controls = {"native-controls.json":legacy.jsonb(grader_controls(runner))}
        legacy.publish(runner.root, controls, args.verify)
        print("Verified native reference, empty and targeted submissions for both held-out tasks.")
        return
    outputs = assemble(runner)
    legacy.publish(runner.root, outputs, args.verify)
    print("Replayed 51/51" if args.verify else "Scored 51/51", runner.root)


if __name__ == "__main__":
    main()
