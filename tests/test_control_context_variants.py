"""Context-only ablation tests with an actual KG and validated mock evidence."""
import copy
import json
import tempfile
import unittest
from datetime import datetime,timedelta
from pathlib import Path
from unittest.mock import patch
import os
import runpy
from src.thermollm.kg_retriever import KGContextRetriever
from src.thermollm.hypothesis_registry import HypothesisRegistry
from src.thermollm.hypothesis_generator import HypothesisGenerator
from src.thermollm.hypothesis_verifier import HypothesisVerifier
from src.thermollm.hypothesis_diagnosis import HypothesisDiagnostician
from src.thermollm.operational_history import OperationalHistory
from src.thermollm.control_context import ControlContextConfig
from src.thermollm.control_decision import ControlConfig,ControlDecision
from src.thermollm.control_context_variants import VARIANTS
from src.thermollm import controller_revised,controller_revised_no_direct_kg,controller_revised_insights_only

ROOT=Path(__file__).resolve().parents[1]
KG=ROOT/"environment/sinergym-source/sinergym/data/buildings/5ZoneAutoDXVAVnw_physics.ttl"
AZ="USA_AZ_Davis-Monthan.AFB.722745_TMY3.epw"
START=datetime(1991,6,1,10)

def nested_keys(obj):
    if isinstance(obj,dict):
        for k,v in obj.items():
            yield k
            yield from nested_keys(v)
    elif isinstance(obj,list):
        for v in obj: yield from nested_keys(v)

class ContextVariantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.retriever=KGContextRetriever(KG)
        obs=json.loads((ROOT/"examples/retrieval_step40.json").read_text())
        fixture=(ROOT/"examples/hypothesis_step40_mock_response.json").read_text()
        cls.h=json.loads(fixture)["hypotheses"][0]; cls.z=cls.h["zone"]
        cls.registry=HypothesisRegistry(Path(cls.temp.name)/"registry.json","context-variant-test")
        cls.history=OperationalHistory()
        r=cls.retriever.retrieve(obs,AZ,START)
        cls.history.observe(40,r)
        cls.hid=HypothesisGenerator(lambda _:fixture,cls.registry).run(r,40)["inserted"][0]
        verifier=HypothesisVerifier(cls.registry); verifier.run(cls.history)
        for step,temp in ((41,29.6),(42,29.3)):
            cls.history.record_applied(step-1,{z:[12,30] for z in r.context["controlled_zones"]})
            r=cls.retriever.retrieve({**obs,"sinergym:air_temperature_space2":temp},AZ,START+timedelta(minutes=15*(step-40)))
            cls.history.observe(step,r); verifier.run(cls.history)
        cls.r=r
        def diagnose(messages):
            u=json.loads(messages[1]["content"])
            case=u["cases"][cls.hid]; e=case["verification_windows"][0]
            refined=copy.deepcopy(cls.h); refined["prediction"]["horizon_steps"]=3
            return json.dumps({"diagnoses":[{
                "hypothesis_id":cls.hid,"evidence_ids":[e["id"]],
                "findings":[{"category":"solar","assessment":"competing_explanation",
                    "explanation":"Solar exposure may contribute, but the observed cooling contradicts expected warming.",
                    "kg_evidence":cls.h["evidence"][:1],
                    "observation_refs":[{"evidence_id":e["id"],"step":42,"metric":"temperature","zone":cls.z,"neighbor":None,"value":29.3}]}],
                "refined_inference":"The selected thermal response may be delayed or offset by other influences.",
                "uncertainty":"Actual delivered cooling and heat flux are unknown.",
                "control_relevance":"Consider uncertainty when deciding whether to request additional cooling.",
                "refinement":refined}]})
        result=HypothesisDiagnostician(diagnose,cls.registry,cls.retriever).run(r,cls.history,42)
        assert result["status"]=="diagnosed",result
        assert result["inserted_refinements"],result

    @classmethod
    def tearDownClass(cls): cls.temp.cleanup()

    def get(self,variant,impact=True,plan=False):
        d=ControlDecision(ControlConfig(action_impact=impact,five_step_planning=plan),ControlContextConfig(variant=variant))
        messages,p=d.messages(self.r,self.history,self.registry,42)
        return d,messages,p

    def test_current_values_and_derived_hypotheses_in_all_arms(self):
        outputs=[self.get(v)[2] for v in VARIANTS]
        for p in outputs:
            c=p["retrieved_context"]
            self.assertEqual(c["controlled_zones"],self.r.context["controlled_zones"])
            self.assertEqual(c["observations"]["zones"][self.z]["temperature"]["value"],29.3)
            self.assertEqual(c["observations"]["weather_and_system"]["direct_solar_radiation"]["value"],
                             self.r.context["observations"]["weather_and_system"]["direct_solar_radiation"]["value"])
            self.assertTrue(p["zone_evidence"][self.z]["diagnostic_insights"])
        expected=[h["id"] for h in outputs[0]["zone_evidence"][self.z]["hypotheses"]]
        for p in outputs[1:]: self.assertEqual([h["id"] for h in p["zone_evidence"][self.z]["hypotheses"]],expected)

    def test_no_direct_graph_including_nested_citations(self):
        _,_,full=self.get("full")
        self.assertIn("graph",full["retrieved_context"])
        self.assertIn("selected_paths",full["retrieved_context"])
        for mode in ("no_direct_kg","insights_only"):
            _,_,p=self.get(mode)
            keys=set(nested_keys(p))
            for forbidden in ("graph","relationships","selected_paths","kg_evidence","kg_uri_map","evidence","active_site",
                              "point","ref","neighbor_temperatures_start","neighbor_temperatures_end"):
                with self.subTest(mode=mode,forbidden=forbidden): self.assertNotIn(forbidden,keys)
            self.assertTrue(all(ref.startswith(("H_","D_","E_","T_")) for refs in p["allowed_evidence_refs_by_zone"].values() for ref in refs))
            self.assertTrue(p["zone_evidence"][self.z]["diagnostic_insights"][0]["refinement_test"])
        # Projection never deletes source facts from the registry.
        self.assertTrue(self.registry.data["records"][self.hid]["hypothesis"]["evidence"])
        self.assertTrue(next(iter(self.registry.data["diagnoses"].values()))["diagnosis"]["findings"][0]["kg_evidence"])

    def test_history_removal_including_indirect_samples(self):
        _,_,p=self.get("no_direct_kg")
        self.assertEqual(len(p["operational_frames"]),3)
        self.assertTrue(p["zone_evidence"][self.z]["comparable_transitions"])
        self.assertIn("samples",set(nested_keys(p)))
        _,_,q=self.get("insights_only")
        keys=set(nested_keys(q))
        for forbidden in ("operational_frames","comparable_transitions","verification_windows","samples","statistic_value",
                          "observation_refs","start_value","end_value","start_step","end_step","actual_joint_actions","applied_actions"):
            with self.subTest(forbidden=forbidden): self.assertNotIn(forbidden,keys)
        self.assertIn("verification_summaries",keys)
        self.assertIn("delta",keys)
        self.assertTrue(all(not r.startswith("T_") for refs in q["allowed_evidence_refs_by_zone"].values() for r in refs))
        # Summary reports contradiction, without the raw transition or endpoints.
        h=next(h for h in q["zone_evidence"][self.z]["hypotheses"] if h["id"]==self.hid)
        self.assertEqual(h["status"],"provisionally_contradicted")
        self.assertEqual(h["verification_summaries"][0]["status"],"contradicted")
        self.assertAlmostEqual(h["verification_summaries"][0]["outcome"]["delta"],-.6998)

    def test_prompts_variant_specific_and_flags_orthogonal(self):
        for variant in VARIANTS:
            payloads=[]
            for impact in (True,False):
                for plan in (True,False):
                    d,m,p=self.get(variant,impact,plan)
                    payloads.append(m[1]["content"])
                    if variant=="no_direct_kg": self.assertIn("No direct building graph",m[0]["content"])
                    if variant=="insights_only": self.assertIn("No direct KG, raw graph citations, rolling time-series history",m[0]["content"])
                    for phrase in ("unverified: S=C=I=0", "inconclusive: S=C=0, I>0",
                                   "provisionally_supported: 1<=S<3, C=0", "supported: S>=3, C=0",
                                   "provisionally_contradicted: 1<=C<3, S=0", "contradicted: C>=3, S=0",
                                   "mixed_evidence: S>0 and C>0", "default repetition threshold is 3",
                                   "Hypothesis (H_ ID)", "Python verification (E_ ID)", "Diagnostic insight (D_ ID)",
                                   "min_change", "current_guard_checks", "refinement_status",
                                   "do not inherit the parent's evidence", "INDEPENDENT CONTROL JUDGMENT",
                                   "optional supporting insights", "empty references are valid even when evidence is supplied"):
                        with self.subTest(variant=variant,impact=impact,plan=plan,phrase=phrase):
                            self.assertIn(phrase,m[0]["content"])
                    self.assertEqual("T_ IDs refer" in m[0]["content"],variant!="insights_only")
                    self.assertEqual("graph IDs refer" in m[0]["content"],variant=="full")
                    self.assertEqual("EXPLICIT IMPACT MODE" in m[0]["content"],impact)
                    self.assertEqual("FIVE-STEP MODE" in m[0]["content"],plan)
            self.assertEqual(len(set(payloads)),1)

    def test_reduced_payload_parser_and_disallowed_references(self):
        for variant in ("no_direct_kg","insights_only"):
            d,_,p=self.get(variant,False,False)
            zones=p["retrieved_context"]["controlled_zones"]
            data={"actions":{z:[12,27] for z in zones},
                  "justification":{z:{"summary":"Conditional choice.","evidence_refs":[]} for z in zones},
                  "coordination":"Joint action."}
            data["justification"][self.z]["evidence_refs"]=[self.hid]
            d.parse(json.dumps(data),p)
            data["justification"][self.z]["evidence_refs"]=[self.h["evidence"][0][0]]
            with self.assertRaises(ValueError): d.parse(json.dumps(data),p)

    def test_independent_entrypoints_force_only_context_variant(self):
        for launcher,variant in zip((controller_revised,controller_revised_no_direct_kg,
                                     controller_revised_insights_only),VARIANTS):
            with patch.dict(os.environ,{"THERMOLLM_ACTION_IMPACT":"0","THERMOLLM_FIVE_STEP_PLAN":"1","THERMOLLM_CONTROL_CONTEXT":"wrong"}):
                with patch.object(runpy,"run_path") as run:
                    launcher.main()
                    run.assert_called_once()
                    self.assertEqual(os.environ["THERMOLLM_REVISED"],"1")
                    self.assertEqual(os.environ["THERMOLLM_CONTROL_CONTEXT"],variant)
                    self.assertEqual(os.environ["THERMOLLM_ACTION_IMPACT"],"0")
                    self.assertEqual(os.environ["THERMOLLM_FIVE_STEP_PLAN"],"1")

if __name__=="__main__": unittest.main()
