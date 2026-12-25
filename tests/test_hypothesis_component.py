import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from src.thermollm.kg_retriever import KGContextRetriever
from src.thermollm.hypothesis_schema import (validate_hypothesis, HypothesisValidationError,
                                             identity, CATEGORIES, ANCHOR_PREDICATES)
from src.thermollm.hypothesis_generator import (HypothesisGenerator,HypothesisConfig,
                                               ModelReply,chat_completion_adapter)
from src.thermollm.hypothesis_registry import HypothesisRegistry

ROOT=Path(__file__).resolve().parents[1]
KG=ROOT/"environment/sinergym-source/sinergym/data/buildings/5ZoneAutoDXVAVnw_physics.ttl"
AZ="USA_AZ_Davis-Monthan.AFB.722745_TMY3.epw"
TIME="1991-06-01T10:00:00"

class HypothesisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.retriever=KGContextRetriever(KG)
        cls.obs=json.loads((ROOT/"examples/retrieval_step40.json").read_text())
        cls.result=cls.retriever.retrieve(cls.obs,AZ,TIME)
        cls.fixture=json.loads((ROOT/"examples/hypothesis_step40_mock_response.json").read_text())
        cls.h=cls.fixture["hypotheses"][0]
        cls.z=cls.h["zone"]

    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path=Path(self.directory.name)/"registry.json"
        self.registry=HypothesisRegistry(self.path,"five-zone/AZ/test-episode")
        self.messages=[]
        def complete(messages):
            self.messages.append(messages)
            return ModelReply(json.dumps(self.fixture),{"model":"mock"})
        self.generator=HypothesisGenerator(complete,self.registry)

    def validate(self,h,c=None):
        return validate_hypothesis(h,c or self.result.context,{self.z})

    def test_actual_graph_and_weather_hypothesis(self):
        self.validate(self.h)
        self.assertEqual(len(CATEGORIES),8)
        event=self.generator.run(self.result,40)
        self.assertEqual(event["status"],"generated")
        self.assertEqual(len(event["inserted"]),1)
        [record]=self.registry.records()
        self.assertEqual(record["status"],"unverified")
        self.assertEqual(record["support_count"],0)
        self.assertIn(self.result.context["active_site"],record["kg_uri_map"])
        self.assertEqual(len(record["generation_context_sha256"]),64)
        self.assertTrue(self.path.exists())
        self.assertEqual(HypothesisRegistry(self.path,self.registry.scope).records(),self.registry.records())

    def test_all_physical_categories_against_actual_graph(self):
        c=self.result.context
        for category,predicates in ANCHOR_PREDICATES.items():
            path=next(p for p in c["selected_paths"] if p["family"]==category)
            z,a=path["zone"],path["anchor"]
            facts=c["graph"]["facts"].get(a,{})
            exact=[e for e in c["graph"]["relationships"] if e[0]==a and e[1] in predicates]
            exact += [[a,k,v] for k,v in facts.items() if k in predicates and not isinstance(v,list)]
            self.assertTrue(exact,category)
            h=copy.deepcopy(self.h)
            h["zone"]=z; h["categories"]=[category]
            h["evidence"]=[exact[0],[z,"rdfs:label",c["graph"]["facts"][z]["rdfs:label"]]]
            h["conditions"]=[{"metric":"outdoor_minus_zone","zone":z,"neighbor":None,"statistic":"start","op":"gt","value":0}]
            h["prediction"]["zone"]=z
            with self.subTest(category=category): validate_hypothesis(h,c,{z})

    def test_model_input_and_no_history_leak(self):
        messages=self.generator.build_messages(self.result,self.generator.plan(self.result,40))
        self.assertIn("weather_location",messages[0]["content"])
        user=json.loads(messages[1]["content"])
        context=copy.deepcopy(self.result.context)
        expected=copy.deepcopy(context)
        expected["selected_paths"]=[
            {k:v for k,v in path.items() if k!="priority"}
            for path in sorted(context["selected_paths"],key=lambda p:(p["zone"],p["family"],p["anchor"]))
        ]
        expected["interpretation"]=expected["interpretation"].replace(
            "Scores are retrieval priorities, not causal estimates or predictions.",
            "Selected pathways are presented in neutral identifier order. Selection and order do not establish causal importance.")
        self.assertEqual(user["retrieved_context"],expected)
        self.assertEqual(len(user["requested_zones"]),5)
        self.assertEqual(user["existing_tests"],[])
        self.assertNotIn("history",user)
        self.generator.run(self.result,40)
        user=json.loads(self.generator.build_messages(self.result,{self.z:{}})[1]["content"])
        self.assertNotIn("support_count",user["existing_tests"][0])
        self.assertNotIn("status",user["existing_tests"][0])

    def test_hypothesis_projection_preserves_audit_and_ignores_rank(self):
        original_context=copy.deepcopy(self.result.context)
        original_audit=copy.deepcopy(self.result.audit)
        self.assertTrue(original_context["selected_paths"])
        self.assertTrue(all("priority" in p for p in original_context["selected_paths"]))
        requested=self.generator.plan(self.result,40)
        messages=self.generator.build_messages(self.result,requested)
        altered=copy.deepcopy(original_context)
        altered["selected_paths"].reverse()
        for i,path in enumerate(altered["selected_paths"]):
            path["priority"]=1000+i
        variant=SimpleNamespace(context=altered)
        self.assertEqual(messages,self.generator.build_messages(variant,requested))
        self.assertEqual(self.result.context,original_context)
        self.assertEqual(self.result.audit,original_audit)
        self.assertTrue(all("priority" in p for p in self.result.audit["candidate_decisions"]))
        self.assertIn("Independently evaluate competing physical mechanisms",messages[0]["content"])

    def test_invalid_grounding_rejected(self):
        for change in ("fake_fact","irrelevant_anchor","weather_not_grounded","unknown_category","invented_sensor","outcome_leak","future_action_at_start","invalid_horizon","invalid_shape","wrong_target"):
            h=copy.deepcopy(self.h)
            if change=="fake_fact": h["evidence"][0][2]=999
            elif change=="irrelevant_anchor":
                h["evidence"][0]=[self.z,"rdfs:label","SPACE2-1"]
                h["evidence"].pop(1)
            elif change=="weather_not_grounded": h["evidence"].pop()
            elif change=="unknown_category": h["categories"]=["magic"]
            elif change=="invented_sensor": h["conditions"][0]["metric"]="wall_heat_flux"
            elif change=="outcome_leak": h["conditions"][1]["statistic"]="throughout"
            elif change=="future_action_at_start": h["conditions"][2]["statistic"]="start"
            elif change=="invalid_horizon": h["prediction"]["horizon_steps"]=0
            elif change=="invalid_shape": h["status"]="verified"
            elif change=="wrong_target": h["zone"]="bogus"
            with self.subTest(change=change),self.assertRaises(HypothesisValidationError): self.validate(h)

    def test_duplicate_identity_and_registry_append_only(self):
        h=copy.deepcopy(self.h)
        h["mechanism"]="Different wording"
        h["conditions"]=list(reversed(h["conditions"]))
        h["categories"]=list(reversed(h["categories"]))
        h["conditions"][-1]["value"]=float(h["conditions"][-1]["value"])
        self.assertEqual(identity(h),identity(self.h))
        self.generator.run(self.result,40)
        newobs={**self.obs,"sinergym:direct_solar_radiation":0}
        new=self.retriever.retrieve(newobs,AZ,"1991-06-01T22:00:00")
        # Revalidate using the original context but trigger a failed retry to test dedup.
        self.registry.data["attempts_by_zone"][self.z]["failed"]=True
        e=self.generator.run(self.result,44)
        self.assertEqual(e["duplicates"],[identity(self.h)])
        self.assertEqual(len(self.registry.records()),1)
        self.assertNotEqual(new.context,self.result.context)

    def test_generation_trigger_and_cooldown(self):
        self.generator.run(self.result,40)
        self.assertEqual(self.generator.run(self.result,41)["status"],"not_due")
        self.assertEqual(self.generator.run(self.result,44)["status"],"not_due")
        different=self.retriever.retrieve({**self.obs,"sinergym:direct_solar_radiation":0,
                                           "sinergym:outdoor_temperature":23},AZ,"1991-06-01T22:00:00")
        self.assertEqual(self.generator.plan(different,41),{})
        self.assertTrue(self.generator.plan(different,44))
        with self.assertRaises(HypothesisValidationError): self.generator.plan(different,39)

    def test_bad_output_and_retry(self):
        for raw in ["not json",'{"hypotheses":[],"hypotheses":[]}', '{"hypotheses":[{"unknown":1}]}']:
            with self.subTest(raw=raw):
                path=self.path.with_name(str(len(raw))+".json")
                registry=HypothesisRegistry(path,"failure")
                gen=HypothesisGenerator(lambda m:raw,registry)
                event=gen.run(self.result,40)
                self.assertEqual(event["status"],"failed")
                self.assertEqual(registry.records(),[])
                self.assertFalse(gen.plan(self.result,41))
                self.assertTrue(gen.plan(self.result,44))

    def test_valid_empty_response_and_max_budget(self):
        gen=HypothesisGenerator(lambda m:'{"hypotheses":[]}',self.registry)
        self.assertEqual(gen.run(self.result,40)["status"],"generated")
        self.assertFalse(gen.plan(self.result,44))
        path=self.path.with_name("cap.json")
        cfg=HypothesisConfig(max_new_per_zone=1,max_new_per_call=1,max_registry_per_zone=1)
        gen=HypothesisGenerator(lambda m:json.dumps({"hypotheses":[self.h,self.h]}),
                                 HypothesisRegistry(path,"cap"),cfg)
        e=gen.run(self.result,40)
        self.assertEqual(e["status"],"failed")
        self.assertEqual(len(e["requested_zones"]),1)

    def test_wrong_scope_and_site(self):
        self.generator.run(self.result,40)
        with self.assertRaises(HypothesisValidationError): HypothesisRegistry(self.path,"wrong")
        other=self.retriever.retrieve(self.obs,None,TIME)
        with self.assertRaises(HypothesisValidationError): self.generator.plan(other,44)

    def test_invalid_neighbor_and_global_energy(self):
        h=copy.deepcopy(self.h)
        h["conditions"][1].update(metric="neighbor_minus_zone",neighbor="nonexistent")
        with self.assertRaises(HypothesisValidationError): self.validate(h)
        h=copy.deepcopy(self.h)
        h["prediction"]["metric"]="hvac_energy_kwh"
        with self.assertRaises(HypothesisValidationError): self.validate(h)
        h["prediction"]["zone"]=None
        self.validate(h)

    def test_chat_adapter(self):
        saved=[]
        def create(**kwargs):
            saved.append(kwargs)
            return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop",
                      message=SimpleNamespace(content='{"hypotheses":[]}'))],
                      model="mock",id="mock-id",usage=SimpleNamespace(prompt_tokens=10,completion_tokens=5))
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        adapter=chat_completion_adapter(client,"mock",max_completion_tokens=1000)
        reply=adapter([{"role":"system","content":"test"}])
        self.assertEqual(reply.metadata["output_tokens"],5)
        self.assertEqual(saved[0]["response_format"],{"type":"json_object"})

if __name__=="__main__": unittest.main()
