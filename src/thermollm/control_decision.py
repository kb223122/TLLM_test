"""Component 5: optional explicit action-impact comparison and optional planning."""
from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
import json
from math import isclose
from .hypothesis_schema import require, fields, finite, bounded_text, canonical, digest
from .control_context import ControlContextConfig, build_control_context

PROMPT=Path(__file__).with_name("control_prompt.md")
PROMPTS={"full":PROMPT,"no_direct_kg":Path(__file__).with_name("control_prompt_no_direct_kg.md"),
         "insights_only":Path(__file__).with_name("control_prompt_insights_only.md")}

@dataclass(frozen=True)
class ControlConfig:
    action_impact:bool=True
    five_step_planning:bool=False
    hsp_min:float=12.0
    hsp_max:float=23.25
    csp_min:float=23.25
    csp_max:float=30.0
    min_deadband:float=.25
    pmv_source:str="custom"
    max_response_chars:int=120000
    def __post_init__(self):
        require(type(self.action_impact)==bool and type(self.five_step_planning)==bool,"mode switches must be bool")
        require(all(finite(x) for x in (self.hsp_min,self.hsp_max,self.csp_min,self.csp_max,self.min_deadband)),
                "action constraints must be finite")
        require(self.hsp_min<=self.hsp_max and self.csp_min<=self.csp_max and self.min_deadband>=0
                and self.csp_max>self.hsp_min and self.csp_max-self.hsp_min>=self.min_deadband,"infeasible action bounds")
        require(self.pmv_source in ("custom","energyplus"),"unknown PMV source")
        require(type(self.max_response_chars)==int and self.max_response_chars>0,"response budget must be positive")

def validate_pair(pair,cfg):
    require(isinstance(pair,list) and len(pair)==2 and all(finite(x) for x in pair),"expected finite [HSP,CSP]")
    h,c=pair
    require(cfg.hsp_min<=h<=cfg.hsp_max and cfg.csp_min<=c<=cfg.csp_max and h<c
            and (c-h>=cfg.min_deadband or isclose(c-h,cfg.min_deadband,abs_tol=1e-10)),"action bounds/deadband violated")
    return [float(h),float(c)]

def _refs(refs,allowed):
    require(isinstance(refs,list) and len(refs)<=6 and all(isinstance(r,str) and r in allowed for r in refs)
            and len(set(refs))==len(refs),"invalid or unavailable evidence references")

def _zone_map(value,zones,name):
    require(isinstance(value,dict) and set(value)==set(zones),name+": missing or extra controlled zones")

def parse_control_response(raw,payload,cfg):
    require(isinstance(raw,str) and len(raw)<=cfg.max_response_chars,"response exceeds size budget")
    def unique(pairs):
        d={}
        for k,v in pairs:
            require(k not in d,"duplicate JSON key"); d[k]=v
        return d
    def reject(s): raise ValueError("nonfinite JSON constant")
    data=json.loads(raw,object_pairs_hook=unique,parse_constant=reject)
    keys="actions justification coordination"
    if cfg.action_impact: keys+=" candidate_assessments selected_candidate"
    if cfg.five_step_planning: keys+=" five_step_plan"
    fields(data,keys,"control output")
    zones=payload["retrieved_context"]["controlled_zones"]
    allowed=payload["allowed_evidence_refs_by_zone"]
    for name in ("actions","justification"): _zone_map(data[name],zones,name)
    bounded_text(data["coordination"],400,"joint coordination")
    for z in zones:
        data["actions"][z]=validate_pair(data["actions"][z],cfg)
        just=data["justification"][z]; fields(just,"summary evidence_refs","justification")
        bounded_text(just["summary"],300,"justification summary"); _refs(just["evidence_refs"],allowed[z])
    if cfg.action_impact:
        _zone_map(data["candidate_assessments"],zones,"candidate assessments")
        _zone_map(data["selected_candidate"],zones,"selected candidate")
        for z in zones:
            entries=data["candidate_assessments"][z]
            require(isinstance(entries,list) and len(entries)==3,"exactly three candidates per zone")
            actions={}; pairs=set()
            for row in entries:
                fields(row,"id action thermal_response comfort_risk relative_energy cross_zone_effect evidence_refs uncertainty","candidate")
                cid=row["id"]; require(cid in ("A","B","C") and cid not in actions,"candidate IDs must be A/B/C")
                pair=validate_pair(row["action"],cfg); row["action"]=pair
                require(tuple(pair) not in pairs,"candidate actions must be distinct"); pairs.add(tuple(pair)); actions[cid]=pair
                for field in ("thermal_response","comfort_risk","relative_energy","cross_zone_effect","uncertainty"):
                    bounded_text(row[field],180,field)
                _refs(row["evidence_refs"],allowed[z])
            selection=data["selected_candidate"][z]
            require(isinstance(selection,str) and selection in actions and actions[selection]==data["actions"][z],
                    "current action must exactly match selected candidate")
    if cfg.five_step_planning:
        _zone_map(data["five_step_plan"],zones,"five step plan")
        for z in zones:
            plan=data["five_step_plan"][z]
            require(isinstance(plan,list) and len(plan)==5,"five step plan must have exactly five pairs")
            data["five_step_plan"][z]=[validate_pair(p,cfg) for p in plan]
            require(data["five_step_plan"][z][0]==data["actions"][z],"plan index zero must equal current action")
    return data

class ControlDecision:
    def __init__(self,config=None,context_config=None):
        self.cfg=config or ControlConfig(); self.context_config=context_config or ControlContextConfig()

    def messages(self,result,history,registry,step):
        payload=build_control_context(result,history,registry,step,self.context_config)
        payload["action_constraints"]={k:getattr(self.cfg,k) for k in ("hsp_min","hsp_max","csp_min","csp_max","min_deadband")}
        payload["comfort_model"]={"source":self.cfg.pmv_source,"occupied_pmv_bounds":[-.5,.5],
            "custom_assumptions":({"mean_radiant_temperature":"zone air temperature","relative_humidity_percent":40,
                "air_speed_m_s":.15,"metabolic_rate_met":1.1,"clothing_insulation_clo":{"June_to_September":.5,"other_months":1.0}}
                if self.cfg.pmv_source=="custom" else None)}
        common=PROMPTS[self.context_config.variant].read_text().strip()
        contract='\nReturn JSON with exactly {"actions":{zone:[HSP,CSP]}, "justification":{zone:{"summary":"<=300 chars","evidence_refs":[IDs]}}, "coordination":"<=400 chars"'
        if self.cfg.action_impact:
            common+="\nEXPLICIT IMPACT MODE: Generate exactly three distinct, meaningful feasible candidate pairs A/B/C per zone, dynamically tailored to the actual state and evidence, not predefined mild/moderate/strong or maintain/relax templates. Compare their plausible conditional near-term thermal response, occupied comfort risk, relative system energy implications and cross-zone/shared HVAC interactions. If evidence for an interaction is missing, state \"insufficient evidence\" in cross_zone_effect. Assess uncertainty and cite only supplied IDs. Do not invent numeric outcomes. Compare them before selecting one, coordinating choices jointly across zones. Alternatives are not independently simulated. Select exactly one evaluated pair per zone; do not combine or change the selected pair."
            contract+=', "candidate_assessments":{zone:[{"id":"A","action":[HSP,CSP],"thermal_response":"<=180 chars","comfort_risk":"<=180 chars","relative_energy":"<=180 chars","cross_zone_effect":"<=180 chars","evidence_refs":[IDs],"uncertainty":"<=180 chars"}, same for B,C]}, "selected_candidate":{zone:"A" or "B" or "C"}'
        else:
            common+="\nDIRECT MODE: Select the coordinated current actions directly from the same evidence and objectives. Do not output candidate assessments or candidate IDs."
        if self.cfg.five_step_planning:
            common+="\nFIVE-STEP MODE: Also produce five provisional pairs (current plus four following 15-minute steps), based only on conditional persistence and uncertainty. Index 0 must equal the chosen current action; remaining pairs are tentative, never executed without reassessment. No forecast is available."
            contract+=', "five_step_plan":{zone:[[HSP,CSP] repeated exactly 5 pairs]}'
        else:
            common+="\nSINGLE-STEP MODE: Output only current actions; no future setpoint plan. Consider delayed effects qualitatively."
        contract+="}. All zone maps must contain exactly the controlled stable IDs. Reference lists contain at most six distinct allowed IDs for that zone. Output valid JSON only."
        messages=[{"role":"system","content":common+contract},{"role":"user","content":canonical(payload)}]
        require(len(canonical(messages).encode())<=self.context_config.max_input_bytes,"control prompt exceeds input budget")
        return messages,payload

    def parse(self,raw,payload):
        return parse_control_response(raw,payload,self.cfg)
