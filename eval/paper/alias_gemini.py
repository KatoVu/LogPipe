import json,time
from logpipe.enrich.llm import get_adapter
from logpipe.eval.alias_eval import PAIRS
P=json.load(open("pairs.json")); a=get_adapter("llm:web:gemini"); print("browser",a.browser,flush=True)
# record None (no usable reply) apart from a real "no"
raw=a._invoke; last={}
def inv(schema,prompt):
    r=raw(schema,prompt); last["r"]=None if r is None else r.model_dump(); last["p"]=prompt; return r
a._invoke=inv
with open("gemini.jsonl","a") as f:
    for rep in range(3):
        for i,p in enumerate(P):
            t=time.time(); last.clear()
            try: v=a.confirm_alias(p["new"].split(),p["old"].split(),[])
            except Exception as e: v=None; last["error"]=f"{type(e).__name__}: {e}"[:300]
            d={"pair":i,"rep":rep,"same":p["same"],"merged":v,"reply":last.get("r"),"error":last.get("error"),"prompt":last.get("p"),"s":round(time.time()-t,1)}
            f.write(json.dumps(d)+"\n"); f.flush(); print(rep,i,p["same"],v,last.get("r"),last.get("error"),d["s"],flush=True)
a.close()
