"""Component 3: reproducible prospective tests, independent of the LLM."""
from __future__ import annotations
from dataclasses import dataclass
from math import isclose
from .hypothesis_schema import require, digest, UNITS
from .operational_history import metric_value

@dataclass(frozen=True)
class VerificationConfig:
    repetition_threshold:int=3
    def __post_init__(self):
        require(type(self.repetition_threshold)==int and self.repetition_threshold>=2,
                "repetition threshold must be >=2")

def compare(x,op,v):
    same=isclose(x,v,rel_tol=1e-10,abs_tol=1e-10)
    if op=="ge": return x>v or same
    if op=="le": return x<v or same
    if op=="gt": return x>v and not same
    if op=="lt": return x<v and not same
    if op=="abs_le": return abs(x)<v or isclose(abs(x),v,rel_tol=1e-10,abs_tol=1e-10)
    if op=="abs_ge": return abs(x)>v or isclose(abs(x),v,rel_tol=1e-10,abs_tol=1e-10)
    raise ValueError("unknown comparison")

def series_for(frames,start,end,spec):
    metric=spec["metric"]
    last=end-1 if metric.startswith("applied_") else end
    if spec["statistic"]=="start": steps=[start]
    elif spec["statistic"]=="throughout": steps=list(range(start,last+1))
    else: steps=[start,last] if last!=start else [start]
    return [{"step":s,"value":metric_value(frames.get(s),metric,spec["zone"],spec["neighbor"])} for s in steps]

def evaluate_condition(frames,start,end,condition):
    rows=series_for(frames,start,end,condition)
    values=[r["value"] for r in rows]
    statistic=condition["statistic"]
    if any(x is None for x in values):
        passed=None; evaluated=None
    else:
        evaluated=values if statistic=="throughout" else (values[-1]-values[0] if statistic=="change" else values[0])
        passed=all(compare(x,condition["op"],condition["value"]) for x in evaluated) if isinstance(evaluated,list) else compare(evaluated,condition["op"],condition["value"])
    return {"condition":condition,"unit":UNITS[condition["metric"]],"samples":rows,"statistic_value":evaluated,"passed":passed}

def evaluate_window(record,frames,start,end):
    h=record["hypothesis"]; pred=h["prediction"]
    require(start>=record["created_step"] and end-start==pred["horizon_steps"],"nonprospective or invalid window")
    missing_steps=[s for s in range(start,end+1) if s not in frames]
    conditions=[evaluate_condition(frames,start,end,c) for c in h["conditions"]]
    first=metric_value(frames.get(start),pred["metric"],pred["zone"],pred["neighbor"])
    last=metric_value(frames.get(end),pred["metric"],pred["zone"],pred["neighbor"])
    delta=None if first is None or last is None else last-first
    if missing_steps or any(c["passed"] is None for c in conditions):
        status="missing_data"; reason="missing observation/action or eligibility guard"
    elif any(c["passed"] is False for c in conditions):
        status="ineligible"; reason="one or more eligibility guards not met"
    elif delta is None:
        status="missing_data"; reason="missing outcome endpoint or unoccupied PMV"
    else:
        direction=pred["direction"]; eps=pred["min_change"]
        if direction=="stable":
            status="supported" if compare(delta,"abs_le",eps) else "contradicted"
        else:
            sign=1 if direction=="increase" else -1
            signed=sign*delta
            status="supported" if compare(signed,"ge",eps) else ("contradicted" if compare(signed,"le",-eps) else "inconclusive")
        reason="eligible observed endpoint change; not causal attribution"
    return {"id":"E_"+digest([record["id"],start,end])[:24],"hypothesis_id":record["id"],
            "start_step":start,"end_step":end,"start_timestamp":frames.get(start,{}).get("timestamp"),
            "end_timestamp":frames.get(end,{}).get("timestamp"),"status":status,"reason":reason,
            "missing_steps":missing_steps,"conditions":conditions,
            "outcome":{"metric":pred["metric"],"zone":pred["zone"],"direction":pred["direction"],
                       "unit":UNITS[pred["metric"]],"min_change":pred["min_change"],
                       "start_value":first,"end_value":last,"delta":delta}}

def evidence_status(record,threshold):
    s,c,i=record["support_count"],record["contradiction_count"],record["inconclusive_count"]
    if s and c: return "mixed_evidence"
    if s: return "supported" if s>=threshold else "provisionally_supported"
    if c: return "contradicted" if c>=threshold else "provisionally_contradicted"
    return "inconclusive" if i else "unverified"

class HypothesisVerifier:
    def __init__(self,registry,config=None):
        self.registry=registry; self.cfg=config or VerificationConfig()

    def run(self,history,step=None):
        if not history.frames: return {"evaluated":[],"overlap_skipped":0}
        step=max(history.frames) if step is None else step
        require(step in history.frames,"verification endpoint is not observed")
        self.registry.check_site(history.site)
        persisted=self.registry.data["operational_frames"]
        require(not persisted or step>=max(map(int,persisted)),"verification step precedes persisted observations")
        frames=history.snapshot(step)
        events=[]; progress={}; overlap=0
        for record in self.registry.records():
            hid=record["id"]; horizon=record["hypothesis"]["prediction"]["horizon_steps"]
            previous=self.registry.data["verification_progress"].get(hid,{})
            last_checked=previous.get("last_checked_end",record["created_step"]+horizon-1)
            last_eligible=previous.get("last_eligible_end",record["created_step"])
            # Verify successive completed windows still available in the rolling buffer.
            begin=max(last_checked+1,record["created_step"]+horizon,min(frames)+horizon)
            for end in range(begin,step+1):
                start=end-horizon
                if start<last_eligible:
                    overlap+=1; last_checked=end; continue
                event=evaluate_window(record,frames,start,end)
                events.append(event); last_checked=end
                if event["status"] in ("supported","contradicted","inconclusive"):
                    last_eligible=end
            if last_checked!=previous.get("last_checked_end",record["created_step"]+horizon-1):
                progress[hid]={"last_checked_end":last_checked,"last_eligible_end":last_eligible}
        # Persist unique source frames once; endpoint action will be filled only when later observed.
        self.registry.record_verification(events,progress,frames,self.cfg.repetition_threshold,history.site)
        return {"evaluated":events,"overlap_skipped":overlap}
