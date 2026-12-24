"""Component 4: evidence-linked LLM diagnosis and optional prospective refinement."""
from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from collections import defaultdict
from math import isclose
import json
from .hypothesis_schema import (CATEGORIES, HypothesisValidationError, require, fields, bounded_text,
    scalar_equal, finite, check_metric, validate_hypothesis, canonical, digest, identity)
from .hypothesis_generator import ModelReply, PROMPT_PATH
from .operational_history import metric_value, summarize_window
from .retrieval_rules import RetrievalConfig
from .kg_retriever import ContextBudgetError

DIAGNOSIS_PROMPT=Path(__file__).with_name("diagnosis_prompt.md")

@dataclass(frozen=True)
class DiagnosisConfig:
    max_cases:int=3
    max_windows_per_case:int=3
    cooldown_steps:int=4
    support_trigger:int=2
    inconclusive_trigger:int=2
    max_registry_per_zone:int=12
    max_kg_bytes:int=100000
    max_input_bytes:int=200000
    max_response_chars:int=60000
    max_packets_per_zone:int=20
    def __post_init__(self):
        for key,value in vars(self).items():
            require(type(value)==int and value>0,key+" must be positive integer")
        require(self.max_input_bytes>self.max_kg_bytes,"diagnostic input budget must exceed KG budget")

def triple_present(e,context,original):
    if not isinstance(e,list) or len(e)!=3 or not isinstance(e[0],str) or not isinstance(e[1],str):
        return False
    if any(e==t for t in original): return True
    graph=context["graph"]
    val=graph["facts"].get(e[0],{}).get(e[1])
    return e in graph["relationships"] or (val is not None and any(scalar_equal(x,e[2]) for x in (val if isinstance(val,list) else [val])))

def validate_diagnosis(d,cases,context,frames):
    fields(d,"hypothesis_id evidence_ids findings refined_inference uncertainty control_relevance refinement","diagnosis")
    hid=d["hypothesis_id"]
    require(isinstance(hid,str) and hid in cases,"diagnosis not requested")
    case=cases[hid]; original=case["hypothesis"]; z=original["zone"]
    evidence={e["id"]:e for e in case["verification_windows"]}
    require(isinstance(d["evidence_ids"],list) and all(isinstance(e,str) for e in d["evidence_ids"])
            and len(d["evidence_ids"])==len(evidence) and set(d["evidence_ids"])==set(evidence),
            "diagnosis must account for all supplied verification windows")
    bounded_text(d["refined_inference"],320,"refined inference")
    bounded_text(d["uncertainty"],220,"uncertainty")
    bounded_text(d["control_relevance"],200,"control relevance")
    findings=d["findings"]
    require(isinstance(findings,list) and 1<=len(findings)<=4,"1..4 findings required")
    for f in findings:
        fields(f,"category assessment explanation kg_evidence observation_refs","finding")
        require(f["category"] in CATEGORIES,"invalid diagnostic category")
        require(f["assessment"] in ("consistent_with_data","competing_explanation","unresolved"),"invalid assessment")
        bounded_text(f["explanation"],240,"finding explanation")
        unresolved=f["assessment"]=="unresolved"
        triples=f["kg_evidence"]
        require(isinstance(triples,list) and (0 if unresolved else 1)<=len(triples)<=6,"invalid diagnostic KG citation count")
        for e in triples: require(triple_present(e,context,original["evidence"]),"invented diagnostic KG citation")
        require(unresolved or any(e[1].startswith(("phys:","brick:","ext:")) for e in triples),"physical diagnostic predicate required")
        refs=f["observation_refs"]
        require(isinstance(refs,list) and 1<=len(refs)<=6,"invalid observation citation count")
        for ref in refs:
            fields(ref,"evidence_id step metric zone neighbor value","observation reference")
            eid=ref["evidence_id"]; step=ref["step"]
            require(isinstance(eid,str) and eid in evidence,"unrelated evidence ID")
            window=evidence[eid]
            require(type(step)==int and window["start_step"]<=step<=window["end_step"],"observation outside cited window")
            check_metric(ref,context,z)
            require(not ref["metric"].startswith("applied_") or step<window["end_step"],"endpoint action is outside completed window")
            require(step in frames,"citation frame not supplied")
            actual=metric_value(frames[step],ref["metric"],ref["zone"],ref["neighbor"])
            require((actual is None and ref["value"] is None and unresolved) or
                    (actual is not None and finite(ref["value"]) and isclose(actual,ref["value"],rel_tol=1e-10,abs_tol=1e-9)),"invented or missing diagnostic observation")
    return d

class HypothesisDiagnostician:
    def __init__(self,complete,registry,retriever,config=None):
        self.complete=complete; self.registry=registry; self.retriever=retriever
        self.cfg=config or DiagnosisConfig()
        # Share only the hypothesis object contract, not generation-stage input instructions.
        contract=PROMPT_PATH.read_text().split("Each object has exactly:",1)[1].strip()
        self.system=DIAGNOSIS_PROMPT.read_text().strip()+"\n\nRefinement object contract:\n"+contract

    def plan(self,step):
        require(type(step)==int and step>=0,"invalid diagnostic step")
        ledger=self.registry.data["verification_events"]
        attempted={}; processed=defaultdict(set)
        for event in self.registry.data["diagnosis_events"]:
            require(event["step"]<=step,"diagnosis step precedes prior attempt")
            for hid in event["cases"]: attempted[hid]=event["step"]
            for did in event["diagnosis_ids"]:
                d=self.registry.data["diagnoses"][did]["diagnosis"]
                processed[d["hypothesis_id"]].update(d["evidence_ids"])
        ranked=[]
        for record in self.registry.records():
            hid=record["id"]
            if step-attempted.get(hid,-self.cfg.cooldown_steps)<self.cfg.cooldown_steps: continue
            eligible=[ledger[e] for e in record["evidence_ids"] if e in ledger and ledger[e]["end_step"]<=step
                      and ledger[e]["status"] in ("supported","contradicted","inconclusive")]
            eligible.sort(key=lambda x:(x["end_step"],x["id"]),reverse=True)
            new=[e for e in eligible if e["id"] not in processed[hid]]
            if not new: continue
            # New contradictions are immediately informative; support/inconclusiveness
            # require repetition. Mixed evidence is prioritized.
            statuses={e["status"] for e in eligible}
            if any(e["status"]=="contradicted" for e in new): priority=4 if "supported" in statuses else 3
            elif any(e["status"]=="supported" for e in new) and sum(e["status"]=="supported" for e in eligible)>=self.cfg.support_trigger: priority=2
            elif any(e["status"]=="inconclusive" for e in new) and sum(e["status"]=="inconclusive" for e in eligible)>=self.cfg.inconclusive_trigger: priority=1
            else: continue
            # Include newest undiagnosed window, one contrary type if available,
            # then recent windows. Only cite evidence actually supplied to the model.
            chosen=[new[0]]
            contrary=next((e for e in eligible if e["status"]!=chosen[0]["status"]),None)
            if contrary and len(chosen)<self.cfg.max_windows_per_case: chosen.append(contrary)
            for e in eligible:
                if len(chosen)>=self.cfg.max_windows_per_case: break
                if e not in chosen: chosen.append(e)
            ranked.append((priority,new[0]["end_step"],hid,{"hypothesis":record["hypothesis"],
                "created_step":record["created_step"],"status":record["status"],
                "counts":{k:record.get(k,0) for k in ("support_count","contradiction_count","inconclusive_count","ineligible_count","missing_count")},
                "verification_windows":sorted(chosen,key=lambda e:e["end_step"])}))
        ranked.sort(key=lambda x:(-x[0],-x[1],x[2]))
        return {hid:case for _,_,hid,case in ranked[:self.cfg.max_cases]}

    def build_messages(self,result,history,step,cases):
        c=result.context
        values={v["ref"]:v["value"] for mapping in [c["observations"]["weather_and_system"],*c["observations"]["zones"].values()] for v in mapping.values()}
        focus={case["hypothesis"]["zone"] for case in cases.values()}
        cfg=RetrievalConfig(**{**vars(self.retriever.cfg),"max_packets_per_zone":self.cfg.max_packets_per_zone,
                               "max_context_bytes":self.cfg.max_kg_bytes})
        expanded=self.retriever.retrieve(values,result.audit["active_weather"],c["timestamp"],focus_zones=focus,config=cfg)
        # All-zone measurements are stored once by step, including preceding
        # applied actions; only complete cited windows and current rolling context.
        frames=history.snapshot(step)
        stored=self.registry.data["operational_frames"]
        for case in cases.values():
            for e in case["verification_windows"]:
                for s in range(e["start_step"],e["end_step"]+1):
                    if s not in frames and str(s) in stored: frames[s]=stored[str(s)]
        require(all(s<=step for s in frames),"future observation in diagnostic context")
        frames={s:{**f,"applied_actions":{} if s==step else f["applied_actions"]} for s,f in frames.items()}
        summaries={}
        for case in cases.values():
            z=case["hypothesis"]["zone"]
            neighbors={e[2] if e[0]==z else e[0] for e in expanded.context["graph"]["relationships"]
                        if e[1]=="ext:adjacentTo" and z in (e[0],e[2])}
            for e in case["verification_windows"]:
                summaries[e["id"]]=summarize_window(frames,e["start_step"],e["end_step"],z,neighbors)
        user={"task":"Diagnose observed evidence and optionally propose a refined prospective test.",
              "decision_step":step,"cases":cases,
              "operational_frames":[frames[s] for s in sorted(frames)],
              "window_dynamics":summaries,
              "retrieved_context":expanded.context,
              "pathway_coverage":{z:sorted({p["family"] for p in expanded.context["selected_paths"] if p["zone"]==z}) for z in sorted(focus)}}
        messages=[{"role":"system","content":self.system},{"role":"user","content":canonical(user)}]
        return messages,expanded,frames

    def run(self,result,history,step):
        require(step in history.frames and step==max(history.frames),"diagnosis requires latest pre-action observation")
        self.registry.check_site(result.context["active_site"])
        require(history.site==result.context["active_site"],"diagnostic history/site mismatch")
        persisted=self.registry.data["operational_frames"]
        require(not persisted or step>=max(map(int,persisted)),"diagnosis step precedes persisted observations")
        # Ensure supplied graph context corresponds to the actual endpoint observation.
        history.observe(step,result)
        require(all(t in self.retriever.graph for t in result.triples),"diagnostic retriever/source mismatch")
        cases=self.plan(step)
        if not cases: return {"status":"not_due","diagnosis_ids":[],"inserted_refinements":[]}
        while cases:
            try:
                messages,expanded,frames=self.build_messages(result,history,step,cases)
                if len(canonical(messages).encode())<=self.cfg.max_input_bytes: break
                reason="Diagnostic context exceeds input budget; increase budget"
            except ContextBudgetError as exc:
                reason=str(exc)
            if len(cases)==1:
                event=self.registry.record_diagnosis(step=step,context=result,
                    cases={hid:[e["id"] for e in case["verification_windows"]] for hid,case in cases.items()},
                    accepted=[],rejected=[],metadata={"stage":"context_budget"},capacity=self.cfg.max_registry_per_zone,error=reason)
                return {"status":"failed",**event}
            cases.pop(next(reversed(cases)))
        metadata={"prompt_sha256":digest(messages),"input_bytes":len(canonical(messages).encode())}
        rejected=[]; accepted=[]; error=None; started=perf_counter()
        try:
            reply=self.complete(messages)
            if isinstance(reply,str): reply=ModelReply(reply,{})
            require(isinstance(reply,ModelReply) and isinstance(reply.metadata,dict),"invalid diagnostic model response")
            canonical(reply.metadata); metadata["model_reply"]=reply.metadata
            require(isinstance(reply.text,str) and len(reply.text)<=self.cfg.max_response_chars,"diagnostic response too large")
            metadata["response_sha256"]=digest(reply.text)
            def reject_constant(s): raise HypothesisValidationError("nonfinite JSON constant")
            def unique_pairs(pairs):
                d={}
                for k,v in pairs:
                    require(k not in d,"duplicate JSON key"); d[k]=v
                return d
            data=json.loads(reply.text,parse_constant=reject_constant,object_pairs_hook=unique_pairs)
            require(isinstance(data,dict) and set(data)=={"diagnoses"} and isinstance(data["diagnoses"],list)
                    and len(data["diagnoses"])<=len(cases),"invalid diagnosis batch")
            seen=set()
            for i,d in enumerate(data["diagnoses"]):
                try:
                    validate_diagnosis(d,cases,expanded.context,frames)
                    hid=d["hypothesis_id"]; require(hid not in seen,"duplicate diagnosis")
                    if d["refinement"] is not None:
                        try:
                            validate_hypothesis(d["refinement"],expanded.context,{cases[hid]["hypothesis"]["zone"]})
                            require(identity(d["refinement"])!=hid,"refinement repeats original test")
                        except (HypothesisValidationError,TypeError,KeyError,ValueError) as exc:
                            rejected.append({"index":i,"hypothesis_id":hid,"stage":"refinement","reason":str(exc)})
                            d["refinement"]=None
                    accepted.append(d); seen.add(hid)
                except (HypothesisValidationError,TypeError,KeyError,ValueError) as exc:
                    rejected.append({"index":i,"stage":"diagnosis","reason":str(exc)})
            if not accepted: error="no valid diagnostic records"
        except Exception as exc:
            error=f"{type(exc).__name__}: {exc}"[:300]; accepted=[]
        metadata["latency_seconds"]=round(perf_counter()-started,6)
        event=self.registry.record_diagnosis(step=step,context=expanded,
             cases={hid:[e["id"] for e in case["verification_windows"]] for hid,case in cases.items()},
             accepted=accepted,rejected=rejected,metadata=metadata,capacity=self.cfg.max_registry_per_zone,error=error)
        return {"status":"failed" if error else "diagnosed",**event}
