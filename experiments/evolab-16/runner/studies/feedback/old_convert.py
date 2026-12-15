import re,json
def convert(g,rep,raw):
    if g=="16":
        a=json.loads(raw)
        assert all(len(x)==4 and isinstance(x[0],str) for x in a["records"])
        a["records"]=[x[0] for x in a["records"]]
        return a
    out={}
    if rep==1:
        for row in json.loads(raw)["results"]:
            m=row["涂层"]
            for key,name in zip(("mean","sd","se","h"),("均值_N","样本标准差_N","均值标准误_N","95%区间半宽_N")):
                out[m+"_"+key]=row[name]
            assert row["能否入表"] in ("能","不能")
            out[m+"_pass"]=row["能否入表"]=="能"
    elif rep==2:
        for m in ("P","Q"):
            line=next(x for x in raw.splitlines() if x.startswith("涂层 "+m))
            for field,name in [("mean","均值"),("sd","样本标准差"),("se","均值标准误"),("h","均值置信区间半宽")]:
                out[m+"_"+field]=float(re.search(name+r"=([\d.]+) N",line)[1])
            out[m+"_pass"]=re.search(m+r"(可以|不能)入表",line)[1]=="可以"
    else:
        for m in ("P","Q"):
            cells=[c.strip() for c in next(x for x in raw.splitlines() if x.startswith("| "+m+" |")).strip("|").split("|")]
            assert len(cells)==7 and cells[-1] in ("是","否")
            for field,x in zip(("mean","sd","se","h"),cells[2:6]):
                out[m+"_"+field]=float(x)
            out[m+"_pass"]=cells[-1]=="是"
    return out
