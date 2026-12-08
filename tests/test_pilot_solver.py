"""Check the bundled adapter with a deterministic model transport and the real public-data tools."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PilotSolverTest(unittest.TestCase):
    def test_real_public_broker_and_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            work=Path(tmp)
            public=work/"public"
            public.mkdir()
            (public/"task.md").write_text("count records",encoding="utf-8")
            (public/"samples.csv").write_text("a\n1\n2\n",encoding="utf-8")
            code = """
import sys, json
from unittest.mock import patch
import local_model, pilot_solver
class Model:
    model='gpt-5.6-luna'
    preflight={'model':model,'history_turns':0}
    def __enter__(self): return self
    def __exit__(self,*exc): pass
    def turn(self,prompt,timeout):
        if prompt.startswith('Independently'):
            assert 'task.md' in prompt
            return {'text':json.dumps({'action':'query','sql':'select count(*) as n from samples'})}
        assert '2' in prompt
        return {'text':json.dumps({'action':'submit','report':'Two records.'})}
with patch.object(local_model,'Session',return_value=Model()) as constructor:
    pilot_solver.main()
    constructor.assert_called_once_with(model='gpt-5.6-luna',development_model=True)
"""
            answer=work/"answer"
            result=subprocess.run([sys.executable,"-B","-c",code,"--public",str(public),"--model","gpt-5.6-luna",
                    "--conditions","public-sql-v1-medium-6x900","--session","dev","--answer",str(answer)],
                    cwd=work,env=dict(os.environ,PYTHONPATH=str(ROOT/"engine")),capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(answer.read_text().strip(),"Two records.")
            actions=json.loads((work/"answer.trace/actions.json").read_text())
            self.assertEqual([a["action"] if isinstance(a["action"],str) else a["action"]["action"] for a in actions],
                             ["query","submit"])
