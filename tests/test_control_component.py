import copy
import json
import tempfile
import unittest
from datetime import datetime,timedelta
from pathlib import Path
from types import SimpleNamespace
from src.thermollm.kg_retriever import KGContextRetriever
from src.thermollm.hypothesis_registry import HypothesisRegistry
from src.thermollm.hypothesis_generator import HypothesisGenerator
from src.thermollm.hypothesis_verifier import HypothesisVerifier
from src.thermollm.operational_history import OperationalHistory
from src.thermollm.control_context import build_control_context,ControlContextConfig
from src.thermollm.control_decision import ControlDecision,ControlConfig,parse_control_response
from src.thermollm.revised_runtime import RevisedRuntime,LoggedAuxiliaryModel

ROOT=Path(__file__).resolve().parents[1]
KG=ROOT/"environment/sinergym-source/sinergym/data/buildings/5ZoneAutoDXVAVnw_physics.ttl"
AZ="USA_AZ_Davis-Monthan.AFB.722745_TMY3.epw"; START=datetime(1991,6,1,10)
NAMES=[f"SPACE{i}-1" for i in range(1,6)]

def mock_output(payload,cfg):
    """Test fixture only, not the action-generation algorithm."""
    zones=payload["retrieved_context"]["controlled_zones"]
    actions={}; just={}; candidates={}; selections={}; plans={}
    for z in zones:
        obs=payload["retrieved_context"]["observations"]["zones"][z]
        occupied=(obs.get("occupancy",{}).get("value") or 0)>0
        hot=(obs.get("pmv",{}).get("value") or 0)>.5
        pairs=[[12,26.5],[12,27.5],[12,30]] if occupied and hot else [[12,30],[12,28.5],[20,28]]
        actions[z]=pairs[0]; just[z]={"summary":"Illustrative conditional action choice.","evidence_refs":[]}
        candidates[z]=[{"id":cid,"action":pair,"thermal_response":"Conditional possible response.",
            "comfort_risk":"Uncertain without future observations.","relative_energy":"Could change demand.",
            "cross_zone_effect":"Shared equipment may couple zones.","evidence_refs":[],
            "uncertainty":"Delivered cooling unknown."} for cid,pair in zip("ABC",pairs)]
        selections[z]="A"; plans[z]=[pairs[0],pairs[1],pairs[1],pairs[2],pairs[2]]
    data={"actions":actions,"justification":just,"coordination":"Illustrative coordination across all zones."}
    if cfg.action_impact: data.update(candidate_assessments=candidates,selected_candidate=selections)
    if cfg.five_step_planning: data["five_step_plan"]=plans
    return data

class ControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.retriever=KGContextRetriever(KG)
        cls.obs=json.loads((ROOT/"examples/retrieval_step40.json").read_text())
        cls.fixture=(ROOT/"examples/hypothesis_step40_mock_response.json").read_text()
        cls.z=json.loads(cls.fixture)["hypotheses"][0]["zone"]
        cls.r0=cls.retriever.retrieve(cls.obs,AZ,START)

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.registry=HypothesisRegistry(Path(self.temp.name)/"registry.json","test-control")
        self.history=OperationalHistory(); self.history.observe(40,self.r0)
        self.hid=HypothesisGenerator(lambda m:self.fixture,self.registry).run(self.r0,40)["inserted"][0]
        self.verifier=HypothesisVerifier(self.registry); self.verifier.run(self.history)

    def advance(self,step,temp,csp=30):
        prev=max(self.history.frames)
        self.history.record_applied(prev,{z:[12,csp] for z in self.r0.context["controlled_zones"]})
        self.r=self.retriever.retrieve({**self.obs,"sinergym:air_temperature_space2":temp},
                                     AZ,START+timedelta(minutes=15*(step-40)))
        self.history.observe(step,self.r); self.verifier.run(self.history)
        return self.r

    def test_four_independent_modes_identical_user_context(self):
        inputs=[]
        for impact in (False,True):
            for plan in (False,True):
                cfg=ControlConfig(action_impact=impact,five_step_planning=plan)
                d=ControlDecision(cfg)
                messages,payload=d.messages(self.r0,self.history,self.registry,40)
                inputs.append(messages[1]["content"])
                out=d.parse(json.dumps(mock_output(payload,cfg)),payload)
                self.assertEqual("candidate_assessments" in out,impact)
                self.assertEqual("five_step_plan" in out,plan)
                self.assertEqual(len(out["actions"]),5)
        self.assertEqual(len(set(inputs)),1)

    def test_candidate_count_distinct_selection_and_refs(self):
        d=ControlDecision(); _,p=d.messages(self.r0,self.history,self.registry,40)
        base=mock_output(p,d.cfg)
        for error in ("count","duplicate","selected","pair","ref","bool","extra","deadband"):
            x=copy.deepcopy(base)
            if error=="count": x["candidate_assessments"][self.z].pop()
            elif error=="duplicate": x["candidate_assessments"][self.z][1]["action"]=x["actions"][self.z]
            elif error=="selected": x["selected_candidate"][self.z]="B"
            elif error=="pair": x["candidate_assessments"][self.z][0]["action"]=[12,31]
            elif error=="ref": x["candidate_assessments"][self.z][0]["evidence_refs"]=["H_invented"]
            elif error=="bool": x["actions"][self.z]=[True,26]
            elif error=="extra": x["forecast"]={}
            elif error=="deadband": x["candidate_assessments"][self.z][2]["action"]=[23.25,23.3]
            with self.subTest(error=error),self.assertRaises(ValueError): d.parse(json.dumps(x),p)

    def test_plan_index_zero_and_disabled_extra(self):
        for impact in (False,True):
            d=ControlDecision(ControlConfig(action_impact=impact,five_step_planning=True))
            _,p=d.messages(self.r0,self.history,self.registry,40)
            x=mock_output(p,d.cfg); x["five_step_plan"][self.z][0]=[12,29]
            with self.assertRaises(ValueError): d.parse(json.dumps(x),p)
            x=mock_output(p,d.cfg); x["five_step_plan"][self.z][4]=[10,30]
            with self.assertRaises(ValueError): d.parse(json.dumps(x),p)
        direct=ControlDecision(ControlConfig(action_impact=False))
        _,p=direct.messages(self.r0,self.history,self.registry,40)
        with self.assertRaises(ValueError): direct.parse(json.dumps(mock_output(p,ControlConfig())),p)

    def test_relevant_completed_transitions_and_conflicting_evidence(self):
        self.advance(41,29.6); r=self.advance(42,29.3)
        payload=build_control_context(r,self.history,self.registry,42)
        e=payload["zone_evidence"][self.z]
        self.assertEqual(e["hypotheses"][0]["status"],"provisionally_contradicted")
        self.assertEqual(e["hypotheses"][0]["verification_windows"][0]["status"],"contradicted")
        self.assertTrue(any(x["current_check"]=="unknown_future" for x in e["hypotheses"][0]["current_guard_checks"]))
        self.assertEqual(len(e["comparable_transitions"]),2)
        self.assertTrue(all(t["end_step"]<=42 for t in e["comparable_transitions"]))
        self.assertTrue(all(self.z in t["actual_joint_actions"] for t in e["comparable_transitions"]))
        self.assertEqual(payload["operational_frames"][-1]["applied_actions"],{})
        self.assertIn(e["comparable_transitions"][0]["id"],payload["allowed_evidence_refs_by_zone"][self.z])

    def test_missing_action_no_fabricated_transition_and_budget(self):
        r=self.retriever.retrieve(self.obs,AZ,START+timedelta(minutes=15))
        self.history.observe(41,r); self.verifier.run(self.history)
        payload=build_control_context(r,self.history,self.registry,41)
        self.assertEqual(payload["zone_evidence"][self.z]["comparable_transitions"],[])
        with self.assertRaises(ValueError):
            build_control_context(r,self.history,self.registry,41,ControlContextConfig(max_input_bytes=100))

    def test_runtime_bridge_and_actual_only(self):
        config=ControlConfig(action_impact=True,five_step_planning=True)
        runtime=RevisedRuntime(kg_path=KG,weather_filename=AZ,zone_names=NAMES,
            output_dir=Path(self.temp.name)/"runtime",scope="runtime-episode",control_config=config)
        messages,p=runtime.prepare(40,self.obs,START)
        data=mock_output(p,config); reasons,plans,out=runtime.parse(json.dumps(data),"stop")
        self.assertEqual(set(plans),set(NAMES)); self.assertEqual(len(plans["SPACE2-1"]),5)
        vector=[x for name in NAMES for x in plans[name][0]]
        self.assertFalse(runtime.record_transition(40,vector,False))
        self.assertTrue(runtime.record_transition(40,vector,True))
        r1={**self.obs,"sinergym:air_temperature_space2":29.6}
        _,p=runtime.prepare(41,r1,START+timedelta(minutes=15))
        actual=p["operational_frames"][0]["applied_actions"][runtime.zone_ids["SPACE2-1"]]
        self.assertEqual(actual,plans["SPACE2-1"][0]); self.assertNotEqual(actual,plans["SPACE2-1"][1])
        self.assertEqual(p["operational_frames"][-1]["applied_actions"],{})
        with self.assertRaises(ValueError): runtime.parse(json.dumps(data),"length")
        self.assertEqual(runtime.last_stage["generation"],None)

    def test_auxiliary_usage_separate_and_no_control_retry(self):
        requests=[]
        def create(**kwargs):
            requests.append(kwargs)
            return SimpleNamespace(model="mock",id="m",usage=SimpleNamespace(prompt_tokens=123,completion_tokens=22),
                choices=[SimpleNamespace(finish_reason="stop",message=SimpleNamespace(content=self.fixture))])
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        outdir=Path(self.temp.name)/"aux"
        aux=LoggedAuxiliaryModel(client,"mock",{},outdir/"aux.jsonl")
        runtime=RevisedRuntime(kg_path=KG,weather_filename=AZ,zone_names=NAMES,output_dir=outdir,
            scope="aux-runtime",auxiliary=aux)
        messages,p=runtime.prepare(40,self.obs,START)
        self.assertEqual(len(requests),1); self.assertEqual(aux.summary()["known_input_tokens"],123)
        runtime.parse(json.dumps(mock_output(p,runtime.control.cfg)),"stop")
        self.assertEqual(len(requests),1)  # parse never makes another call
        self.assertEqual(len(runtime.registry.records()),1)
        row=json.loads(aux.path.read_text().splitlines()[0]); self.assertEqual(row["stage"],"hypothesis_generation")

if __name__=="__main__": unittest.main()
