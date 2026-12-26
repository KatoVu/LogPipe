import json
from types import MappingProxyType
from logpipe.eval.alias_eval import PAIRS
from logpipe.enrich.similarity import find_alias
from logpipe.enrich.llm import OfflineAdapter,_ALIAS_PROMPT
from logpipe.registry import RegistrySnapshot,TemplateEntry
out=[]
for n,o,same in PAIRS:
    class A(OfflineAdapter):
        def confirm_alias(self,a,b,s):
            out.append({"new":n,"old":o,"same":same,"prompt":_ALIAS_PROMPT.format(a=" ".join(a),b=" ".join(b),samples="\n".join(s[:5]))}); return False
    find_alias(tuple(n.split()),RegistrySnapshot(templates=MappingProxyType({2:TemplateEntry(2,tuple(o.split()),())})),A(),[],threshold=.75)
json.dump(out,open("pairs.json","w"),indent=1); print(len(out)); [print(x["same"],"|",x["new"],"|",x["old"]) for x in out]
