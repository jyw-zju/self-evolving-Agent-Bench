import argparse
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import development_pilot as pilot
import task_group


class DevelopmentPilotTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        self.root = self.work/"pilot"
        self.pack = self.work/"C"
        self.public = self.pack/"public"
        self.public.mkdir(parents=True)
        self.put(self.public/"task.md","goal")
        self.put(self.pack/"rubric.md","point and guard")
        pilot.publish(self.pack/"points.json",{"p":2,"guard":1})
        self.skill = self.work/"skill.md"
        self.put(self.skill,"generic training experience")
        pilot.freeze(self.args(pack=self.pack,public=self.public,rubric=self.pack/"rubric.md",
                     points=self.pack/"points.json",id="C",model="target",conditions="fixed"))

    def put(self, path, text):
        path.write_text(text,encoding="utf-8")

    def args(self, **kw):
        return argparse.Namespace(pilot=self.root, **kw)

    def add(self, session, p=0, guard=1, cause="scientific", error="miss", skill=False, rev="v1"):
        answer = self.work/(session+".txt")
        self.put(answer,session)
        r = {"model":"target","conditions":"fixed","freeze_sha256":pilot.sha(self.root/"freeze.json"),
             "arm":"skill" if skill else "base","session":session,"answer_sha256":pilot.sha(answer),
             "revision":rev,"grader":"independent","scores":{"p":{"earned":p,"cause":cause,"error_id":error,
             "public_evidence":"task.md","reason":"evidence from answer","decision":"missed design"},
             "guard":{"earned":guard,"cause":"execution","reason":"omitted attachment"}}}
        if skill:
            r["skill_sha256"] = pilot.sha(self.skill)
        path = self.work/(session+".json")
        path.write_text(json.dumps(r),encoding="utf-8")
        pilot.record(self.args(receipt=path,answer=answer,skill=self.skill if skill else None))

    def select(self):
        path = self.work/"targets.json"
        self.put(path,'{"p":"miss"}')
        pilot.target(self.args(targets=path))

    def test_ceiling_then_delivery_only(self):
        self.add("a",p=2)
        self.assertEqual(pilot.assess(self.root)["status"],"ceiling")
        self.add("b",p=2,guard=0)
        self.assertEqual(pilot.assess(self.root)["status"],"review_non_scientific_loss")
        with self.assertRaises(ValueError):
            self.select()

    def test_independent_same_miss_and_specific_gain(self):
        self.add("a",guard=0)
        with self.assertRaises(FileExistsError):
            self.add("a",guard=0)
        self.add("b",error="different",guard=0)
        with self.assertRaises(ValueError):
            self.select()
        self.add("c",guard=0)
        self.select()
        self.add("retest",skill=True)
        result = pilot.assess(self.root)
        self.assertEqual(result["target_delta"],{"p":0})
        self.assertEqual(result["total_delta"],1)
        self.assertEqual(result["training_result"],"inspect_target_misses")
        self.put(self.skill,"revised skill")
        with self.assertRaises(ValueError):
            self.add("bad",p=2,skill=True)
        self.add("retest2",p=2,skill=True,rev="v2")
        self.assertEqual(pilot.assess(self.root,"v2")["target_delta"],{"p":2})
        with self.assertRaises(ValueError):
            self.add("late")
        design = {"tasks":[{"role":"test","id":"C","pack":str(self.pack)},
                           {"role":"train","id":"A","pack":"A"}],"development_pilot":pilot.binding(self.root),
                  "coverage":[{"train_task":"A","score_point":"p"}]}
        pilot.validate_design(design,self.work)
        design["coverage"][0]["score_point"] = "guard"
        with self.assertRaises(ValueError):
            pilot.validate_design(design,self.work)
        self.put(self.pack/"rubric.md","changed tolerance")
        with self.assertRaises(ValueError):
            pilot.assess(self.root)

    def test_draft_reuses_reviewed_lesson_only_on_author_side(self):
        self.add("a",p=2)
        bank = self.work/"private-lessons"
        pilot.lesson(self.args(id="case-note",reviewer="reviewer",rule="check comparable units",bank=bank,revision="v1"))
        out = self.work/"next-c"
        def draft(cmd, **kw):
            self.assertIn("check comparable units",kw["input"])
            self.assertNotIn("baseline_runs",kw["input"])
            (out/"public").mkdir()
            (out/"private").mkdir()
            for file in ("public/task.md","private/points.json","private/rubric.md"):
                self.put(out/file,"draft")
        with patch.object(pilot.subprocess,"run",side_effect=draft):
            pilot.draft_c(self.args(output=out,source=[self.public],author_lesson=[],lesson_bank=bank,codex="codex",model="author"))
        dest = self.work/"stage"
        pilot.stage(self.args(output=dest))
        self.assertEqual(pilot.manifest(dest),pilot.manifest(self.public))

    def test_cli_design_cannot_spend_before_target(self):
        with patch.object(sys,"argv",["task_group.py","design","--source",str(self.public),
             "--output",str(self.work/"design"),"--pack-root",str(self.work/"packs")]), patch.object(
                 task_group.subprocess,"run") as agent:
            self.assertEqual(task_group.main(),2)
            agent.assert_not_called()

    def test_design_receives_bound_evidence_and_previous_target_miss(self):
        self.add("a")
        self.add("b")
        self.select()
        self.add("retest",skill=True)
        output = self.work/"new-design.json"
        def design(cmd, **kw):
            self.assertIn("missed design",kw["input"])
            self.assertIn("remaining_target_misses",kw["input"])
            self.assertIn("retest",kw["input"])
            self.assertIn("Reuse this EXACT frozen C",kw["input"])
            self.put(output,json.dumps({"status":"insufficient","reason":"training source missing","missing":["source"]}))
            return argparse.Namespace(returncode=0)
        with patch.object(sys,"argv",["task_group.py","design","--source",str(self.public),
             "--output",str(output),"--pack-root",str(self.work/"new-packs"),"--project",str(self.work),
             "--pilot",str(self.root),"--after-revision","v1"]),patch.object(task_group.subprocess,"run",side_effect=design):
            self.assertEqual(task_group.main(),0)

    def test_trial_adapter_receives_only_staged_files(self):
        script = self.work/"adapter.py"
        self.put(script,"import argparse\nfrom pathlib import Path\np=argparse.ArgumentParser()\n"
                 "for n in ['public','model','conditions','session','answer']: p.add_argument('--'+n)\na=p.parse_args()\n"
                 "assert [p.name for p in Path(a.public).iterdir()]==['task.md']\nPath(a.answer).write_text('answer')\n")
        pilot.trial(self.args(skill=None,revision="v1",runner=[sys.executable,str(script)]))
        ticket, = (self.root/"trials").glob("*/trial.json")
        self.assertEqual(pilot.read(ticket)["answer_sha256"],pilot.sha(ticket.with_name("answer")))


if __name__ == "__main__":
    unittest.main()
