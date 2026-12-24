"""Run Component 3/4 against real graph and illustrative 10:00–10:30 trace.
No simulator or live LLM call. Run from root with python -m examples.verification_diagnosis_demo.
"""
import copy
import json
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from src.thermollm.kg_retriever import KGContextRetriever
from src.thermollm.hypothesis_generator import HypothesisGenerator
from src.thermollm.hypothesis_registry import HypothesisRegistry
from src.thermollm.operational_history import OperationalHistory, metric_value
from src.thermollm.hypothesis_verifier import HypothesisVerifier
from src.thermollm.hypothesis_diagnosis import HypothesisDiagnostician

def main():
    root=Path(__file__).resolve().parents[1]
    graph=root/"environment/sinergym-source/sinergym/data/buildings/5ZoneAutoDXVAVnw_physics.ttl"
    obs=json.loads((root/"examples/retrieval_step40.json").read_text())
    mock=(root/"examples/hypothesis_step40_mock_response.json").read_text()
    h=json.loads(mock)["hypotheses"][0]
    z=h["zone"]
    site="USA_AZ_Davis-Monthan.AFB.722745_TMY3.epw"
    start=datetime(1991,6,1,10)
    retriever=KGContextRetriever(graph)
    history=OperationalHistory()
    with tempfile.TemporaryDirectory() as tmp:
        registry=HypothesisRegistry(Path(tmp)/"registry.json","illustrative/5-zone/AZ/step40")
        r=retriever.retrieve(obs,site,start)
        history.observe(40,r)
        hid=HypothesisGenerator(lambda _:mock,registry).run(r,40)["inserted"][0]
        verifier=HypothesisVerifier(registry)
        verifier.run(history)
        for step,temperature in ((41,29.6),(42,29.3)):
            # Chosen mock actual actions and hypothetical future observations;
            # these are not EnergyPlus simulation outcomes.
            history.record_applied(step-1,{zone:[12,30] for zone in r.context["controlled_zones"]})
            r=retriever.retrieve({**obs,"sinergym:air_temperature_space2":temperature},
                                 site,start+timedelta(minutes=15*(step-40)))
            history.observe(step,r)
            verification=verifier.run(history)
        e=verification["evaluated"][0]
        def mock_diagnostic(messages):
            u=json.loads(messages[1]["content"])
            c=u["retrieved_context"]; frames={f["step"]:f for f in u["operational_frames"]}
            neighbor=next(zone for zone in c["controlled_zones"] if c["graph"]["facts"][zone]["rdfs:label"]=="SPACE5-1")
            path=next(p for p in c["selected_paths"] if p["family"]=="interzone" and
                      [p["anchor"],"phys:toZone",neighbor] in c["graph"]["relationships"])
            edge=next(t for t in c["graph"]["relationships"] if t[0]==path["anchor"] and t[1]=="phys:viaInterface")
            refined=copy.deepcopy(h); refined["categories"].append("interzone")
            refined["evidence"].append(edge)
            refined["mechanism"]="A cooler adjacent zone may offset solar warming under comparable conditions."
            refined["conditions"].append({"metric":"neighbor_minus_zone","zone":z,"neighbor":neighbor,"statistic":"start","op":"le","value":-3})
            refined["prediction"]["direction"]="decrease"
            return json.dumps({"diagnoses":[{"hypothesis_id":hid,"evidence_ids":[e["id"]],
                "findings":[{"category":"interzone","assessment":"consistent_with_data",
                              "explanation":"The cooler shared neighbor is consistent with potential conductive loss; actual heat flux is unknown.",
                              "kg_evidence":[edge],
                              "observation_refs":[{"evidence_id":e["id"],"step":40,"metric":"neighbor_minus_zone",
                               "zone":z,"neighbor":neighbor,"value":metric_value(frames[40],"neighbor_minus_zone",z,neighbor)},
                               {"evidence_id":e["id"],"step":42,"metric":"temperature","zone":z,"neighbor":None,
                               "value":metric_value(frames[42],"temperature",z)}]}],
                "refined_inference":"Cooler neighboring-zone temperatures may offset solar warming; delivered HVAC cooling and shading are competing explanations.",
                "uncertainty":"Compare eligible windows with smaller neighbor temperature differences and different confirmed cooling actions; no measured heat flux.",
                "control_relevance":"If supported prospectively, consider the neighboring temperatures when assessing the need for cooling.",
                "refinement":refined}]})
        diagnostic=HypothesisDiagnostician(mock_diagnostic,registry,retriever).run(r,history,42)
        print(json.dumps({"trace":"illustrative follow-up, mock LLM; no simulation",
                          "verification":e,"diagnostic_status":diagnostic["status"],
                          "refinement_ids":diagnostic["inserted_refinements"],
                          "insight":registry.diagnostic_insights(z,1)},indent=2))
if __name__=="__main__": main()
