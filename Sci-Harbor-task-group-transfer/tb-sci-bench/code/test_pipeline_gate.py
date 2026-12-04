#!/usr/bin/env python3
"""Synthetic contract fixtures testing the pipeline, not scientific task evidence."""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parent))
import pipeline_gate as pg
from report_contract import pack_hashes

def write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,indent=2)+"\n")

def ref(path,pack):
    return {"path":str(path.relative_to(pack)),"sha256":pg.sha(path)}

def fixture(pack):
    (pack/"task.toml").write_text('[task]\nname="synthetic-pipeline-fixture"\nversion="0"\n')
    (pack/"tests").mkdir()
    (pack/"authoring").mkdir()
    (pack/"review").mkdir()
    (pack/"instruction.md").write_text("Count x and recompute y. Missing rows/files and nonfinite inputs fail; undefined values and set aside use the stated denominator.")
    (pack/"tests/checks.py").write_text("def check_x(): pass\ndef check_y(): pass\n")
    (pack/"authoring/source.txt").write_text("Synthetic exact-count protocol fixture; NOT a paper or scientific result.")
    (pack/"review/report.md").write_text("Synthetic independent-review fixture for gate testing.")
    cases=[
        {"id":"O","kind":"oracle","expect_failed":[]},
        {"id":"E","kind":"equivalent","expect_failed":[]},
        # A missing submission fails its readers structurally; that is a cascade,
        # not a single scientific mutation.
        {"id":"NOP","kind":"nop","expect_failed":["CJ","G1"],"class":"missing_format"},
        # A mutates a field CJ owns. CJ is upstream of G1, so a downstream failure
        # here is legitimate propagation, not double counting.
        {"id":"A","kind":"single_fault","expect_failed":["CJ"],"class":"propagated","root":"CJ","mutates":["x"]},
        # B mutates a field G1 owns. Nothing depends on G1, so it is isolated.
        {"id":"B","kind":"single_fault","expect_failed":["G1"],"class":"isolated","mutates":["y"]},
        {"id":"AB","kind":"combined_fault","expect_failed":["CJ","G1"],"class":"multi","components":["A","B"]},
    ]
    policies=[]
    for i,scenario in enumerate(pg.SCENARIOS):
        pid="P"+str(i); cid="M"+str(i)
        cases.append({"id":cid,"kind":"missing","expect_failed":["CJ","G1"],"class":"missing_format","policy_ids":[pid]})
        policies.append({"id":pid,"scenario":scenario,"rule":"fail explicitly","threshold":{"missing_count":0},"denominator":"no eligible rows are silently removed",
            "instruction_excerpt":"Missing rows/files and nonfinite inputs fail","case_id":cid,"affected_items":["CJ","G1"]})
    cases.append({"id":"EA","kind":"equivalent","expect_failed":[],"policy_ids":["PA"]})
    policies.append({"id":"PA","scenario":"allowed_action","action":"set_aside","rule":"only the identified corrupt row",
        "threshold":{"missing_count":0},"denominator":"eligible retained rows","instruction_excerpt":"set aside use the stated denominator",
        "case_id":"EA","affected_items":["CJ"]})
    item=lambda key,field,fn,deps: {"id":key,"estimand":"exact row count","measured":"mismatches","units":"count",
        "scientific_rationale":"synthetic protocol defines exact equality","instruction_excerpt":"Count x and recompute y",
        "check_function":fn,"owns":[field],"depends_on":deps,"comparison":"conditional" if deps else "truth",
        "threshold":{"mismatches":0},"basis":{"source":"synthetic fixture","reason":"exact count",
        "evidence":ref(pack/"authoring/source.txt",pack)},"tolerance":{"kind":"exact","value":0}}
    contract={"schema_version":1,"author_run_id":"author-fixture",
              "items":[item("CJ","x","check_x",[]),item("G1","y","check_y",["CJ"])],
              "missing_policies":policies,"allowed_actions":["set_aside"]}
    rubric={"core_judgement":{"id":"CJ","description":"d","gold":"g","equivalence":"e","measured":"mismatches"},
        "gates":[{"id":"G1","description":"d","threshold":0,"group_by":"row","negative_example":"B",
                  "measured":"mismatches","failure_path":"y"}],"side_tasks":[],
        "evaluation":{"upstream":{"G1":["CJ"]}},
        "negative_matrix":{"file":"authoring/matrix.json","cases":cases}}
    write(pack/"tests/rubric.json",rubric); write(pack/pg.CONTRACT,contract)
    record={"all_as_expected":True,"completed_utc":"2026-11-11T00:00:00Z","pack_unchanged":True,
            "design_sha256":pg.design_hash(pack),"pack_hashes":pack_hashes(pack),"cases":[]}
    for case in cases:
        failed=case["expect_failed"]
        entries={k:{"status":"fail" if k in failed else "pass",
                    "measured":{"mismatches":int(k in failed)},"threshold":{"mismatches":0}} for k in ("CJ","G1")}
        if case["kind"]=="missing":
            for value in entries.values():
                value["measured"]={"missing":["declared input"],"missing_count":1}
                value["threshold"]={"missing_count":0}
        details={"items":entries,"complete_success":int(not failed),"failed_gates":failed}
        ctrf={"results":{"tool":{"name":"synthetic fixture"},
              "summary":{"tests":2,"passed":2-len(failed),"failed":len(failed),"pending":0,"skipped":0,"other":0,"start":1000,"stop":2000},
              "tests":[{"name":k,"status":"failed" if k in failed else "passed","duration":0,
                        "message":json.dumps({f:entries[k][f] for f in ("measured","threshold")})} for k in entries]}}
        folder=pack/"authoring/runs"/case["id"]
        write(folder/"details.json",details);write(folder/"ctrf.json",ctrf)
        record["cases"].append({**case,"failed":failed,"reward":int(not failed),"as_expected":True,
            "measured":{k:{f:v[f] for f in ("measured","threshold")} for k,v in entries.items()},
            "verifier_dir":str(folder)})
    write(pack/"authoring/matrix.json",record)
    review={"design_sha256":pg.design_hash(pack),"matrix_sha256":pg.sha(pack/"authoring/matrix.json"),
        "reviewer_run_id":"reviewer-fixture","blocking_issues":[],"reviewed_utc":"2026-11-11T00:00:00Z",
        "criteria":{k:{"verdict":"pass","reason":"Synthetic gate test"} for k in pg.CRITERIA},
        "report":ref(pack/"review/report.md",pack)}
    write(pack/pg.REVIEW,review)
    return contract,rubric,record,review

class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.pack=Path(self.tmp.name)
        self.c,self.r,self.rec,self.rev=fixture(self.pack)
    def tearDown(self):
        self.tmp.cleanup()
    def failures(self,stage="review"):
        return [r for r in pg.audit(self.pack,stage) if not r["ok"]]
    def reject(self,needle,stage="review"):
        self.assertTrue(any(needle in r["id"] for r in self.failures(stage)),self.failures(stage))
    def test_complete_fixture_passes_all_three_stages(self):
        for stage in ("design","evidence","review"):
            self.assertEqual(self.failures(stage),[],stage)
    def test_scorer_named_test_outputs_passes_design(self):
        # Revision 28: the scorer body is tests/test_outputs.py; design reads its functions.
        old=self.pack/"tests/checks.py"; new=self.pack/"tests/test_outputs.py"
        new.write_text(old.read_text()); old.unlink()
        self.assertFalse([r for r in self.failures("design") if ".function" in r["id"]])
    def test_missing_contract_fails(self):
        (self.pack/pg.CONTRACT).unlink()
        self.reject("design.contract","design")
    def test_gate_record_keeps_relative_task_path(self):
        # D-405: the JSON record names the pack as given, so a relative path stays relative.
        out=self.pack.parent/"gate.json"
        subprocess.run([sys.executable,"-I",str(Path(pg.__file__)),self.pack.name,"--stage","design",
                        "--json-out",str(out)],cwd=self.pack.parent,capture_output=True,text=True)
        record=json.loads(out.read_text())
        self.assertEqual(record["task"],self.pack.name)
        self.assertNotIn(str(self.pack.parent),json.dumps(record["task"]))
    def test_replay_preserves_design_and_case_evidence(self):
        # Exercise the real replay CLI with a deterministic synthetic verifier.
        scorer = "import json, os\nfrom pathlib import Path\nsubmission=Path(os.environ[\"SCI_OUTPUT_DIR\"])\ncase=json.loads((submission/\"case.json\").read_text()) if (submission/\"case.json\").exists() else {\"kind\":\"nop\",\"expect_failed\":[\"CJ\",\"G1\"]}\nfailed=case[\"expect_failed\"]\nentries={k:{\"status\":\"fail\" if k in failed else \"pass\",\"measured\":{\"mismatches\":int(k in failed)},\"threshold\":{\"mismatches\":0}} for k in [\"CJ\",\"G1\"]}\nif case[\"kind\"]==\"missing\":\n    for v in entries.values():\n        v.update(measured={\"missing\":[\"declared input\"],\"missing_count\":1},threshold={\"missing_count\":0})\ndetails={\"items\":entries,\"complete_success\":int(not failed),\"failed_gates\":failed}\nctrf={\"results\":{\"tool\":{\"name\":\"synthetic executable fixture\"},\"summary\":{\"tests\":2,\"passed\":2-len(failed),\"failed\":len(failed),\"pending\":0,\"skipped\":0,\"other\":0,\"start\":1000,\"stop\":2000},\"tests\":[{\"name\":k,\"status\":\"failed\" if k in failed else \"passed\",\"duration\":0,\"message\":json.dumps({f:v[f] for f in [\"measured\",\"threshold\"]})} for k,v in entries.items()]}}\nout=Path(os.environ[\"SCI_VERIFIER_DIR\"])\nfor name,value in [(\"details.json\",details),(\"ctrf.json\",ctrf)]:\n    (out/name).write_text(json.dumps(value))\n(out/\"reward.txt\").write_text(str(int(not failed)))\n"
        (self.pack/"tests/mock_scorer.py").write_text(scorer)
        (self.pack/"tests/test.sh").write_text('python3 "$SCI_TESTS_DIR/mock_scorer.py"\n')
        cases=copy.deepcopy(self.r["negative_matrix"]["cases"])
        for case in cases:
            if case["kind"]=="nop":
                case["submission"]=None
            else:
                sub=self.pack/"authoring/submissions"/case["id"]
                write(sub/"case.json",case)
                case["submission"]=str(sub)
        manifest=self.pack/"authoring/cases.json";write(manifest,{"cases":cases})
        replay=Path(pg.__file__).with_name("replay_pack.py")
        out=self.pack/"authoring/matrix.json"
        p=subprocess.run([sys.executable,"-B","-I",str(replay),str(self.pack),"--manifest",str(manifest),
                          "--out",str(out),"--work",str(self.pack/"authoring/replaywork")],
                         capture_output=True,text=True)
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        record=pg.obj(out)
        self.assertTrue(record["design_unchanged"])
        self.assertEqual(record["design_sha256"],pg.design_hash(self.pack))
        self.assertEqual([c["kind"] for c in record["cases"]],[c["kind"] for c in cases])
        self.assertEqual(self.failures("evidence"),[])
        # The record is filed in the published pack, so it names no host path:
        # live reports are inline and the manifest is named by file and hash.
        text=out.read_text()
        self.assertNotIn(str(self.pack),text)
        self.assertTrue(all("reports" in c and "verifier_dir" not in c for c in record["cases"]))
        self.assertEqual(record["manifest"],"cases.json")
        # An inline report that disagrees with the recorded measurements is caught.
        record["cases"][0]["reports"]["details"]["items"]["CJ"]["measured"]={"mismatches":7}
        write(out,record)
        self.assertTrue(any(".measurements" in x["id"] or ".reports" in x["id"] for x in self.failures("evidence")))
    def test_review_record_outside_the_pack(self):
        # Review records in evidence/ take precedence over historical archives.
        import shutil
        root=self.pack/"repo"; (root/"archive/experiments").mkdir(parents=True); (root/"experiments").mkdir()
        pack=root/"testcopies/0001-fixture"
        shutil.copytree(self.pack,pack,ignore=shutil.ignore_patterns("repo"))
        folder=root/"archive/experiments/0001-fixture/review/0"
        folder.mkdir(parents=True)
        canonical=root/"evidence/0001-fixture/0/review"
        canonical.mkdir(parents=True)
        shutil.copyfile(pack/"review/report.md",canonical/"report.md")
        shutil.move(str(pack/"review/report.md"),folder/"report.md")
        shutil.rmtree(pack/"review")
        rev=copy.deepcopy(self.rev); rev["report"]={"path":"report.md","sha256":pg.sha(folder/"report.md")}
        write(folder/"grading_review.json",rev)
        self.assertEqual([r for r in pg.audit(pack,"review") if not r["ok"]],[])
        write(canonical/"grading_review.json",rev)
        self.assertEqual(pg.pack_paths.review_path(pack),canonical.resolve()/"grading_review.json")
        self.assertEqual([r for r in pg.audit(pack,"review") if not r["ok"]],[])
        shutil.rmtree(canonical)
        # A report reference may not climb out of the review folder.
        rev["report"]={"path":"../../../../testcopies/0001-fixture/authoring/source.txt",
                       "sha256":pg.sha(pack/"authoring/source.txt")}
        write(folder/"grading_review.json",rev)
        self.assertTrue(any(r["id"]=="review.document" for r in pg.audit(pack,"review") if not r["ok"]))
        # No record for this version: the failure names where it belongs.
        shutil.rmtree(folder)
        msgs=[r["message"] for r in pg.audit(pack,"review") if r["id"]=="review.record"]
        self.assertTrue(msgs and "evidence/" in msgs[0],msgs)
    def test_side_item_needs_paper_copy(self):
        # Revision 7: a side item must name the paper's own value and record that
        # submitting it fails; otherwise copying the paper's conclusion online passes.
        r=copy.deepcopy(self.r); c=copy.deepcopy(self.c)
        r["gates"]=[]; r["side_tasks"]=[{"id":"G1","description":"d","field":"y","gold":"g","rule":"r"}]
        write(self.pack/"tests/rubric.json",r); write(self.pack/pg.CONTRACT,c)
        self.reject("design.G1.paper_copy","design")
        c["items"][1]["paper_copy"]={"value":"paper reports 12","fails":True,
            "evidence":{"path":"authoring/source.txt","sha256":pg.sha(self.pack/"authoring/source.txt")}}
        write(self.pack/pg.CONTRACT,c)
        self.assertFalse(any("paper_copy" in x["id"] for x in self.failures("design")))
    def _method(self):
        # Revision 14: a method task carries a method block and a performance panel.
        c=copy.deepcopy(self.c)
        c["task_kind"]="method"
        c["method"]={"deliverable":{"kind":"per_instance_table","rows":1000,"key":"cell_id"},
            "hidden_draws":[{"path":"tests/private/draw1.csv","sha256":"0"*64,"placement":"hard side within family","seed_sha256":"1"*64}],
            "family_statement":"The grading input is another draw from the same family.",
            "instances":{"G1":{"unit":"cell","denominator":1000}},
            "tradeoff_pairs":[["G1","G2"]],"panel":"authoring/evidence/performance_panel.json"}
        c.setdefault("tolerance_basis",{}).update({"sigma_c":0.01,"sigma_b":0.02,"draws":1,"alpha_per_draw":0.025})
        panel={"correct":[{"name":"R1","author_run_id":"a1","seeds_passed":9,"seeds_total":10},
                          {"name":"R2","author_run_id":"a2","seeds_passed":10,"seeds_total":10}],
               "baselines":[{"name":"null","kind":"null","seeds_failed":10,"seeds_total":10,"per_draw_failed":[True]},
                            {"name":"tuned","kind":"oracle_tuned","seeds_failed":9,"seeds_total":10,"fails_only":"G1"},
                            {"name":"textbook","kind":"textbook","seeds_failed":10,"seeds_total":10,"fails_only":"G2"},
                            {"name":"obvious","kind":"obvious","seeds_failed":2,"seeds_total":10}],
               "separation":{"threshold_ok":True,"gap_ok":True,"reference_margin_sigma":1.4}}
        write(self.pack/pg.CONTRACT,c); write(self.pack/"authoring/evidence/performance_panel.json",panel)
        return c,panel
    def method_failures(self,stage):
        return [r for r in self.failures(stage) if r["id"].startswith("method.")]
    def test_method_block_and_panel_pass(self):
        self._method()
        self.assertEqual(self.method_failures("design"),[])
        self.assertEqual(self.method_failures("evidence"),[])
    def _empirical_panel(self):
        _, panel = self._method()
        panel["separation"]["threshold_ok"] = False
        panel["separation"]["gap_ok"] = False
        write(self.pack / "authoring/evidence/performance_panel.json", panel)
        folder_scratch = tempfile.TemporaryDirectory()
        self.addCleanup(folder_scratch.cleanup)
        root = Path(folder_scratch.name)
        config = self.pack / "task.toml"
        config.write_text(config.read_text().replace("synthetic-pipeline-fixture", "test/synthetic-pipeline-fixture"))
        (self.pack / "tests/test.sh").write_text("# synthetic test entrypoint\n")
        cases = []
        scores = {"reference": (0.88, 0.89), "independent": (0.86, 0.70),
                  "baseline": (0.15, 0.20)}
        for method, values in scores.items():
            for draw, measured in zip(("delivery", "validation"), values):
                folder = root / method / draw
                passed = measured >= 0.8
                metric = {"measured": measured, "threshold": 0.8}
                write(folder / "details.json", {
                    "complete_success": int(passed), "failed_gates": [] if passed else ["G1"],
                    "items": {"G1": {**metric, "status": "pass" if passed else "fail"}},
                })
                write(folder / "ctrf.json", {"results": {"summary": {"tests": 1, "passed": int(passed),
                    "failed": int(not passed)}, "tests": [{"name": "G1", "extra": metric,
                    "status": "passed" if passed else "failed"}]}})
                (folder / "reward.txt").write_text(f"{int(passed)}\n")
                cases.append({"method": method, "draw": draw, "directory": str(folder.relative_to(root)),
                    "sha256": {name: pg.sha(folder / name) for name in ("reward.txt", "details.json", "ctrf.json")}})
        from harbor.models.task.task import Task
        record = {"schema_version": 1, "task_checksum": Task(str(self.pack)).checksum,
                  "scorer_sha256": {name: pg.sha(self.pack / name)
                                    for name in ("tests/test.sh", "tests/checks.py")},
                  "rationale": "Synthetic comparison covers both declared draws.",
                  "limitations": "One observed false negative in the independent method.",
                  "methods": {"reference": {"role": "reference"},
                              "independent": {"role": "independent", "structural_difference": "Different estimator."},
                              "baseline": {"role": "baseline"}},
                  "delivery_draws": ["delivery"], "draws": ["delivery", "validation"],
                  "criteria": {"G1": {"comparison": ">=", "threshold": 0.8}}, "runs": cases}
        path = root / "empirical_calibration.json"
        write(path, record)
        return path, record

    def test_empirical_calibration_is_available_without_sigma_pass(self):
        path, _ = self._empirical_panel()
        self.assertIn("method.panel.separation", {r["id"] for r in self.method_failures("evidence")})
        rows = pg.audit(self.pack, "evidence", calibration=path)
        self.assertFalse([r for r in rows if r["id"].startswith("method.") and not r["ok"]])

    def test_empirical_calibration_rejects_missing_failed_draw(self):
        path, record = self._empirical_panel()
        record["runs"].remove(next(r for r in record["runs"]
            if (r["method"], r["draw"]) == ("independent", "validation")))
        write(path, record)
        rows = pg.audit(self.pack, "calibration", calibration=path)
        self.assertTrue(any(not row["ok"] for row in rows), rows)

    def test_empirical_calibration_rejects_mismatched_threshold_and_report_hash(self):
        path, record = self._empirical_panel()
        record["criteria"]["G1"]["threshold"] = 0.75
        write(path, record)
        self.assertTrue(any(not row["ok"] for row in pg.audit(self.pack, "calibration", calibration=path)))
        record["criteria"]["G1"]["threshold"] = 0.8
        (path.parent / record["runs"][0]["directory"] / "reward.txt").write_text("0\n")
        write(path, record)
        self.assertTrue(any(not row["ok"] for row in pg.audit(self.pack, "calibration", calibration=path)))

    def test_empirical_review_requires_record_binding(self):
        path, _ = self._empirical_panel()
        rows = pg.audit(self.pack, "review", calibration=path)
        self.assertTrue(any(row["id"] == "review.calibration" and not row["ok"] for row in rows))
        self.rev["calibration_sha256"] = pg.sha(path)
        write(self.pack / pg.REVIEW, self.rev)
        # The synthetic review changes a Harbor package file. Real reviews and
        # calibration are both external, so adding the binding does not do so.
        rows = pg.audit(self.pack, "review", calibration=path)
        self.assertTrue(any(row["id"] == "review.calibration" and row["ok"] for row in rows))

    def test_empirical_accuracy_tolerance_uses_matching_observed_error(self):
        c = copy.deepcopy(self.c)
        calibration = self.pack / "authoring/accuracy_calibration.json"
        record = {"basis": "empirical", "source": "Published method validation",
                  "rationale": "Counting accuracy within the specified conditions",
                  "max_error": 0.5, "kind": "absolute", "units": "count"}
        write(calibration, record)
        c["items"][0]["tolerance"] = {"kind": "absolute", "value": 1, "basis": "empirical",
                                        "calibration": ref(calibration, self.pack)}
        write(self.pack / pg.CONTRACT, c)
        ids = [row["id"] for row in self.failures("evidence") if row["id"].startswith("design.CJ.")]
        self.assertEqual(ids, [])
        record["max_error"] = 1.5
        write(calibration, record)
        c["items"][0]["tolerance"]["calibration"] = ref(calibration, self.pack)
        write(self.pack / pg.CONTRACT, c)
        self.reject("design.CJ.calibration_value", "evidence")

    def test_method_block_missing_fields_fails(self):
        c,_=self._method(); del c["method"]["family_statement"]; c["method"]["hidden_draws"]=[]
        write(self.pack/pg.CONTRACT,c)
        ids={r["id"] for r in self.method_failures("design")}
        self.assertTrue({"method.family","method.draws"}<=ids,ids)
    def test_method_panel_obvious_is_prediction_only(self):
        # Revision 17: an obvious method that passes most seeds is recorded, not a failure.
        self._method()
        self.assertEqual(self.method_failures("evidence"),[])
    def test_method_panel_without_wrong_side_baseline_fails(self):
        _,panel=self._method(); panel["baselines"]=[b for b in panel["baselines"] if b["kind"]!="textbook"]
        write(self.pack/"authoring/evidence/performance_panel.json",panel)
        ids={r["id"] for r in self.method_failures("evidence")}
        self.assertTrue({"method.panel.baselines","method.panel.tradeoff.G1.G2"}<=ids,ids)
    def test_method_panel_baseline_that_passes_fails(self):
        _,panel=self._method(); panel["baselines"][2]["seeds_failed"]=3
        write(self.pack/"authoring/evidence/performance_panel.json",panel)
        self.assertIn("method.panel.baseline_fail",{r["id"] for r in self.method_failures("evidence")})
    def test_method_working_point_tuned_baseline_may_pass(self):
        # Revision 21: on a working-point task the truth-tuned baseline is recorded, not required to fail,
        # and the reference pass interval replaces the gap inequality.
        c,panel=self._method(); c["method"]["working_point"]=True
        panel["baselines"][1]["seeds_failed"]=0
        panel["separation"]={"threshold_ok":True,"reference_margin_sigma":0.8,
                             "reference_pass_interval":{"parameter":"ratio","low":0.78,"high":0.88}}
        write(self.pack/pg.CONTRACT,c); write(self.pack/"authoring/evidence/performance_panel.json",panel)
        self.assertEqual(self.method_failures("evidence"),[])
    def test_method_working_point_needs_pass_interval(self):
        c,panel=self._method(); c["method"]["working_point"]=True
        panel["separation"]={"threshold_ok":True,"reference_margin_sigma":0.8}
        write(self.pack/pg.CONTRACT,c); write(self.pack/"authoring/evidence/performance_panel.json",panel)
        self.assertIn("method.panel.separation",{r["id"] for r in self.method_failures("evidence")})
    def test_method_non_working_point_tuned_baseline_must_fail(self):
        _,panel=self._method(); panel["baselines"][1]["seeds_failed"]=0
        write(self.pack/"authoring/evidence/performance_panel.json",panel)
        self.assertIn("method.panel.baseline_fail",{r["id"] for r in self.method_failures("evidence")})
    def _analysis(self):
        # Revision 19: a form-five task carries an analysis block; no planted trap.
        c=copy.deepcopy(self.c)
        c["task_kind"]="analysis"
        run=self.pack/"authoring/evidence/wrong_paths.json"
        write(run,{"synthetic":"wrong-path fixture"})
        ev=ref(run,self.pack)
        c["analysis"]={"expertise":"synthetic: three steps each need a domain convention",
            "steps":[{"id":"s1","name":"qc","expertise":"e"},{"id":"s2","name":"correct","expertise":"e"},
                     {"id":"s3","name":"infer","expertise":"e"}],
            "q_score":{"score":4,"tier":"B","items":["+2 no runnable reference","+2 correlated units"]},
            "units":12,"uniqueness":"legal readings spread 0.3W",
            "error_paths":[{"item":"CJ","step":"s2","kind":"missed_correction","mistake":"skip step 2",
                            "source":"software default","delta_over_W":3.0,"evidence":ev},
                           {"item":"G1","step":"s3","kind":"domain_default","mistake":"textbook default",
                            "source":"textbook","delta_over_W":2.4,"evidence":ev}]}
        write(self.pack/pg.CONTRACT,c)
        return c
    def analysis_failures(self,stage):
        return [r for r in self.failures(stage) if r["id"].startswith("analysis.")]
    def test_analysis_block_passes(self):
        self._analysis()
        self.assertEqual(self.analysis_failures("design"),[])
        self.assertEqual(self.analysis_failures("evidence"),[])
    def test_analysis_one_gate_past_the_gap_is_enough(self):
        # Revision 20: one gating item with a wrong path >= 2.1W (m <= 5) suffices.
        c=self._analysis(); c["analysis"]["error_paths"][1]["delta_over_W"]=1.8
        write(self.pack/pg.CONTRACT,c)
        self.assertEqual(self.analysis_failures("design"),[])
    def test_analysis_needs_some_gate_past_the_gap(self):
        c=self._analysis()
        for p in c["analysis"]["error_paths"]: p["delta_over_W"]=1.8
        write(self.pack/pg.CONTRACT,c)
        self.assertEqual({r["id"] for r in self.analysis_failures("design")},{"analysis.gap"})
    def test_analysis_gap_grows_with_gate_count(self):
        # m = 8 gating items puts the gap at 2.2W, so 2.15W no longer clears it.
        c=self._analysis()
        for p in c["analysis"]["error_paths"]: p["delta_over_W"]=2.15
        c["tolerance_basis"]={"m":8}
        write(self.pack/pg.CONTRACT,c)
        self.assertEqual({r["id"] for r in self.analysis_failures("design")},{"analysis.gap"})
    def test_analysis_rejects_tier_c_few_units_and_steps(self):
        c=self._analysis()
        c["analysis"]["q_score"]={"score":2,"tier":"C"}; c["analysis"]["units"]=4
        c["analysis"]["steps"]=c["analysis"]["steps"][:2]
        write(self.pack/pg.CONTRACT,c)
        ids={r["id"] for r in self.analysis_failures("design")}
        self.assertTrue({"analysis.q_score","analysis.units","analysis.steps","analysis.error_path.1"}<=ids,ids)
    def test_analysis_tier_must_match_score(self):
        c=self._analysis(); c["analysis"]["q_score"]={"score":2,"tier":"B"}
        write(self.pack/pg.CONTRACT,c)
        self.assertIn("analysis.q_score",{r["id"] for r in self.analysis_failures("design")})
    def test_analysis_wrong_path_needs_evidence_after_design(self):
        c=self._analysis(); del c["analysis"]["error_paths"][0]["evidence"]
        write(self.pack/pg.CONTRACT,c)
        self.assertEqual(self.analysis_failures("design"),[])
        self.assertIn("analysis.error_path.0.evidence",{r["id"] for r in self.analysis_failures("evidence")})
    def test_quantity_task_without_analysis_block_is_unaffected(self):
        self.assertEqual([r for r in self.failures("review") if r["id"].startswith("analysis.")],[])
    def test_empty_contract_fails_closed(self):
        write(self.pack/pg.CONTRACT,{})
        self.reject("design.contract.nonempty","design")
    def test_empty_rubric_fails_closed(self):
        write(self.pack/"tests/rubric.json",{})
        self.reject("rubric.nonempty","design")
    def test_duplicate_field_ownership_fails(self):
        self.c["items"][1]["owns"]=["x"];write(self.pack/pg.CONTRACT,self.c)
        self.reject("owner.x","design")
    def test_cycle_fails(self):
        self.c["items"][0]["depends_on"]=["G1"];write(self.pack/pg.CONTRACT,self.c)
        self.reject("anchored","design")
    def test_downstream_reference_double_count_fails(self):
        self.c["items"][1]["comparison"]="truth";write(self.pack/pg.CONTRACT,self.c)
        self.reject("no_duplicate_truth","design")
    def test_basis_placeholder_and_missing_evidence_fail(self):
        self.c["items"][0]["basis"]={"source":"paper","reason":"because"}
        write(self.pack/pg.CONTRACT,self.c);self.reject("basis_evidence","design")
    def test_changed_scientific_source_fails(self):
        (self.pack/"authoring/source.txt").write_text("changed source")
        self.reject("basis_evidence","design")
    def test_missing_denominator_fails(self):
        self.c["missing_policies"][0]["denominator"]=""
        write(self.pack/pg.CONTRACT,self.c);self.reject("denominator","design")
    def test_unhandled_set_aside_fails(self):
        self.c["missing_policies"]=self.c["missing_policies"][:-1]
        write(self.pack/pg.CONTRACT,self.c);self.reject("missing.action.set_aside","design")
    def test_empty_allowed_actions_is_a_claim_not_a_gap(self):
        # A pack that permits no discard has nothing to give a rule for. The
        # list must still be present, but it needs no allowed_action policy.
        self.c["missing_policies"]=[p for p in self.c["missing_policies"] if p.get("scenario")!="allowed_action"]
        self.c["allowed_actions"]=[]
        write(self.pack/pg.CONTRACT,self.c)
        self.assertEqual([r for r in self.failures("design") if r["id"].startswith("missing.")],[])
    def test_named_action_without_rule_still_fails(self):
        self.c["missing_policies"]=[p for p in self.c["missing_policies"] if p.get("scenario")!="allowed_action"]
        write(self.pack/pg.CONTRACT,self.c);self.reject("missing.action.set_aside","design")
    def test_missing_nonfinite_policy_fails(self):
        self.c["missing_policies"]=[p for p in self.c["missing_policies"] if p["scenario"]!="nonfinite"]
        write(self.pack/pg.CONTRACT,self.c);self.reject("missing.coverage.nonfinite","design")
    def test_tolerance_requires_independent_evidence(self):
        self.c["items"][0]["tolerance"]={"kind":"absolute","value":1e-6}
        write(self.pack/pg.CONTRACT,self.c);self.reject("calibration","evidence")
    def _representation(self,error,value=1e-6,decimals=6):
        # A coordinate restore is a permutation of the stored centroids, so no
        # second implementation exists to measure. The tolerance there has to be
        # justified by the written form instead, and that record must not wear
        # the two-implementation fields.
        path=self.pack/"authoring/evidence/coord.json"
        write(path,{"kind":"absolute","units":"count","basis":"representation","decimals":decimals,
                    "statement_rule":"at least 6 decimals","max_error":error,"detail":"rounding"})
        self.c["items"][0]["tolerance"]={"kind":"absolute","value":value,
            "calibration":ref(path,self.pack),"basis":"representation"}
        write(self.pack/pg.CONTRACT,self.c)
    def test_representation_tolerance_without_two_implementations_passes(self):
        self._representation(error=5e-7)
        self.assertEqual([r for r in self.failures("evidence") if ".CJ." in r["id"] or r["id"].endswith(".CJ")
                          or r["message"].startswith("CJ:")],[])
    def test_representation_rounding_beyond_the_tolerance_fails(self):
        # The statement's 6 decimals allow up to 5e-7; a 9e-7 move is not the
        # statement's text form and cannot ride on a representation basis.
        self._representation(error=9e-7,value=1e-6)
        self.reject("representation_bound","evidence")
    def test_representation_without_decimals_fails(self):
        self._representation(error=5e-7)
        cal=json.loads((self.pack/"authoring/evidence/coord.json").read_text())
        del cal["decimals"]
        write(self.pack/"authoring/evidence/coord.json",cal)
        self.c["items"][0]["tolerance"]["calibration"]=ref(self.pack/"authoring/evidence/coord.json",self.pack)
        write(self.pack/pg.CONTRACT,self.c)
        self.reject("representation","evidence")
    def test_isolated_case_cannot_light_two_items(self):
        # B is declared isolated: it owns y and nothing depends on it. A second
        # failure means an unrelated item was dragged in, which is the defect.
        self.rec["cases"][4]["failed"]=["CJ","G1"];write(self.pack/"authoring/matrix.json",self.rec)
        self.assertTrue(any(r["id"].startswith("matrix.") and "isolated" in r["message"]
                            for r in self.failures("evidence")),self.failures("evidence"))
    def test_propagated_case_may_light_downstream(self):
        # A mutates CJ's own field; CJ is upstream of G1. Failing both is
        # legitimate propagation, and the expectation is the dependency closure.
        self.r["negative_matrix"]["cases"][3]["expect_failed"]=["CJ","G1"]
        write(self.pack/"tests/rubric.json",self.r)
        self.rec["cases"][3].update(failed=["CJ","G1"],reward=0)
        self.rec["design_sha256"]=pg.design_hash(self.pack)
        write(self.pack/"authoring/matrix.json",self.rec)
        self.rev["design_sha256"]=pg.design_hash(self.pack)
        self.rev["matrix_sha256"]=pg.sha(self.pack/"authoring/matrix.json")
        write(self.pack/pg.REVIEW,self.rev)
        self.assertEqual([r for r in self.failures("evidence") if "case A" in r["message"]],[])
    def test_propagated_failure_outside_the_closure_fails(self):
        # A mutates CJ. If G1 does not depend on CJ, a G1 failure is not
        # propagation and must be refused: the rubric's own upstream map is what
        # decides reachability, so removing the edge there is the test.
        self.r["negative_matrix"]["cases"][3].update(expect_failed=["CJ","G1"],**{"class":"propagated"})
        self.r["evaluation"]["upstream"]={}
        self.rec["cases"][3].update(failed=["CJ","G1"],reward=0)
        write(self.pack/"tests/rubric.json",self.r);write(self.pack/"authoring/matrix.json",self.rec)
        rows=[r for r in pg.audit(self.pack,"evidence") if not r["ok"] and "case A" in r["message"]]
        self.assertTrue(any("downstream of" in r["message"] for r in rows),rows)
    def test_combo_catches_suppressed_downstream_failure(self):
        self.rec["cases"][5]["failed"]=["CJ"];write(self.pack/"authoring/matrix.json",self.rec)
        self.reject("AB.combined","evidence")
    def test_combo_is_required(self):
        self.r["negative_matrix"]["cases"]=[c for c in self.r["negative_matrix"]["cases"] if c["id"]!="AB"]
        write(self.pack/"tests/rubric.json",self.r);self.reject("matrix.combined.any","evidence")
    def test_combo_not_applicable_without_dependency_edges(self):
        # Revision 17: with no declared upstream edge there is no
        # upstream/downstream pair to show, so combined.any passes vacuously
        # (single-judgement tasks such as 0293 have only independent items).
        self.r["negative_matrix"]["cases"]=[c for c in self.r["negative_matrix"]["cases"] if c["id"]!="AB"]
        self.r["evaluation"]["upstream"]={}
        write(self.pack/"tests/rubric.json",self.r)
        self.assertFalse(any(r["id"]=="matrix.combined.any" for r in self.failures("evidence")),
                         [r for r in self.failures("evidence") if "combined" in r["id"]])
    def test_missing_policy_requires_executed_fixture(self):
        self.c["missing_policies"][0]["case_id"]="absent";write(self.pack/pg.CONTRACT,self.c)
        self.reject("missing.P0.executed","evidence")
    def test_output_threshold_must_match_contract(self):
        p=self.pack/"authoring/runs/O/details.json";d=pg.obj(p);d["items"]["CJ"]["threshold"]=999;write(p,d)
        self.reject("O.CJ.threshold","evidence")
    def test_bad_ctrf_is_not_presence_only(self):
        write(self.pack/"authoring/runs/O/ctrf.json",{})
        self.reject("O.reports","evidence")
    def test_ctrf_measurements_must_match_details(self):
        p=self.pack/"authoring/runs/O/ctrf.json"; c=pg.obj(p)
        c["results"]["tests"][0]["message"]=json.dumps({"measured":{"mismatches":99},"threshold":{"mismatches":0}})
        write(p,c);self.reject("O.CJ.ctrf_values","evidence")
    def test_missing_cannot_be_disguised_as_zero(self):
        self.rec["cases"][6]["measured"]["CJ"]["measured"]={"missing_count":0}
        write(self.pack/"authoring/matrix.json",self.rec)
        self.reject("missing.P0.CJ.values","evidence")
    def test_fake_missing_marker_cannot_bypass_threshold(self):
        p=self.pack/"authoring/runs/O/details.json"; d=pg.obj(p)
        d["items"]["CJ"].update(measured={"missing":[]},threshold={"missing_count":0})
        write(p,d);self.reject("O.CJ.threshold","evidence")
    def test_launcher_preflight_requires_frozen_materials_after_review(self):
        launcher=Path(pg.__file__).resolve().parents[2]/"experiments/tools/run_eval.sh"
        if not launcher.is_file(): self.skipTest("project launcher not installed with standalone skill")
        for stage in ("qwen1", "qwen2", "qwen3", "opus1", "opus2", "opus3", "astra1"):
            with self.subTest(stage=stage):
                result = subprocess.run(
                    ["bash", str(launcher), str(self.pack), stage, "--preflight-only"],
                    capture_output=True, text=True, env={**os.environ, "SCI_REVIEW_MATERIALS": ""},
                )
                self.assertEqual(result.returncode, 65, result.stdout + result.stderr)
                self.assertIn("SCI_REVIEW_MATERIALS", result.stderr)
    def test_launcher_blocks_stale_review_before_launch(self):
        launcher=Path(pg.__file__).resolve().parents[2]/"experiments/tools/run_eval.sh"
        if not launcher.is_file(): self.skipTest("project launcher not installed with standalone skill")
        self.rev["design_sha256"]="old";write(self.pack/pg.REVIEW,self.rev)
        for stage in ("qwen1", "qwen2", "qwen3", "opus1", "opus2", "opus3"):
            with self.subTest(stage=stage):
                result = subprocess.run(
                    ["bash", str(launcher), str(self.pack), stage, "--preflight-only"],
                    capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 65, result.stdout + result.stderr)
                self.assertIn("GRADING_NOT_READY", result.stderr)
    def test_editing_checks_invalidates_matrix_and_review(self):
        p=self.pack/"tests/checks.py";p.write_text(p.read_text()+"\n# changed\n")
        self.reject("matrix.current");self.reject("review.current")
    def test_relabeling_case_invalidates_review(self):
        self.r["negative_matrix"]["cases"][3]["single_change"]=False;write(self.pack/"tests/rubric.json",self.r)
        self.reject("review.current")
    def test_old_review_cannot_sign_new_matrix(self):
        self.rec["note"]="new artifact";write(self.pack/"authoring/matrix.json",self.rec)
        self.reject("review.matrix")
    def test_self_review_rejected(self):
        self.rev["reviewer_run_id"]=self.c["author_run_id"];write(self.pack/pg.REVIEW,self.rev)
        self.reject("review.independent")
    def test_pending_science_review_rejected(self):
        self.rev["criteria"]["scientific_basis"]["verdict"]="pending";write(self.pack/pg.REVIEW,self.rev)
        self.reject("review.scientific_basis")
    def test_blocking_issue_rejected(self):
        self.rev["blocking_issues"]=["threshold unsupported"];write(self.pack/pg.REVIEW,self.rev)
        self.reject("review.blockers")
    def test_cli_isolated_and_generated_reports_agree(self):
        out=self.pack/"out.json";md=self.pack/"out.md"
        p=subprocess.run([sys.executable,"-I",str(Path(pg.__file__)),str(self.pack),
                          "--json-out",str(out),"--markdown-out",str(md)],capture_output=True,text=True)
        self.assertEqual(p.returncode,0,p.stderr+p.stdout)
        self.assertTrue(pg.obj(out)["passed"]);self.assertIn("Verdict: PASS",md.read_text())

if __name__=="__main__":
    unittest.main(verbosity=2)
