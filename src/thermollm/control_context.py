"""Condition-relevant evidence retrieval for control; no predictive model."""
from __future__ import annotations
from dataclasses import dataclass
from .hypothesis_schema import require, digest, canonical, finite
from .operational_history import metric_value
from .hypothesis_verifier import compare
from .control_context_variants import VARIANTS, project_control_context

@dataclass(frozen=True)
class ControlContextConfig:
    hypotheses_per_zone:int=3
    diagnostics_per_zone:int=2
    transitions_per_zone:int=3
    windows_per_hypothesis:int=2
    max_input_bytes:int=240000
    max_transition_distance:float=1.5
    variant:str="full"
    def __post_init__(self):
        require(self.variant in VARIANTS,"unknown control context variant")
        for k,v in vars(self).items():
            if k=="variant": continue
            require((finite(v) if k=="max_transition_distance" else type(v)==int) and v>0,k+" must be positive")

def _applicability(h,frame):
    checks=[]
    for c in h["conditions"]:
        if c["statistic"]=="change" or c["metric"].startswith("applied_"):
            state="unknown_future"
        else:
            val=metric_value(frame,c["metric"],c["zone"],c["neighbor"])
            state="unknown" if val is None else ("matches_now" if compare(val,c["op"],c["value"]) else "does_not_match_now")
        checks.append({"condition":c,"current_check":state})
    n=sum(x["current_check"]=="matches_now" for x in checks)
    bad=sum(x["current_check"]=="does_not_match_now" for x in checks)
    return checks,n,bad

def _distance(current,past,z,neighbors):
    # Explicit fixed scales, not fitted coefficients. Only pre-action features.
    specs=[("temperature",z,None,3),("outdoor_minus_zone",z,None,5),
           ("direct_solar_radiation",None,None,400),("outdoor_humidity",None,None,20),
           ("wind_speed",None,None,5),("occupancy",z,None,3),
           ("damper",z,None,.5),("humidity",z,None,20),("pmv",z,None,1),("active_hsp",z,None,4),("active_csp",z,None,4)]
    specs += [("neighbor_minus_zone",z,n,3) for n in neighbors]
    distances=[]; missing=0
    for m,zone,nb,scale in specs:
        a=metric_value(current,m,zone,nb); b=metric_value(past,m,zone,nb)
        if a is None or b is None: missing+=1; continue
        distances.append(min(4,abs(a-b)/scale))
    if len(distances)<4: return None
    return round((sum(distances)+missing)/len(specs),6)

def build_control_context(result,history,registry,step,config=None):
    cfg=config or ControlContextConfig()
    c=result.context
    require(step in history.frames and step==max(history.frames),"control must use latest observed step")
    registry.check_site(c["active_site"])
    history.observe(step,result)
    require(history.site==c["active_site"],"control context site mismatch")
    frames=history.snapshot(step)
    persisted=registry.data["operational_frames"]
    require(not persisted or step>=max(map(int,persisted)),"registry contains future observations")
    archive={int(k):v for k,v in persisted.items() if int(k)<=step}
    archive.update(frames)
    current=frames[step]
    zones=c["controlled_zones"]
    ledger=registry.data["verification_events"]
    by_zone={}; allowed_refs={}
    for z in zones:
        neighbors=sorted({e[2] if e[0]==z else e[0] for e in c["graph"]["relationships"]
                         if e[1]=="ext:adjacentTo" and z in (e[0],e[2])})
        ranked=[]
        for r in registry.records(z):
            if r["created_step"]>step: continue
            checks,yes,no=_applicability(r["hypothesis"],current)
            # Match current conditions first; include contradictory evidence, not just success.
            key=(no,-yes,-(r["support_count"]+r["contradiction_count"]),-r["created_step"],r["id"])
            ranked.append((key,r,checks))
        ranked.sort(key=lambda x:x[0])
        hs=[]
        for _,r,checks in ranked[:cfg.hypotheses_per_zone]:
            events=[ledger[e] for e in r["evidence_ids"] if e in ledger and ledger[e]["end_step"]<=step
                    and ledger[e]["status"] in ("supported","contradicted","inconclusive")]
            events.sort(key=lambda e:e["end_step"],reverse=True)
            chosen=events[:1]
            if chosen and cfg.windows_per_hypothesis>1:
                contrary=next((e for e in events if e["status"]!=chosen[0]["status"]),None)
                if contrary: chosen.append(contrary)
            for e in events:
                if len(chosen)>=cfg.windows_per_hypothesis: break
                if e not in chosen: chosen.append(e)
            hs.append({"id":r["id"],"hypothesis":r["hypothesis"],"status":r["status"],
                       "counts":{k:r.get(k,0) for k in ("support_count","contradiction_count","inconclusive_count","ineligible_count","missing_count")},
                       "current_guard_checks":checks,
                       "verification_windows":[{k:e[k] for k in ("id","start_step","end_step","status","outcome","conditions")} for e in chosen]})
        relevance={r["id"]:key for key,r,_ in ranked}
        diagnostics=registry.diagnostic_insights(z,limit=max(1,len(registry.data["diagnoses"])))
        diagnostics=[d for d in diagnostics if d["created_step"]<=step]
        diagnostics.sort(key=lambda d:(relevance.get(d["refinement_id"],relevance.get(d["parent_hypothesis_id"],(999,))),
                                       -d["created_step"],d["diagnosis_id"]))
        diagnostics=diagnostics[:cfg.diagnostics_per_zone]
        for d in diagnostics:
            d["findings"]=registry.data["diagnoses"][d["diagnosis_id"]]["diagnosis"]["findings"]
            d["verification_windows"]=[{k:ledger[e][k] for k in ("id","start_step","end_step","status","outcome","conditions")}
                                       for e in d["evidence_ids"] if e in ledger and ledger[e]["end_step"]<=step]
        # Match historical action transitions by their pre-action context only.
        candidates=[]
        for t,prev in (archive.items() if cfg.variant!="insights_only" else ()):
            if t>=step or t+1 not in archive or z not in prev["applied_actions"]: continue
            after=archive[t+1]
            ta=metric_value(prev,"temperature",z); tb=metric_value(after,"temperature",z)
            if ta is None or tb is None: continue
            dist=_distance(current,prev,z,neighbors)
            if dist is None or dist>cfg.max_transition_distance: continue
            candidates.append((dist,-t,t,prev,after))
        candidates.sort(key=lambda x:x[:2]); transitions=[]
        distinct=[]; repeated=[]; seen=set()
        for row in candidates:
            pair=tuple(row[3]["applied_actions"][z])
            (repeated if pair in seen else distinct).append(row)
            seen.add(pair)
        for dist,_,t,p,a in (distinct+repeated)[:cfg.transitions_per_zone]:
            tid="T_"+digest([registry.scope,z,t,t+1])[:20]
            transitions.append({"id":tid,"start_step":t,"end_step":t+1,"similarity_distance":dist,
                "start_zone":p["zones"].get(z,{}),"end_zone":a["zones"].get(z,{}),
                "start_weather":p["weather_and_system"],"end_weather":a["weather_and_system"],
                "neighbor_temperatures_start":{n:metric_value(p,"temperature",n) for n in neighbors},
                "neighbor_temperatures_end":{n:metric_value(a,"temperature",n) for n in neighbors},
                "actual_joint_actions":p["applied_actions"],
                "observed_temperature_delta_C":metric_value(a,"temperature",z)-metric_value(p,"temperature",z),
                "observed_system_interval_kwh":metric_value(a,"hvac_energy_kwh"),
                "interpretation":"Observed joint action transition; distance is a retrieval heuristic, not causal or counterfactual evidence."})
        by_zone[z]={"hypotheses":hs,"diagnostic_insights":diagnostics,"comparable_transitions":transitions}
        refs={z,*neighbors,*c["graph"]["facts"].keys()}
        refs.update(e[2] for e in c["graph"]["relationships"])
        for p in c["selected_paths"]:
            if p["zone"]==z: refs.add(p["anchor"])
        for h in hs:
            refs.add(h["id"]); refs.update(e["id"] for e in h["verification_windows"])
        for d in diagnostics:
            refs.add(d["diagnosis_id"]); refs.add(d["parent_hypothesis_id"]); refs.update(d["evidence_ids"])
            if d["refinement_id"]: refs.add(d["refinement_id"])
        refs.update(t["id"] for t in transitions)
        allowed_refs[z]=sorted(refs)
    payload={"schema":"thermollm.control_context.v1","decision_step":step,"retrieved_context":c,
             "operational_frames":[frames[t] for t in sorted(frames)],"zone_evidence":by_zone,
             "allowed_evidence_refs_by_zone":allowed_refs,
             "interpretation":"Current context and completed observations only. Throughout guards checked at current instant are partial, not confirmed future eligibility. Actual historical joint action associations do not identify counterfactual outcomes."}
    payload=project_control_context(payload,cfg.variant)
    require(len(canonical(payload).encode())<=cfg.max_input_bytes,"control context exceeds configured byte budget")
    return payload
