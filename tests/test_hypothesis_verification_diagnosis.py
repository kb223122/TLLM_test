import copy
import json
import tempfile
import unittest
from datetime import datetime,timedelta
from pathlib import Path
from src.thermollm.kg_retriever import KGContextRetriever
from src.thermollm.hypothesis_generator import HypothesisGenerator
from src.thermollm.hypothesis_registry import HypothesisRegistry
from src.thermollm.hypothesis_schema import HypothesisValidationError, identity
from src.thermollm.operational_history import OperationalHistory, metric_value
from src.thermollm.hypothesis_verifier import HypothesisVerifier,evaluate_window
from src.thermollm.hypothesis_diagnosis import HypothesisDiagnostician,DiagnosisConfig
from src.thermollm.retrieval_rules import RetrievalConfig

ROOT=Path(__file__).resolve().parents[1]
KG=ROOT/"environment/sinergym-source/sinergym/data/buildings/5ZoneAutoDXVAVnw_physics.ttl"
AZ="USA_AZ_Davis-Monthan.AFB.722745_TMY3.epw"
START=datetime(1991,6,1,10)

class VerificationDiagnosisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.retriever=KGContextRetriever(KG)
        cls.obs=json.loads((ROOT/"examples/retrieval_step40.json").read_text())
        cls.fixture=json.loads((ROOT/"examples/hypothesis_step40_mock_response.json").read_text())
        cls.h=cls.fixture["hypotheses"][0]; cls.z=cls.h["zone"]
        cls.r0=cls.retriever.retrieve(cls.obs,AZ,START)
        cls.neighbor=next(z for z in cls.r0.context["controlled_zones"]
                         if cls.r0.context["graph"]["facts"][z]["rdfs:label"]=="SPACE5-1")

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"registry.json"
        self.registry=HypothesisRegistry(self.path,"test/5-zone/AZ")
        self.history=OperationalHistory()
        self.history.observe(40,self.r0)
        self.hid=HypothesisGenerator(lambda _:json.dumps(self.fixture),self.registry).run(self.r0,40)["inserted"][0]
        self.verifier=HypothesisVerifier(self.registry)
        self.verifier.run(self.history)
        self.r=self.r0

    def next(self,step,temp,*,action=30,solar=849.25,occupancy=2,missing_action=False,verify=True):
        prior=max(self.history.frames)
        if not missing_action: self.history.record_applied(prior,{z:[12,action] for z in self.r0.context["controlled_zones"]})
        obs={**self.obs,"sinergym:air_temperature_space2":temp,"sinergym:direct_solar_radiation":solar,
             "sinergym:air_occ_space2":occupancy}
        self.r=self.retriever.retrieve(obs,AZ,START+timedelta(minutes=15*(step-40)))
        self.history.observe(step,self.r)
        return self.verifier.run(self.history) if verify else None

    def test_support_nonoverlap_idempotence_and_status(self):
        self.next(41,30.3); ev=self.next(42,30.6)["evaluated"][0]
        self.assertEqual(ev["status"],"supported")
        self.assertEqual(self.registry.records()[0]["status"],"provisionally_supported")
        self.assertEqual(self.verifier.run(self.history)["evaluated"],[])
        self.assertEqual(self.next(43,30.7)["overlap_skipped"],1)
        self.assertEqual(self.next(44,31.0)["evaluated"][0]["status"],"supported")
        self.next(45,31.2); self.next(46,31.4)
        r=self.registry.records()[0]; self.assertEqual(r["support_count"],3); self.assertEqual(r["status"],"supported")
        self.assertEqual(len(r["evidence_ids"]),3)
        self.assertEqual(HypothesisRegistry(self.path,self.registry.scope).data,self.registry.data)

    def test_contradiction_and_mixed(self):
        self.next(41,29.6); ev=self.next(42,29.3)["evaluated"][0]
        self.assertEqual(ev["status"],"contradicted")
        self.assertLess(ev["outcome"]["delta"],-0.6)
        self.next(43,29.5); self.next(44,29.9)
        r=self.registry.records()[0]; self.assertEqual(r["status"],"mixed_evidence")
        self.assertEqual((r["support_count"],r["contradiction_count"]),(1,1))

    def test_ineligible_and_missing_actions(self):
        self.next(41,29.6,action=25); e=self.next(42,29.3)["evaluated"][0]
        self.assertEqual(e["status"],"ineligible")
        self.assertEqual(self.registry.records()[0]["contradiction_count"],0)
        e=self.next(43,29.0,missing_action=True)["evaluated"][0]
        self.assertEqual(e["status"],"missing_data")
        r=self.registry.records()[0]; self.assertEqual((r["ineligible_count"],r["missing_count"]),(1,1))
        self.assertEqual(r["status"],"unverified")

    def test_inconclusive_small_change(self):
        self.next(41,30); e=self.next(42,30.05)["evaluated"][0]
        self.assertEqual(e["status"],"inconclusive")
        self.assertEqual(self.registry.records()[0]["inconclusive_count"],1)

    def test_actual_action_not_previous_setpoint(self):
        self.next(41,29.7,action=25,verify=False); self.next(42,29.4,verify=False)
        frames=self.history.snapshot(42)
        self.assertEqual(metric_value(frames[40],"active_csp",self.z),30)
        self.assertEqual(metric_value(frames[40],"applied_csp",self.z),25)
        self.history.record_applied(42,{self.z:[12,24]})
        e=self.verifier.run(self.history)["evaluated"][0]
        self.assertEqual(e["status"],"ineligible")
        self.assertEqual(e["conditions"][2]["samples"],[{"step":40,"value":25},{"step":41,"value":30}])
        self.assertEqual(self.registry.data["operational_frames"]["42"]["applied_actions"],{})

    def test_missing_frame_pmv_and_prospective(self):
        self.next(42,29.6)
        e=next(iter(self.registry.data["verification_events"].values()))
        self.assertEqual(e["status"],"missing_data"); self.assertEqual(e["missing_steps"],[41])
        frames=self.history.snapshot()
        record=self.registry.records()[0]
        with self.assertRaises(HypothesisValidationError): evaluate_window(record,frames,39,41)
        frames[42]["zones"][self.z]["occupancy"]=0
        self.assertIsNone(metric_value(frames[42],"pmv",self.z))
        self.assertIsNone(metric_value(frames[42],"neighbor_minus_zone",self.z,"missing"))

    def test_history_immutable_and_scope(self):
        with self.assertRaises(HypothesisValidationError): self.history.record_applied(40,{"wrong":[12,30]})
        self.history.record_applied(40,{self.z:[12,30]})
        with self.assertRaises(HypothesisValidationError): self.history.record_applied(40,{self.z:[12,29]})
        bad=self.retriever.retrieve(self.obs,AZ,START+timedelta(minutes=30))
        with self.assertRaises(HypothesisValidationError): self.history.observe(41,bad)

    def diagnostic_reply(self,messages,*,invalid_ref=False,invalid_refinement=False):
        u=json.loads(messages[1]["content"])
        cases=u["cases"]; c=u["retrieved_context"]
        case=cases[self.hid]; windows=case["verification_windows"]; e=windows[-1]; eid=e["id"]
        self.assertNotIn("future",u)
        self.assertEqual({p["zone"] for p in c["selected_paths"]},{self.z})
        self.assertEqual(len(c["controlled_zones"]),5)
        self.assertEqual(len(u["pathway_coverage"][self.z]),7)
        frames={f["step"]:f for f in u["operational_frames"]}
        summary=u["window_dynamics"][eid]
        self.assertAlmostEqual(summary["zones"][self.z]["temperature"]["delta"],e["outcome"]["delta"])
        self.assertIsNotNone(summary["target_neighbor_minus_zone"][self.neighbor]["start"])
        self.assertEqual(frames[u["decision_step"]]["applied_actions"],{})
        p=next(p for p in c["selected_paths"] if p["family"]=="interzone" and
               [p["anchor"],"phys:toZone",self.neighbor] in c["graph"]["relationships"])
        edge=next(t for t in c["graph"]["relationships"] if t[0]==p["anchor"] and t[1]=="phys:viaInterface")
        start=e["start_step"]
        refs=[{"evidence_id":eid,"step":start,"metric":"neighbor_minus_zone","zone":self.z,"neighbor":self.neighbor,
               "value":metric_value(frames[start],"neighbor_minus_zone",self.z,self.neighbor)},
              {"evidence_id":eid,"step":e["end_step"],"metric":"temperature","zone":self.z,"neighbor":None,
               "value":metric_value(frames[e["end_step"]],"temperature",self.z)}]
        h=copy.deepcopy(self.h); h["categories"]=["solar","weather_location","interzone"]
        h["evidence"].append(edge); h["mechanism"]="Cooler neighboring zone may offset solar gains under otherwise comparable conditions."
        h["conditions"].append({"metric":"neighbor_minus_zone","zone":self.z,"neighbor":self.neighbor,
                                "statistic":"start","op":"le","value":-3})
        h["prediction"]["direction"]="decrease"
        if invalid_ref: refs[0]["value"]=999
        if invalid_refinement: h["prediction"]["horizon_steps"]=99
        return json.dumps({"diagnoses":[{"hypothesis_id":self.hid,"evidence_ids":[w["id"] for w in windows],
            "findings":[{"category":"interzone","assessment":"consistent_with_data","explanation":"Cooler shared neighbor is consistent with potential conductive heat loss, not proof of actual flux.",
                         "kg_evidence":[edge],"observation_refs":refs}],
            "refined_inference":"Under strong solar exposure, a cooler adjacent zone may offset warming; actual HVAC airflow and shading remain unknown.",
            "uncertainty":"Delivered cooling and surface heat flux are unmeasured; compare windows with smaller neighbor gaps.",
            "control_relevance":"If supported prospectively, account for neighboring temperatures before escalating cooling.",
            "refinement":h}]})

    def test_diagnosis_refinement_lineage_and_no_retroactive_support(self):
        self.next(41,29.6); self.next(42,29.3)
        d=HypothesisDiagnostician(self.diagnostic_reply,self.registry,self.retriever)
        result=d.run(self.r,self.history,42)
        self.assertEqual(result["status"],"diagnosed",result)
        self.assertEqual(len(result["inserted_refinements"]),1)
        rid=result["inserted_refinements"][0]; rec=self.registry.data["records"][rid]
        self.assertEqual(rec["parent_hypothesis_id"],self.hid)
        self.assertEqual(rec["status"],"unverified"); self.assertEqual(rec["support_count"],0)
        insight=self.registry.diagnostic_insights(self.z)[0]
        self.assertEqual(insight["refinement_status"],"unverified")
        self.assertEqual(insight["parent_counts"]["contradiction_count"],1)
        self.assertEqual(self.registry.data["records"][self.hid]["hypothesis"],self.h)
        self.assertEqual(self.registry.data["records"][self.hid]["contradiction_count"],1)
        self.assertEqual(self.verifier.run(self.history)["evaluated"],[])
        self.assertEqual(d.run(self.r,self.history,42)["status"],"not_due")
        self.next(43,29.1)
        self.assertEqual(rec["evidence_ids"],[])

    def test_false_citations_rejected_and_invalid_refinement_not_inserted(self):
        self.next(41,29.6); self.next(42,29.3)
        d=HypothesisDiagnostician(lambda m:self.diagnostic_reply(m,invalid_ref=True),self.registry,self.retriever)
        r=d.run(self.r,self.history,42); self.assertEqual(r["status"],"failed")
        self.assertEqual(len(self.registry.data["diagnoses"]),0)
        self.assertFalse(d.plan(43))
        # Later retry: legitimate diagnosis survives malformed new test.
        self.next(43,29.5); self.next(44,29.8); self.next(45,29.9); self.next(46,30.1)
        d=HypothesisDiagnostician(lambda m:self.diagnostic_reply(m,invalid_refinement=True),self.registry,self.retriever)
        r=d.run(self.r,self.history,46)
        self.assertEqual(r["status"],"diagnosed",r)
        self.assertEqual(r["inserted_refinements"],[])
        self.assertTrue(any(e["stage"]=="refinement" for e in r["rejected"]))
        self.assertEqual(len(self.registry.records()),1)

    def test_budget_failure_without_model_call(self):
        self.next(41,29.6); self.next(42,29.3)
        called=[]
        d=HypothesisDiagnostician(lambda m:called.append(m),self.registry,self.retriever,
                                 DiagnosisConfig(max_kg_bytes=100,max_input_bytes=200))
        r=d.run(self.r,self.history,42)
        self.assertEqual(r["status"],"failed"); self.assertEqual(called,[])
        self.assertFalse(d.plan(43))

    def test_focus_and_default_retrieval_unchanged(self):
        c=self.retriever.retrieve(self.obs,AZ,START,focus_zones={self.z},
                                  config=RetrievalConfig(max_packets_per_zone=20,max_context_bytes=100000))
        self.assertEqual({p["family"] for p in c.context["selected_paths"]},{"solar","envelope","thermal_storage","interzone","internal_gains","air_exchange","hvac"})
        self.assertTrue(all(t in self.retriever.graph for t in c.triples))
        self.assertEqual(self.retriever.retrieve(self.obs,AZ,START).prompt_text,self.r0.prompt_text)

if __name__=="__main__": unittest.main()
