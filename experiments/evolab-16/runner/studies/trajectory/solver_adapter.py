"""Frozen transfer: public, brokered solver with replayable execution events.

Add the vetted five12 engine/legacy directory to sys.path before import.
Host code creates a fresh trial.AccountSession for every attempt and retains
trial.Runner.once's account, fault, resume and seal checks.
"""
import json
from pathlib import Path
import sqlite3
import time
from contextlib import contextmanager

import trial
from study import obj, put, submitted_report

STEPS = 6
SECONDS = 900
NOTE_PREFIX = "\nFrozen training note:\n"
PROTOCOL = "public-broker-trajectory-v1"


def _write_event(journal, kind, **fields):
    journal.write(json.dumps(dict(event=kind, utc=trial.now(), **fields),
                             ensure_ascii=False, allow_nan=False) + "\n")
    journal.flush()


def public_prompt(lab, instruction, submission_hint=""):
    if instruction not in lab.docs:
        raise ValueError("entry is not a listed public document")
    packet = {
        "objective_file": instruction,
        "objective": lab.docs[instruction],
        "available_files": sorted(lab.files),
        "csv_tables": dict(sorted(lab.tables.items())),
    }
    prompt = (
        "Complete the scientific objective below using this task's public materials. "
        "You have six decisions including final submission and at most 900 seconds. "
        "The file names and CSV schemas below are an index. The full files and rows "
        "are available through this text broker. You can inspect a file or calculate "
        "from tables by replying with a single JSON object. Examples of the syntax: "
        '{"action":"read","file":"<listed filename>","line":1}, '
        '{"action":"query","sql":"SELECT * FROM table_name LIMIT 8"}. '
        "For the SQL example substitute a real CSV table name; quote identifiers "
        "as needed. SQLite permits read-only queries, aggregates, windows, corr(x,y) "
        "and spearman(x,y). Each result returns up to 80 rows. Paginate or aggregate "
        "when necessary. Blank and NA CSV cells are NULL. For raw files read starts "
        "at a one-based line and returns up to 40 lines; optional offset is the "
        "zero-based character offset within that page. These broker actions execute "
        "for real. The next turn contains the result. You may submit immediately if "
        'ready. Submit {"action":"submit","report":<complete text or JSON object>}. '
        "Include all requested deliverables. A directly returned answer is also "
        "accepted. Choose the approach yourself.\n" + json.dumps(packet, ensure_ascii=False)
    )
    if submission_hint:
        prompt += "\n" + submission_hint
    return prompt


def _read(lab, action):
    file = action.get("file")
    line, offset = action.get("line", 1), action.get("offset", 0)
    if not isinstance(file, str) or file not in lab.files:
        raise ValueError("Use a filename in this public packet")
    if type(offset) != int or offset < 0 or type(line) != int or line < 1:
        raise ValueError("line must start at 1 and offset at 0")
    # Lab enforces its public-directory and link checks on each actual read.
    result = lab.read_lines(file, line)
    if offset or len(result["text"]) == 32000:
        lines = trial.read_public(lab.files[file]).splitlines()
        page = "\n".join(lines[line-1:line+39])
        result["text"] = page[offset:offset+32000]
        result["next_offset"] = offset+32000 if offset+32000 < len(page) else None
    result.update(file=file, offset=offset)
    return result


def _execute(lab, action):
    kind = action.get("action")
    if kind == "read":
        return _read(lab, action)
    if kind == "query":
        sql = action.get("sql")
        if not isinstance(sql, str) or not sql.strip():
            raise ValueError("Supply a read-only SQL query")
        result = lab.query(sql)
        # Tuples become arrays on the agent-facing wire and in replay.
        return json.loads(json.dumps(result, ensure_ascii=False, allow_nan=False))
    raise ValueError("Unsupported action. Use read, query or submit.")


def _broker(lab, action):
    try:
        return _execute(lab, action)
    except (ValueError, sqlite3.Error, OverflowError, TypeError, AttributeError) as exc:
        return {"error": str(exc)[:500]}


@contextmanager
def _public_messages(session, journal):
    """Save completed public agent messages, never private reasoning or auth RPCs."""
    original = getattr(session, "_recv", None)
    if original is None:
        yield
        return

    def recv():
        event = original()
        params = event.get("params", {})
        item = params.get("item") or {}
        if (event.get("method") == "item/completed" and
                params.get("threadId") == session.thread_id and
                item.get("type") == "agentMessage" and isinstance(item.get("text"), str)):
            _write_event(journal, "agent_message", turn_id=params.get("turnId"),
                         phase=item.get("phase"), item_id=item.get("id"), text=item["text"])
        return event
    session._recv = recv
    try:
        yield
    finally:
        session._recv = original


def _submission(text, action):
    # A raw final object (possibly with a following scientific memo) is retained
    # intact. The native scorer is responsible for malformed or missing files.
    if "action" not in action:
        accepted = submitted_report(text, action)
        return text if accepted is None else accepted
    if action.get("action") != "submit":
        return None
    if "report" not in action or action["report"] is None:
        return ""
    report = submitted_report(text, action)
    return report if report is not None else json.dumps(action["report"], ensure_ascii=False)


def preflight_case(public_dir, instruction, submission_hint=""):
    pub = Path(public_dir)
    if pub.name != "public":
        raise ValueError("solver requires exactly the selected public directory")
    lab = trial.Lab(pub)
    try:
        common = public_prompt(lab, instruction, submission_hint)
        if "error" in _broker(lab, {"action":"read", "file":instruction}):
            raise ValueError("cannot read public instruction")
        for denied in ("../private/grade.py", "../runs/other", str(pub.resolve() / instruction),
                       "../.codex/auth.json"):
            if "error" not in _broker(lab, {"action":"read", "file":denied}):
                raise ValueError("public directory boundary check failed")
        for sql in ("ATTACH DATABASE ':memory:' AS other", "SELECT load_extension('unused')",
                    "SELECT * FROM sqlite_master"):
            if "error" not in _broker(lab, {"action":"query", "sql":sql}):
                raise ValueError("public SQL boundary check failed")
        return dict(entry=instruction, public=trial.tree(pub),
                    public_prompt_sha256=trial.text_hash(common))
    finally:
        lab.close()


def solve(label, skill=None, *, public_dir, instruction="instruction.md", submission_hint=""):
    pub = Path(public_dir)
    if pub.name != "public":
        raise ValueError("solver requires exactly the selected public directory")

    def run(session, attempt):
        if skill is not None and not isinstance(skill, str):
            raise ValueError("frozen note must be decoded as UTF-8 text")
        lab = trial.Lab(pub)
        actions = []
        reason = "decision_limit"
        try:
            common = public_prompt(lab, instruction, submission_hint)
            prompt = common if skill is None else common + NOTE_PREFIX + skill
            public_hashes = {key:trial.sha(path) for key,path in lab.files.items()}
            trial.save(attempt/"view.json", dict(
                model=session.model, task=label, common_sha256=trial.text_hash(common),
                skill_sha256=trial.text_hash(skill) if skill is not None else None,
                public_files=public_hashes, steps=STEPS, seconds=SECONDS, protocol=PROTOCOL))
            deadline = time.monotonic()+SECONDS
            with (attempt/"trace.jsonl").open("x", encoding="utf-8", newline="\n") as log, _public_messages(session, log):
                _write_event(log, "public_view", task=label, protocol=PROTOCOL, public_files=public_hashes)
                report = ""
                for step in range(1, STEPS+1):
                    remaining = int(deadline-time.monotonic())
                    if remaining <= 0:
                        reason = "time_limit"
                        break
                    if step == STEPS:
                        prompt += "\nFinal decision: submit your complete answer now."
                    request, response = f"input-{step}.txt", f"response-{step}.json"
                    put(attempt/request, prompt)
                    _write_event(log, "turn_input", step=step, path=request, sha256=trial.sha(attempt/request))
                    try:
                        result = session.turn(prompt, timeout=remaining)
                    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
                        _write_event(log, "turn_fault", step=step, exception_type=type(exc).__name__)
                        raise
                    trial.save(attempt/response, result)
                    _write_event(log, "turn_output", step=step, path=response,
                                 sha256=trial.sha(attempt/response), turn_id=result.get("turn_id"),
                                 usage=result.get("usage"))
                    text = result["text"].strip()
                    action = obj(text)
                    submitted = _submission(text, action)
                    if submitted is not None:
                        reason = "submitted" if submitted else "empty_submission"
                        report = submitted
                        actions.append({"decision":step,"action":"submit"})
                        _write_event(log, "submit", step=step, response=response,
                                     report="report.md", report_text_sha256=trial.text_hash(report))
                        break
                    feedback = _broker(lab, action)
                    item = {"decision":step, "action":action, "response":feedback}
                    actions.append(item)
                    _write_event(log, "tool", **item)
                    prompt = json.dumps({"public_tool_response":feedback, "next_decision":step+1},
                                        ensure_ascii=False)
                put(attempt/"report.md", report+"\n")
                trial.save(attempt/"actions.json", actions)
                _write_event(log, "end", termination=reason, decisions=len(actions),
                             report_sha256=trial.sha(attempt/"report.md"))
            trial.save(attempt/"trace-summary.json", {
                "protocol":PROTOCOL, "termination":reason, "decisions":len(actions),
                "tool_calls":sum(isinstance(a["action"],dict) and a["action"].get("action")
                                 in ("query","read") for a in actions),
                "trace_sha256":trial.sha(attempt/"trace.jsonl")})
            verify_attempt(attempt)
        finally:
            lab.close()
    return run


def verify_attempt(attempt):
    attempt = Path(attempt)
    summary = trial.read_json(attempt/"trace-summary.json")
    if trial.sha(attempt/"trace.jsonl") != summary["trace_sha256"]:
        raise ValueError("trajectory hash differs")
    events = [json.loads(line) for line in (attempt/"trace.jsonl").read_text("utf-8").splitlines()]
    if events[0]["event"] != "public_view" or events[-1]["event"] != "end":
        raise ValueError("missing trace boundary")
    decisions = trial.read_json(attempt/"actions.json")
    if not (len(decisions) == events[-1]["decisions"] == summary["decisions"] <= STEPS):
        raise ValueError("action count differs")
    if trial.sha(attempt/"report.md") != events[-1]["report_sha256"]:
        raise ValueError("submitted artifact differs")
    logged_actions = []
    for event in events:
        if event["event"] == "tool":
            logged_actions.append({k:event[k] for k in ("decision","action","response")})
        elif event["event"] == "submit":
            logged_actions.append({"decision":event["step"],"action":"submit"})
    if logged_actions != decisions or [a["decision"] for a in decisions] != list(range(1,len(decisions)+1)):
        raise ValueError("trajectory actions differ")
    for kind, pattern in (("turn_input","input-{}.txt"), ("turn_output","response-{}.json")):
        rows = [e for e in events if e["event"] == kind]
        if len(rows) != len(decisions):
            raise ValueError("incomplete turn evidence")
        for step, event in enumerate(rows, 1):
            name = pattern.format(step)
            if event["step"] != step or event["path"] != name or event["sha256"] != trial.sha(attempt/name):
                raise ValueError("turn evidence differs")
    return summary


def replay_tools(public_dir, attempt):
    """Recompute observed SQL/read outputs against precisely the sealed public files."""
    attempt = Path(attempt)
    verify_attempt(attempt)
    hashes = trial.read_json(attempt/"view.json")["public_files"]
    if trial.tree(public_dir) != hashes:
        raise ValueError("public packet has changed")
    lab = trial.Lab(public_dir)
    try:
        replayed = 0
        for decision in trial.read_json(attempt/"actions.json"):
            if isinstance(decision["action"],dict):
                if _broker(lab,decision["action"]) != decision["response"]:
                    raise ValueError("tool return differs at decision "+str(decision["decision"]))
                replayed += 1
        return replayed
    finally:
        lab.close()
