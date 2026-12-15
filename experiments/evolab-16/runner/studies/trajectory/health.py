"""One nonscientific request to confirm the unchanged user's model path."""
import json
from pathlib import Path
import sys
import threading
root=Path(__file__).resolve().parents[1]
old=root.parent/"five12-20261210-7921fe13"
sys.path.insert(0,str(old/"engine/legacy"))
import trial

def main():
    runner=trial.Runner.__new__(trial.Runner)
    runner.root=root/"smoke"
    runner.stop=threading.Event()
    def check(session,p):
        answer=trial.text_turn(session,p,'Reply with only the word READY.',seconds=90)
        if answer.strip().rstrip(".").lower()!="ready":
            raise ValueError("unexpected smoke response")
    a=runner.once("svc-smoke",check)
    session=trial.read_json(a/"session.json")
    trial.save(root/"session-health.json",{"model":session["model"],"effort":session["effort"],
        "account_owner_matched":session["account_owner_matched"],"service":"ready",
        "receipt":trial.sha(a.parent/"seal.json")})
    print("Authenticated server model completed smoke.")
if __name__=="__main__": main()
