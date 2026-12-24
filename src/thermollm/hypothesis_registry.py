"""Episode-scoped, append-only hypothesis registry with atomic JSON persistence."""
from __future__ import annotations
import copy
import json
import os
import tempfile
from pathlib import Path
from .hypothesis_schema import SCHEMA_VERSION, identity, require, digest

class HypothesisRegistry:
    def __init__(self, path, scope):
        require(isinstance(scope,str) and bool(scope.strip()),"explicit episode/building scope required")
        self.path=Path(path)
        self.scope=scope
        self.data={"schema":SCHEMA_VERSION,"scope":scope,"site_bound":False,"site":None,
                   "records":{},"attempts_by_zone":{},"events":[]}
        if self.path.exists():
            loaded=json.loads(self.path.read_text())
            require(loaded.get("schema")==SCHEMA_VERSION and loaded.get("scope")==scope,
                    "registry schema/scope mismatch")
            require(set(loaded)==set(self.data),"invalid registry structure")
            require(isinstance(loaded["records"],dict) and isinstance(loaded["attempts_by_zone"],dict)
                    and isinstance(loaded["events"],list),"invalid registry collections")
            for key,record in loaded["records"].items():
                require(key==record["id"]==identity(record["hypothesis"]),"invalid persisted hypothesis identity")
            self.data=loaded

    def check_site(self,site):
        require(not self.data["site_bound"] or site==self.data["site"],"registry site mismatch; start a new episode registry")

    def records(self, zone=None):
        return [copy.deepcopy(r) for r in self.data["records"].values()
                if zone is None or r["hypothesis"]["zone"]==zone]

    def existing_tests(self,zones):
        # No verification outcomes, histories or confidence scores given to generator.
        return [{"id":r["id"], "zone":h["zone"],"categories":h["categories"],
                 "conditions":h["conditions"],"prediction":h["prediction"]}
                for r in self.records() if (h:=r["hypothesis"])["zone"] in zones]

    def _persist(self,data):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        fd,tmp=tempfile.mkstemp(prefix=self.path.name+".",suffix=".tmp",dir=self.path.parent)
        try:
            with os.fdopen(fd,"w",encoding="utf-8") as f:
                json.dump(data,f,indent=2,sort_keys=True,allow_nan=False)
                f.write("\n"); f.flush(); os.fsync(f.fileno())
            os.replace(tmp,self.path)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
        self.data=data

    def record_attempt(self,*,step,site,signatures,accepted,rejected,context,metadata,max_per_zone,error=None):
        """Commit one attempt. Caller validates hypotheses against retrieved facts."""
        self.check_site(site)
        state=copy.deepcopy(self.data)
        state["site_bound"]=True; state["site"]=site
        inserted=[]; duplicate=[]
        for h in accepted:
            hid=identity(h); z=h["zone"]
            if hid in state["records"]:
                duplicate.append(hid); continue
            if sum(r["hypothesis"]["zone"]==z for r in state["records"].values())>=max_per_zone:
                rejected.append({"reason":"registry zone capacity","zone":z}); continue
            cited=set()
            uris=context.audit["uri_map"]
            for s,p,o in h["evidence"]:
                cited.add(s)
                if isinstance(o,str) and o in uris: cited.add(o)
            cited.add(z)
            state["records"][hid]={"id":hid,"hypothesis":copy.deepcopy(h),
                "created_step":step,"created_timestamp":context.context["timestamp"],
                "status":"unverified","support_count":0,"contradiction_count":0,
                "inconclusive_count":0,"evidence_ids":[],
                "kg_uri_map":{k:uris[k] for k in sorted(cited) if k in uris},
                "generation_context_sha256":digest(context.context),
                "generation_metadata":copy.deepcopy(metadata)}
            inserted.append(hid)
        for z,signature in signatures.items():
            state["attempts_by_zone"][z]={"step":step,"signature":signature,"failed":error is not None}
        event={"step":step,"timestamp":context.context["timestamp"],"requested_zones":sorted(signatures),
               "inserted":inserted,"duplicates":duplicate,"rejected":copy.deepcopy(rejected),
               "error":error,"metadata":copy.deepcopy(metadata),"context_sha256":digest(context.context)}
        state["events"].append(event)
        self._persist(state)
        return copy.deepcopy(event)
