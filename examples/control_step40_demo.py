"""Illustrative mock control output with actual five-zone KG/10:00 snapshot.
Run: python -m examples.control_step40_demo [--direct] [--five-step]
No simulation or live model invocation; mock setpoints are examples, not recommendations.
"""
import argparse
import json
import tempfile
from pathlib import Path
from src.thermollm.revised_runtime import RevisedRuntime
from src.thermollm.control_decision import ControlConfig

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--direct",action="store_true")
    parser.add_argument("--five-step",action="store_true")
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    names=[f"SPACE{i}-1" for i in range(1,6)]
    cfg=ControlConfig(action_impact=not args.direct,five_step_planning=args.five_step)
    obs=json.loads((root/"examples/retrieval_step40.json").read_text())
    with tempfile.TemporaryDirectory() as tmp:
        rt=RevisedRuntime(kg_path=root/"environment/sinergym-source/sinergym/data/buildings/5ZoneAutoDXVAVnw_physics.ttl",
            weather_filename="USA_AZ_Davis-Monthan.AFB.722745_TMY3.epw",zone_names=names,
            output_dir=tmp,scope="mock-control-step40",control_config=cfg)
        messages,payload=rt.prepare(40,obs,"1991-06-01T10:00:00")
        data={"actions":{},"justification":{},"coordination":"Illustrative joint selection; no load or comfort prediction."}
        if cfg.action_impact: data.update(candidate_assessments={},selected_candidate={})
        if cfg.five_step_planning: data["five_step_plan"]={}
        for name,z in rt.zone_ids.items():
            row=payload["retrieved_context"]["observations"]["zones"][z]
            occupied=(row.get("occupancy",{}).get("value") or 0)>0
            warm=(row.get("pmv",{}).get("value") or 0)>.5
            pairs=[[12,26.5],[12,27.5],[12,30]] if occupied and warm else [[12,30],[12,28.5],[20,28]]
            data["actions"][z]=pairs[0]
            data["justification"][z]={"summary":"Mock choice using the supplied current comfort state.","evidence_refs":[]}
            if cfg.action_impact:
                data["candidate_assessments"][z]=[{"id":cid,"action":pair,
                    "thermal_response":"Illustrative conditional response; not simulated.",
                    "comfort_risk":"Uncertain.","relative_energy":"Uncertain joint demand.",
                    "cross_zone_effect":"Shared HVAC and thermal coupling possible.","evidence_refs":[],
                    "uncertainty":"Actual delivered HVAC and future disturbances unknown."} for cid,pair in zip("ABC",pairs)]
                data["selected_candidate"][z]="A"
            if cfg.five_step_planning: data["five_step_plan"][z]=[pairs[0],pairs[1],pairs[1],pairs[2],pairs[2]]
        _,plans,validated=rt.parse(json.dumps(data),"stop")
        z=rt.zone_ids["SPACE2-1"]
        print(json.dumps({"mock_only":True,"action_impact":cfg.action_impact,"five_step":cfg.five_step_planning,
            "zone2_candidates":validated.get("candidate_assessments",{}).get(z),
            "zone2_plan":plans["SPACE2-1"],"current_actions":{n:p[0] for n,p in plans.items()},
            "input_bytes":len(messages[1]["content"].encode()),"executed":False},indent=2))
if __name__=="__main__": main()
