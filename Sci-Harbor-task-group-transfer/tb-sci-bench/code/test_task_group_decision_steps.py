import argparse
from pathlib import Path
import tempfile
import unittest

import task_group as tg


class DecisionStepTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.design = self.root/"design.json"
        self.protocol = self.root/"protocol.json"
        data = self.root/"input.tsv"
        data.write_text("group\tmeasured\ncase\t2\ncontrol\t0\n", encoding="utf8")
        fields = {"effect":["effect"],"control":["control"]}
        tasks = [{"id":i,"role":role,"pack":i,"authoring_requirement":"Classify observed groups."}
                 for i,role in (("A","train"),("B","train"),("C","test"))]
        training = [("effect","A"),("control","B")]
        coverage = [{"score_point":p,"train_task":i,"test_task":"C","train_evidence":"input.tsv",
                     "method":"compare observations","reassess":"new groups"} for p,i in training]
        tg.write(self.design,{"group_id":"probe","usage":"development","decision_step_version":1,
                              "tasks":tasks,"coverage":coverage})
        self.steps = {}
        for role,point,slice_name in (("a","effect","case"),("b","control","control")):
            self.steps[role] = {"judgment":point,"conclusion_field":point,"decision_labels":["high","low"],
                "full":f"\"group\"='{slice_name}'","skip":"1=1","skip_reason":"Use the pooled observations.",
                "visibility":{"table":"obs","observed_columns":["group","measured"],"supplied_column":point,
                              "supplied_values":["high","low"],"reason":"Look for precomputed classes."}}
        self.config = {"public_root":".","tables":{"obs":"input.tsv"},"file_sha256":{"input.tsv":tg.digest(data)},
                       "sqlite_vm_steps":5000,"steps":self.steps,"sql_template":"""
            SELECT json_object('effect', CASE WHEN (SELECT avg(measured) FROM obs WHERE {{a}})>1 THEN 'high' ELSE 'low' END,
                               'control',CASE WHEN (SELECT avg(measured) FROM obs WHERE {{b}})<1 THEN 'low' ELSE 'high' END)
        """}
        gold = {"effect":"high","control":"low"}
        self.spec = {"scope":"test","training":{"a":"A","b":"B"},"points":{"a":"effect","b":"control"},
            "core_fields":fields,"allowed_fields":fields,"expected":gold,
            "baseline_scoring":{"scope":"test","required_fields":fields},
            "submissions":{"reference":gold,"a_wrong":dict(gold,effect="low"),"b_wrong":dict(gold,control="high"),
                           "copy_conclusion":dict(gold,control="high")},"decision_steps":self.config}

    def audit(self):
        tg.write(self.protocol,{"version":1,"baseline_sha256":tg.digest(self.design),"tasks":{"C":self.spec}})
        return tg.screened_audit(self.design,self.protocol,None)

    def test_distinct_omissions_change_only_the_corresponding_conclusion(self):
        result = self.audit()
        self.assertEqual(result["status"],"ready_for_blind_pilot")
        task = result["decision_step_screen"]["tasks"]["C"]
        self.assertEqual(task["answers"]["skip_a"],{"effect":"low","control":"low"})
        self.assertEqual(task["answers"]["skip_b"],{"effect":"high","control":"high"})
        self.assertTrue(all(v["status"]=="distinguished" for v in task["steps"].values()))

    def test_reference_group_provided_and_ineffective_omission_block_prepare(self):
        self.steps["a"]["skip"] = "measured > 0"
        self.steps["b"]["visibility"].update(supplied_column="group",supplied_values=["case","control"])
        result = self.audit()
        self.assertEqual(result["status"],"reselect_decision_steps")
        self.assertEqual([v["status"] for v in result["decision_step_screen"]["tasks"]["C"]["steps"].values()],
                         ["not_distinguished","supplied_by_input"])
        target = self.root/"unbuilt"
        with self.assertRaisesRegex(ValueError,"公开表"):
            tg.prepare(argparse.Namespace(design=self.design,probe_protocol=self.protocol,output=target))
        self.assertFalse(target.exists())

    def test_missing_evidence_and_execution_failures_do_not_pass(self):
        self.steps["a"]["skip"] = "absent_column > 0"
        self.assertEqual(self.audit()["status"],"pending_decision_steps")
        self.steps["a"]["skip"] = "1=1"
        self.steps["a"]["full"] = "0=1"
        self.assertFalse(self.audit()["decision_step_screen"]["tasks"]["C"]["reference_verified"])
        self.config["file_sha256"]["input.tsv"] = "0"*64
        with self.assertRaisesRegex(ValueError,"public input changed"):
            self.audit()
        del self.spec["decision_steps"]
        self.assertEqual(self.audit()["status"],"pending_decision_steps")
