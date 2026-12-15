"""Organizer-only checks on an immutable training corpus. Do not feed derived answers to a model."""
import csv,hashlib,io,json,tempfile
from pathlib import Path
from old_convert import convert
import casebook as cb
def read(p):return json.loads(p.read_bytes())
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def check(ok,what):
    if not ok:raise ValueError(what)

# Reviewed against native feedback and actual submitted fields, prior to the new experiment.
# Audited per-submission labels are private input. Never reconstruct them from test results.
CONTENT=read(Path(__file__).resolve().parents[1]/"private"/"reviewed_content.json")
if not isinstance(CONTENT,dict) or not all(isinstance(v,str) and v.strip() for v in CONTENT.values()):
    raise ValueError("Expected a mapping from training ID to reviewed basis")

def normalization(k,rep,raw,files):
    if k in ("01-B","16-B"):
        return (convert(k[:2],rep,raw),"flatten reported coating values and booleans" if k=="01-B" else "extract endpoint IDs from complete rows")
    if k=="06-B" and rep==3:
        a=json.loads(raw)
        check(all(set(row)=={"batch","evidence"} and row["batch"]=="batch_V" for row in a["records"]),k)
        a["records"]=[row["evidence"] for row in a["records"]]
        return a,"extract independently reported evidence IDs"
    if k=="12-A" and rep==3:
        v=json.loads(raw.rstrip()+"}")
        check(v["action"]=="submit",k)
        return v["report"],"close unmatched outer JSON brace and unwrap submit"
    if k=="12-B" and rep==2:
        a=json.loads(raw)
        targets={int(row["season"]) for row in csv.DictReader(io.StringIO(files["resources.csv"]))}
        rows=list(csv.DictReader(io.StringIO(files["broods.csv"])))
        for era in ["early","middle","late"]:
            field="eligible_seasons_"+era
            seq=a[field]
            eligible={int(row["season"]) for row in rows if row["era"]==era}&targets
            check(len(set(seq))==len(seq) and set(seq)==eligible,"IDs not equivalent to counts")
            a[field]=len(seq)
        return a,"use counts of submitted distinct season IDs, checking membership against both public tables"
    return None,None
def label(ident,k,rep,info,raw,original,files):
    full=original["raw"]==original["max"]
    canonical,why=normalization(k,rep,raw,files)
    if canonical is not None:
        check(not full,ident)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp)/"report.md").write_bytes(json.dumps(canonical,ensure_ascii=False).encode())
            grade=cb.score(info,Path(tmp))
        check(grade["raw"]==original["max"],"failed to verify format-only conversion "+ident)
        tag="format_only"
    elif full:
        tag="native_pass"
        grade=original
        why="full native credit"
    else:
        check(ident in CONTENT and isinstance(json.loads(raw),dict),"unresolved "+ident)
        tag="content_error"
        grade=original
        why=CONTENT[ident]
    return dict(category=tag,raw=original["raw"],max=original["max"],verified_raw=grade["raw"],basis=why,
        representation_check=canonical,
        labels=dict(status="success" if full else "failure",
                    graded_scientific_content="fail" if tag=="content_error" else "pass",
                    submission_format="fail" if tag=="format_only" else "pass"))

def derive(source,book,spec):
    labels={}
    lock=read(Path(__file__).parent/"training-source.json")
    for j in spec["training"]:
        key=j["task"]
        ident=j["id"]
        d=source/"train/runs"/ident
        check(sha(d/"seal.json")==lock[ident]["seal"],ident)
        rec=read(d/"seal.json")
        p=d/rec["attempt"]
        for n,h in rec["files"].items():check(sha(p/n)==h,(ident,n))
        path=source/"train/feedback"/(ident+".json")
        check(sha(path)==lock[ident]["score"],ident)
        g=cb.score(book[key],p)
        check(all(g[f]==read(path)[f] for f in ("raw","max","primary")),ident)
        raw=(p/"report.md").read_bytes().decode()
        pub=book[key]["public"]
        files={n.name:n.read_text(encoding="utf-8-sig") for n in pub.glob("*.csv")} if key=="12-B" else {}
        lbl=label(ident,key,j["rep"],book[key],raw,g,files)
        labels[ident]={**j,**lbl,"seal":sha(d/"seal.json"),"answer_sha256":sha(p/"report.md")}
    return labels
