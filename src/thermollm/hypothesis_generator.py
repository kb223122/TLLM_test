"""Frozen-LLM hypothesis generation, independent of control and history verification."""
from __future__ import annotations
from dataclasses import dataclass
from copy import deepcopy
from pathlib import Path
import json
from time import perf_counter
from .hypothesis_schema import (SCHEMA_VERSION, HypothesisValidationError, validate_hypothesis,
                                require, canonical, digest, identity)
from .hypothesis_registry import HypothesisRegistry
from .hypothesis_schema import ANCHOR_PREDICATES, SITE_PREDICATES

def hypothesis_contract():
    fields = Path(__file__).with_name("hypothesis_contract.md").read_text(encoding="utf-8").strip()
    predicates = {**ANCHOR_PREDICATES, "weather_location": SITE_PREDICATES}
    rules = "\n".join(f"{category}: {', '.join(sorted(names))}" for category, names in predicates.items())
    return fields + "\nAllowed anchor and active-site predicates by category:\n" + rules


PROMPT_PATH=Path(__file__).with_name("hypothesis_prompt.md")

@dataclass(frozen=True)
class HypothesisConfig:
    max_new_per_zone: int=2
    max_new_per_call: int=15
    max_registry_per_zone: int=12
    cooldown_steps: int=4
    retry_steps: int=4
    max_response_chars: int=60000

    def __post_init__(self):
        for k,v in vars(self).items():
            require(type(v)==int and v>0,k+" must be positive integer")
        require(self.max_new_per_zone<=self.max_registry_per_zone,"batch exceeds registry capacity")

@dataclass(frozen=True)
class ModelReply:
    text: str
    metadata: dict

def chat_completion_adapter(client,model,**kwargs):
    """Use an injected OpenAI-compatible client, matching existing controller API.
    Generic generator itself has no SDK or credential dependency.
    """
    require(not set(kwargs)&{"model","messages","response_format"},"reserved API arguments")
    def complete(messages):
        response=client.chat.completions.create(model=model,messages=messages,
                response_format={"type":"json_object"},**kwargs)
        choice=response.choices[0]
        if getattr(choice,"finish_reason",None)!="stop":
            raise RuntimeError("Incomplete model response")
        usage=getattr(response,"usage",None)
        return ModelReply(choice.message.content or "",{
            "model":getattr(response,"model",model),"response_id":getattr(response,"id",None),
            "input_tokens":getattr(usage,"prompt_tokens",None),
            "output_tokens":getattr(usage,"completion_tokens",None)})
    return complete

def zone_signature(c,z):
    """Discrete regime, not a thermal model. No history or future observations."""
    obs=c["observations"]
    def v(mapping,k): return mapping.get(k,{}).get("value")
    def band(x,thresholds):
        return None if x is None else sum(x>=t for t in thresholds)
    w=obs["weather_and_system"]; local=obs["zones"][z]
    t=v(local,"temperature"); out=v(w,"outdoor_temperature")
    gap=None if t is None or out is None else out-t
    occ=v(local,"occupancy"); pmv=v(local,"pmv")
    h=v(local,"hsp"); cs=v(local,"csp")
    # Coarse mode based on active setpoints; not inferred delivered heat.
    mode=None if t is None or h is None or cs is None else ("heat_trigger" if t<h else "cool_trigger" if t>cs else "deadband")
    paths=c["selected_paths"]
    illuminated=sorted({p["anchor"] for p in paths if p["zone"]==z and p["family"]=="solar"
                        and (p["signals"].get("unshaded_incidence_cosine") or 0)>0
                        and (p["signals"].get("direct_solar_W_m2") or 0)>=100})
    return {"solar":band(v(w,"direct_solar_radiation"),[100,500]),
            "outdoor_gap":band(gap,[-3,3]),"wind":band(v(w,"wind_speed"),[3,7]),
            "occupied":None if occ is None else occ>0,"pmv":None if pmv is None else (-1 if pmv<-.5 else 1 if pmv>.5 else 0),
            "damper":band(v(local,"damper"),[.3,.9]),"active_setpoint_mode":mode,
            "illuminated_paths":illuminated,
            "available_families":sorted({p["family"] for p in paths if p["zone"]==z})}

class HypothesisGenerator:
    def __init__(self,complete,registry:HypothesisRegistry,config=None):
        self.complete=complete; self.registry=registry; self.cfg=config or HypothesisConfig()
        self.system=PROMPT_PATH.read_text(encoding="utf-8").strip()+"\nEach object has exactly:\n"+hypothesis_contract()

    def plan(self,result,step):
        c=result.context
        require(c.get("schema")=="thermollm.condition_aware_kg.v1","wrong retrieval context schema")
        require(type(step)==int and step>=0,"step must be nonnegative integer")
        self.registry.check_site(c["active_site"])
        last=self.registry.data["events"]
        require(not last or step>=last[-1]["step"],"step precedes persisted generation attempt")
        selected={}
        for z in c["controlled_zones"]:
            if len(self.registry.records(z))>=self.cfg.max_registry_per_zone: continue
            if not any(p["zone"]==z for p in c["selected_paths"]): continue
            sig=zone_signature(c,z)
            prev=self.registry.data["attempts_by_zone"].get(z)
            if prev is None or (step-prev["step"]>=self.cfg.cooldown_steps and sig!=prev["signature"]) or (
                prev is not None and prev["failed"] and step-prev["step"]>=self.cfg.retry_steps):
                selected[z]=sig
        # Oldest/unattempted first; at least one slot per requested zone.
        ordered=sorted(selected,key=lambda z:(self.registry.data["attempts_by_zone"].get(z,{}).get("step",-1),z))
        return {z:selected[z] for z in ordered[:self.cfg.max_new_per_call]}

    def build_messages(self,result,requested):
        # Only the hypothesis model sees this projection. Keep the original
        # ranked context available to validation, diagnosis, control and audit.
        context=deepcopy(result.context)
        for path in context["selected_paths"]:
            path.pop("priority",None)
        context["selected_paths"].sort(key=lambda p:(p["zone"],p["family"],p["anchor"]))
        context["interpretation"]=context["interpretation"].replace(
            "Scores are retrieval priorities, not causal estimates or predictions.",
            "Selected pathways are presented in neutral identifier order. Selection and order do not establish causal importance.")
        user={"task":"Generate new conditional tests, not control actions.",
              "requested_zones":list(requested),"max_per_zone":self.cfg.max_new_per_zone,
              "max_total":self.cfg.max_new_per_call,
              "remaining_capacity":{z:self.cfg.max_registry_per_zone-len(self.registry.records(z)) for z in requested},
              "existing_tests":self.registry.existing_tests(requested),
              "retrieved_context":context}
        return [{"role":"system","content":self.system},{"role":"user","content":canonical(user)}]

    def run(self,result,step):
        requested=self.plan(result,step)
        if not requested: return {"status":"not_due","requested_zones":[],"inserted":[]}
        messages=self.build_messages(result,requested)
        metadata={"prompt_sha256":digest(messages),"schema":SCHEMA_VERSION}
        accepted=[]; rejected=[]; error=None; started=perf_counter()
        try:
            reply=self.complete(messages)
            if isinstance(reply,str): reply=ModelReply(reply,{})
            require(isinstance(reply,ModelReply),"invalid model adapter response")
            require(isinstance(reply.metadata,dict),"model metadata must be an object")
            canonical(reply.metadata)
            metadata["model_reply"]=reply.metadata
            require(isinstance(reply.text,str) and len(reply.text)<=self.cfg.max_response_chars,"response too large")
            metadata["response_sha256"]=digest(reply.text)
            def reject_constant(s): raise HypothesisValidationError("nonfinite JSON constant")
            def unique_pairs(pairs):
                d={}
                for k,v in pairs:
                    require(k not in d,"duplicate JSON key"); d[k]=v
                return d
            data=json.loads(reply.text,parse_constant=reject_constant,object_pairs_hook=unique_pairs)
            require(isinstance(data,dict) and set(data)=={"hypotheses"} and isinstance(data["hypotheses"],list),
                    "expected JSON hypotheses array")
            require(len(data["hypotheses"])<=self.cfg.max_new_per_call,"batch exceeds total limit")
            counts={}; ids=set()
            for i,h in enumerate(data["hypotheses"]):
                try:
                    validate_hypothesis(h,result.context,set(requested))
                    z=h["zone"]; hid=identity(h)
                    require(counts.get(z,0)<self.cfg.max_new_per_zone,"batch zone limit")
                    require(hid not in ids,"duplicate test within batch")
                    ids.add(hid); counts[z]=counts.get(z,0)+1; accepted.append(h)
                except (HypothesisValidationError,TypeError,KeyError,ValueError) as exc:
                    rejected.append({"index":i,"reason":str(exc)})
            # All invalid is a failed attempt; a valid empty list is not a failure.
            if data["hypotheses"] and not accepted: error="no valid hypotheses in model response"
        except Exception as exc:
            # No retry in same step; safe failure, recorded for scheduled retry.
            error=f"{type(exc).__name__}: {exc}"[:300]
            accepted=[]
        metadata["latency_seconds"]=round(perf_counter()-started,6)
        event=self.registry.record_attempt(step=step,site=result.context["active_site"],signatures=requested,
                accepted=accepted,rejected=rejected,context=result,metadata=metadata,
                max_per_zone=self.cfg.max_registry_per_zone,error=error)
        return {"status":"failed" if error else "generated",**event}
