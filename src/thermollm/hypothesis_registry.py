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
                   "records":{},"attempts_by_zone":{},"events":[],
                   "operational_frames":{},"verification_events":{},"verification_progress":{},
                   "diagnosis_events":[],"diagnoses":{}}
        if self.path.exists():
            loaded=json.loads(self.path.read_text())
            require(loaded.get("schema")==SCHEMA_VERSION and loaded.get("scope")==scope,
                    "registry schema/scope mismatch")
            # Additive migration for original Component 2.1 registries.
            core={"schema","scope","site_bound","site","records","attempts_by_zone","events"}
            require(core<=set(loaded)<=set(self.data),"invalid registry structure")
            for key in set(self.data)-set(loaded): loaded[key]=copy.deepcopy(self.data[key])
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

    @staticmethod
    def _new_record(h,step,context,metadata):
        hid=identity(h); z=h["zone"]; cited={z}; uris=context.audit["uri_map"]
        for subject,predicate,obj in h["evidence"]:
            cited.add(subject)
            if isinstance(obj,str) and obj in uris: cited.add(obj)
        return {"id":hid,"hypothesis":copy.deepcopy(h),"created_step":step,
                "created_timestamp":context.context["timestamp"],"status":"unverified",
                "support_count":0,"contradiction_count":0,"inconclusive_count":0,
                "ineligible_count":0,"missing_count":0,"evidence_ids":[],
                "kg_uri_map":{k:uris[k] for k in sorted(cited) if k in uris},
                "generation_context_sha256":digest(context.context),
                "generation_metadata":copy.deepcopy(metadata)}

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
            state["records"][hid]=self._new_record(h,step,context,metadata)
            inserted.append(hid)
        for z,signature in signatures.items():
            state["attempts_by_zone"][z]={"step":step,"signature":signature,"failed":error is not None}
        event={"step":step,"timestamp":context.context["timestamp"],"requested_zones":sorted(signatures),
               "inserted":inserted,"duplicates":duplicate,"rejected":copy.deepcopy(rejected),
               "error":error,"metadata":copy.deepcopy(metadata),"context_sha256":digest(context.context)}
        state["events"].append(event)
        self._persist(state)
        return copy.deepcopy(event)

    def record_verification(self,events,progress,frames,threshold,site):
        from .hypothesis_verifier import evidence_status
        self.check_site(site)
        state=copy.deepcopy(self.data)
        state["site_bound"]=True; state["site"]=site
        for step,frame in frames.items():
            key=str(step); prior=state["operational_frames"].get(key)
            if prior is None:
                state["operational_frames"][key]=copy.deepcopy(frame)
            else:
                require({**prior,"applied_actions":{}}=={**frame,"applied_actions":{}},
                        "persisted observation rewrite prohibited")
                for z,pair in frame["applied_actions"].items():
                    require(z not in prior["applied_actions"] or prior["applied_actions"][z]==pair,
                            "persisted action rewrite prohibited")
                    prior["applied_actions"][z]=copy.deepcopy(pair)
        counts={"supported":"support_count","contradicted":"contradiction_count",
                "inconclusive":"inconclusive_count","ineligible":"ineligible_count","missing_data":"missing_count"}
        for event in events:
            eid=event["id"]
            if eid in state["verification_events"]:
                require(state["verification_events"][eid]==event,"verification event rewrite prohibited")
                continue
            record=state["records"][event["hypothesis_id"]]
            state["verification_events"][eid]=copy.deepcopy(event)
            field=counts[event["status"]]
            record[field]=record.get(field,0)+1
            record["evidence_ids"].append(eid)
            record["status"]=evidence_status(record,threshold)
        state["verification_progress"].update(copy.deepcopy(progress))
        if state!=self.data: self._persist(state)

    def record_diagnosis(self,*,step,context,cases,accepted,rejected,metadata,capacity,error=None):
        """Append validated diagnostic records and new conditional tests atomically."""
        state=copy.deepcopy(self.data)
        ids=[]; inserted=[]
        for d in accepted:
            hid=d["hypothesis_id"]
            did="D_"+digest([hid,sorted(d["evidence_ids"]),d])[:24]
            if did in state["diagnoses"]: continue
            record={"id":did,"created_step":step,"created_timestamp":context.context["timestamp"],
                    "diagnosis":copy.deepcopy(d),"refinement_id":None,"refinement_disposition":"none",
                    "context_sha256":digest(context.context),"metadata":copy.deepcopy(metadata)}
            h=d["refinement"]
            if h is not None:
                rid=identity(h); record["refinement_id"]=rid
                if rid in state["records"]:
                    record["refinement_disposition"]="existing_test"
                elif sum(r["hypothesis"]["zone"]==h["zone"] for r in state["records"].values())>=capacity:
                    record["refinement_disposition"]="capacity_limit"; record["refinement_id"]=None
                else:
                    refined=self._new_record(h,step,context,metadata)
                    refined["parent_hypothesis_id"]=hid
                    refined["source_diagnosis_id"]=did
                    state["records"][rid]=refined
                    record["refinement_disposition"]="new_unverified_test"; inserted.append(rid)
            # Preserve source lineage and diagnostic citations even if the context changes.
            cited={d["hypothesis_id"]}
            for f in d["findings"]:
                for subject,predicate,obj in f["kg_evidence"]:
                    cited.add(subject)
                    if isinstance(obj,str): cited.add(obj)
            uris={**state["records"][hid]["kg_uri_map"],**context.audit["uri_map"]}
            record["kg_uri_map"]={k:uris[k] for k in sorted(cited) if k in uris}
            state["diagnoses"][did]=record; ids.append(did)
        event={"step":step,"timestamp":context.context["timestamp"],"cases":copy.deepcopy(cases),
               "diagnosis_ids":ids,"inserted_refinements":inserted,"rejected":copy.deepcopy(rejected),
               "metadata":copy.deepcopy(metadata),"error":error}
        state["diagnosis_events"].append(event); self._persist(state)
        return copy.deepcopy(event)

    def diagnostic_insights(self,zone=None,limit=3):
        """Bounded read-only handoff for a later control stage, not a controller."""
        require(type(limit)==int and limit>0,"insight limit must be positive")
        rows=[]
        for d in sorted(self.data["diagnoses"].values(),key=lambda x:(-x["created_step"],x["id"])):
            note=d["diagnosis"]; parent=self.data["records"][note["hypothesis_id"]]
            z=parent["hypothesis"]["zone"]
            if zone is not None and z!=zone: continue
            refined=self.data["records"].get(d["refinement_id"])
            rows.append({"diagnosis_id":d["id"],"zone":z,"created_step":d["created_step"],
                         "parent_hypothesis_id":parent["id"],"parent_status":parent["status"],
                         "parent_counts":{k:parent.get(k,0) for k in ("support_count","contradiction_count","inconclusive_count")},
                         "evidence_ids":copy.deepcopy(note["evidence_ids"]),
                         "refined_inference":note["refined_inference"],"uncertainty":note["uncertainty"],
                         "control_relevance":note["control_relevance"],"refinement_disposition":d["refinement_disposition"],
                         "refinement_id":d["refinement_id"],"refinement_status":None if refined is None else refined["status"],
                         "refinement_test":None if refined is None else copy.deepcopy(refined["hypothesis"]),
                         "interpretation":"Conditional diagnostic interpretation; not causal proof or an action command."})
            if len(rows)>=limit: break
        return rows
