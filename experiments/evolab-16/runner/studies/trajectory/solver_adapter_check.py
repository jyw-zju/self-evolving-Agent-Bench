"""Offline transport and broker controls; these fixtures are not scored model runs."""
import argparse
import json
from pathlib import Path
import tempfile

import native
import solver_adapter as solver


class FixtureSession:
    model = "offline-fixture"
    thread_id = "offline-fixture"

    def __init__(self, outputs):
        self.outputs = iter(outputs)

    def turn(self, prompt, timeout):
        result = next(self.outputs)
        if isinstance(result, Exception):
            raise result
        return {"text":result, "model":self.model, "turn_id":"fixture"}


def controls():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pub = root/"case"/"public"
        pub.mkdir(parents=True)
        (pub/"task.md").write_text("Count observations and submit the requested files.", encoding="utf-8")
        (pub/"records.csv").write_text("id,x\na,1\nb,2\n", encoding="utf-8")
        long_text = "x" * 38000
        (pub/"long.txt").write_text(long_text, encoding="utf-8")
        case = solver.preflight_case(pub,"task.md")
        lab = solver.trial.Lab(pub)
        try:
            read = solver._execute(lab,{"action":"read","file":"long.txt","offset":32000})
            assert read["text"] == long_text[32000:]
        finally:
            lab.close()
        run = root/"attempt"
        run.mkdir()
        answer = {"files":{"answer.json":{"count":2},"memo.md":"SELECT count(*) FROM records;"}}
        note = "Frozen practice note."
        turns = [
            '{"action":"read","file":"../private/reference-answer.json"}',
            '{"action":"query","sql":"SELECT SUM(x) AS total FROM records"}',
            '{"action":"read","file":"records.csv","line":2}',
            json.dumps({"action":"submit","report":answer}),
        ]
        callback = solver.solve("02-C",note,public_dir=pub,instruction="task.md")
        callback(FixtureSession(turns),run)
        assert solver.replay_tools(pub,run) == 3
        actions = solver.trial.read_json(run/"actions.json")
        assert "error" in actions[0]["response"]
        assert actions[1]["response"]["rows"] == [[3]]
        assert actions[2]["response"]["text"] == "a,1\nb,2"
        assert (run/"input-1.txt").read_text("utf-8").endswith(solver.NOTE_PREFIX+note)
        assert case["public_prompt_sha256"] == solver.trial.read_json(run/"view.json")["common_sha256"]
        loaded = native.artifacts("02-C",(run/"report.md").read_text("utf-8"))
        assert json.loads(loaded["answer.json"]) == {"count":2} and loaded["memo.md"] == answer["files"]["memo.md"]
        sql_bundle = {"evidence_sql":"SELECT id FROM records ORDER BY id;",
                      "verdict_sql":"SELECT SUM(x) AS total FROM records;"}
        sql_attempt = root/"sql-files"
        sql_attempt.mkdir()
        solver.solve("03-C", public_dir=pub, instruction="task.md")(
            FixtureSession([json.dumps({"action":"submit","report":sql_bundle})]), sql_attempt)
        sql_files = native.artifacts("03-C",(sql_attempt/"report.md").read_text("utf-8"))
        assert sql_files["evidence.sql"] == sql_bundle["evidence_sql"]
        assert sql_files["verdict.sql"] == sql_bundle["verdict_sql"]
        for name, text in (("early",json.dumps({"count":2})),("empty","")):
            attempt = root/name
            attempt.mkdir()
            callback(FixtureSession([text]),attempt)
            assert solver.verify_attempt(attempt)["decisions"] == 1
            assert (attempt/"report.md").read_text("utf-8").strip() == text
        interrupted = root/"fault"
        interrupted.mkdir()
        try:
            callback(FixtureSession([TimeoutError("offline fixture")]),interrupted)
        except TimeoutError:
            assert "turn_fault" in (interrupted/"trace.jsonl").read_text("utf-8")
            assert not (interrupted/"report.md").exists()
        else:
            raise AssertionError("technical failure counted as an answer")
    return {"read_and_sql_replay":True,"multifile_submission":True,"sql_attachments":True,"early_submission":True,
            "empty_submission":True,"fault_classification":True,"read_pagination":True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack",type=Path)
    parser.add_argument("--v2pack",type=Path)
    args = parser.parse_args()
    result = {"controls":controls(),"cases":{}}
    if args.pack:
        for item in json.loads((args.pack/"index.json").read_bytes())["tasks"]:
            if item["group"] in (11,13,15):
                continue
            case = args.pack/item["path"]
            data = solver.preflight_case(case/"public",item["public_entry"],native.submission_hint(case,item["id"]))
            if data["public"] != item["public_hashes"]:
                raise ValueError("index hash mismatch: "+item["id"])
            result["cases"][item["id"]] = data["public_prompt_sha256"]
    if args.v2pack:
        for g in ("05","15"):
            for role in ("A","B","C"):
                pub = args.v2pack/"groups"/g/role/"public"
                result["cases"][f"v2-{g}-{role}"] = solver.preflight_case(pub,"task.md")["public_prompt_sha256"]
    print(json.dumps(result,ensure_ascii=False,indent=2))
