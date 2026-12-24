"""Causal 15-minute observation/action alignment for evidence verification."""
from __future__ import annotations
from copy import deepcopy
from datetime import datetime
from .hypothesis_schema import require, finite, OBS_ALIAS, GLOBAL_METRICS

class OperationalHistory:
    """One frame at pre-action t; actual applied action t belongs to t -> t+1.
    Missing actions are never substituted with active or proposed setpoints.
    """
    def __init__(self, capacity=11):
        require(type(capacity)==int and capacity>=9,"history must hold maximum 8-step horizon")
        self.capacity=capacity
        self.frames={}
        self.site_bound=False
        self.site=None
        self.controlled=None

    def observe(self, step, result):
        require(type(step)==int and step>=0,"invalid observation step")
        c=result.context
        require(c.get("schema")=="thermollm.condition_aware_kg.v1","invalid observation context")
        step_time=c["timestamp"]
        if step_time is not None: datetime.fromisoformat(step_time)
        require(not self.site_bound or self.site==c["active_site"],"history site changed")
        controlled=tuple(sorted(c["controlled_zones"]))
        require(self.controlled is None or self.controlled==controlled,"controlled zone mapping changed")
        def values(mapping):
            return {k:v["value"] if finite(v["value"]) else None for k,v in mapping.items()}
        obs=c["observations"]
        frame={"step":step,"timestamp":step_time,"weather_and_system":values(obs["weather_and_system"]),
               "zones":{z:values(v) for z,v in obs["zones"].items()},"applied_actions":{}}
        if step in self.frames:
            existing=self.frames[step]
            require({**existing,"applied_actions":{}}==frame,"observation rewrite prohibited")
            return
        require(not self.frames or step>max(self.frames),"observations must be chronological")
        if self.frames:
            previous=self.frames[max(self.frames)]
            if previous["timestamp"] is not None and step_time is not None:
                seconds=(datetime.fromisoformat(step_time)-datetime.fromisoformat(previous["timestamp"])).total_seconds()
                require(seconds==900*(step-previous["step"]),"timestamp/step interval mismatch")
        self.site_bound=True; self.site=c["active_site"]; self.controlled=controlled
        self.frames[step]=frame
        while len(self.frames)>self.capacity: del self.frames[min(self.frames)]

    def record_applied(self,step,actions):
        """Caller supplies confirmed applied [HSP,CSP] by stable zone ID.
        Partial maps are permitted; absent zone actions remain unknown.
        """
        require(step in self.frames,"action must follow its pre-action observation")
        require(isinstance(actions,dict),"expected actually applied zone action mapping")
        validated={}
        for z,pair in actions.items():
            require(z in self.controlled,"unknown controlled action zone")
            require(isinstance(pair,(tuple,list)) and len(pair)==2 and all(finite(x) for x in pair)
                    and pair[0]<pair[1],"invalid applied setpoint pair")
            validated[z]=list(pair)
        frame=self.frames[step]
        for z,pair in validated.items():
            require(z not in frame["applied_actions"] or frame["applied_actions"][z]==pair,
                    "applied action rewrite prohibited")
        frame["applied_actions"].update(validated)

    def snapshot(self, through_step=None):
        if through_step is None and self.frames: through_step=max(self.frames)
        frames=deepcopy({s:v for s,v in self.frames.items() if through_step is not None and s<=through_step})
        # A decision-time endpoint is pre-action, irrespective of caller's later log.
        if through_step in frames: frames[through_step]["applied_actions"]={}
        return frames

def metric_value(frame,metric,zone=None,neighbor=None):
    """Read a real logged variable or a signed temperature difference."""
    if frame is None: return None
    if metric in GLOBAL_METRICS:
        value=frame["weather_and_system"].get(metric)
    elif metric in ("applied_hsp","applied_csp"):
        pair=frame["applied_actions"].get(zone)
        value=None if pair is None else pair[0 if metric=="applied_hsp" else 1]
    elif metric in ("outdoor_minus_zone","neighbor_minus_zone"):
        t=frame["zones"].get(zone,{}).get("temperature")
        other=(frame["weather_and_system"].get("outdoor_temperature") if metric=="outdoor_minus_zone"
               else frame["zones"].get(neighbor,{}).get("temperature"))
        value=other-t if finite(t) and finite(other) else None
    else:
        value=frame["zones"].get(zone,{}).get(OBS_ALIAS.get(metric,metric))
        if metric=="pmv":
            occ=frame["zones"].get(zone,{}).get("occupancy")
            if not finite(occ) or occ<=0: return None
    return value if finite(value) else None

def summarize_window(frames,start,end,target,neighbors=()):
    """Descriptive arithmetic only; no inferred heat flow or causal attribution."""
    def summarize(metric,zone=None,neighbor=None):
        last=end-1 if metric.startswith("applied_") else end
        rows=[(s,metric_value(frames.get(s),metric,zone,neighbor)) for s in range(start,last+1)]
        known=[v for _,v in rows if v is not None]
        first,final=rows[0][1],rows[-1][1]
        changes=[(s,b-a) for ((_,a),(s,b)) in zip(rows,rows[1:]) if a is not None and b is not None]
        largest=max(changes,key=lambda x:abs(x[1])) if changes else None
        return {"start":first,"end":final,"delta":None if first is None or final is None else final-first,
                "min":min(known) if known else None,"max":max(known) if known else None,
                "largest_step_change":None if largest is None else {"end_step":largest[0],"delta":largest[1]},
                "missing":len(rows)-len(known)}
    zone_ids=sorted({z for s in range(start,end+1) if s in frames for z in frames[s]["zones"]})
    weather={m:summarize(m) for m in sorted(GLOBAL_METRICS)}
    energy=[metric_value(frames.get(s),"hvac_energy_kwh") for s in range(start+1,end+1)]
    zone_summary={}
    for z in zone_ids:
        metrics=["temperature","occupancy","damper","applied_hsp","applied_csp"]
        if z==target or z in neighbors: metrics+=["humidity","pmv"]
        zone_summary[z]={m:summarize(m,z) for m in metrics}
    return {"weather_and_system":weather,"zones":zone_summary,
            "target_outdoor_minus_zone":summarize("outdoor_minus_zone",target),
            "target_neighbor_minus_zone":{z:summarize("neighbor_minus_zone",target,z) for z in sorted(neighbors)},
            "system_interval_energy_kwh":sum(energy) if energy and all(v is not None for v in energy) else None,
            "interpretation":"Descriptive summaries from logged frames only; energy sum uses observations t+1..t+h. Largest adjacent-step change is not a causal attribution."}
