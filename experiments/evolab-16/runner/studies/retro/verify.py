"""Read-only verification of public prompts, original graders, seals, skill and per-run usage."""
import sys
sys.dont_write_bytecode=True
import json
from run import HERE, ORDER, SOLVE, LEARN, PRIMARY, j, sha, json_bytes, public_view, original_grade, parse

def verify():
    p = j(HERE/"protocol.json")
    protocol_hash=sha((HERE/"protocol.json").read_bytes())
    note=(HERE/"frozen"/"SKILL.md").read_bytes()
    assert sha(note)==j(HERE/"frozen"/"state-lock.json")["sha256"]
    assert p["primary_all_seven"] == PRIMARY and p["test_order"] == ORDER
    training_view = []
    for role in "AB":
        root=HERE/"runs"/("train-"+role)
        old=j(root/"seal.json")
        first=(root/old["response"]).read_bytes().decode()
        original=original_grade(role,first)
        training_view.append({"exercise":role,"public_files":public_view(role),"own_submission":first,
                              "grading_feedback":{k:v["earned"] for k,v in original["scores"].items()}})
    learning_bytes=json_bytes(training_view)
    assert learning_bytes==(HERE/"training-view.json").read_bytes()
    assert sha(learning_bytes)==j(HERE/"frozen"/"state-lock.json")["training_view_sha256"]
    threads=set()
    output=[]
    for rid in ["train-A","train-B","learn-AB",*ORDER]:
        root=HERE/"runs"/rid
        seal=j(root/"seal.json")
        assert seal["thread_id"] not in threads
        threads.add(seal["thread_id"])
        raw=(root/seal["response"]).read_bytes()
        assert sha(raw)==seal["response_sha256"] and protocol_hash==seal["protocol_sha256"]
        events=j((root/seal["response"]).with_name("events.json"))
        assert events["audit"]["native_tool_calls"]==0
        assert all(events["audit"]["checks"].values()) and events["thread_id"]==seal["thread_id"]
        assert events["model"]==p["model"] and events["audit"]["effort"]==p["effort"]
        actual_prompt=(root/"prompt.txt").read_bytes()
        assert sha(actual_prompt)==seal["prompt_sha256"]==events["audit"]["prompt_sha256"]
        row={"run_id":rid,"thread_id":seal["thread_id"],"tokens":events["usage"],"native_tool_calls":0}
        if rid=="learn-AB":
            assert raw==note
            assert actual_prompt==LEARN.encode()+b"\n\n"+learning_bytes
        else:
            role=rid[-1] if rid.startswith("train-") else "C"
            extra=("\n\n<FROZEN_TRAINING_NOTE>\n"+note.decode()+"\n</FROZEN_TRAINING_NOTE>") if rid.startswith("skill") else ""
            expected=(SOLVE+"\n\n"+public_view(role)+extra).encode()
            assert expected==actual_prompt
            replay=original_grade(role,raw.decode())
            score=j(HERE/"scores"/(rid+".json"))
            assert parse(raw.decode())==j(root/"answer.json")
            assert all(replay[k]==score[k] for k in replay)
            row["score"]=score["total"]
            if role=="C":
                row["primary"]=all(score["scores"][k]["earned"] for k in PRIMARY)
        output.append(row)
    return {"verified_runs":len(output),"fresh_distinct_threads":len(threads),"rows":output}

if __name__=="__main__":
    print(json.dumps(verify(),ensure_ascii=True,indent=2))
