import json,subprocess,concurrent.futures as cf
P=json.load(open("pairs.json")); schema=json.dumps({"type":"object","properties":{"same_event":{"type":"boolean"}},"required":["same_event"],"additionalProperties":False})
def ask(j):
    i,r=j
    q=subprocess.run(["claude","-p","--model","claude-opus-5-5","--effort","medium","--tools","","--strict-mcp-config","--setting-sources","","--settings",'{"disableAllHooks":true}',"--system-prompt","Answer the question.","--output-format","json","--json-schema",schema],input=P[i]["prompt"],capture_output=True,text=True,cwd="empty",timeout=170)
    try: d=json.loads(q.stdout)
    except Exception: return {"pair":i,"rep":r,"error":(q.stdout+q.stderr)[:300]}
    return {"pair":i,"rep":r,"answer":(d.get("structured_output") or {}).get("same_event"),"result":str(d.get("result"))[:200],"usage":d.get("usage"),"cost":d.get("total_cost_usd"),"models":list(d.get("modelUsage",{}))}
with cf.ThreadPoolExecutor(4) as ex: R=list(ex.map(ask,[(i,r) for i in range(len(P)) for r in range(3)]))
json.dump({"pairs":P,"answers":R},open("alias_llm.json","w"),indent=1)
for i,p in enumerate(P): print(p["same"],[x.get("answer",x.get("error")) for x in R if x["pair"]==i],p["new"][:60])
print("cost",sum(x.get("cost") or 0 for x in R),R[0].get("models"),{k:R[0]["usage"][k] for k in("input_tokens","output_tokens","cache_creation_input_tokens")} if R[0].get("usage") else R[0])
