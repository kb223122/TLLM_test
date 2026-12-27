import json
import unittest
from pathlib import Path
from datetime import datetime
from rdflib import Graph, Literal
from rdflib.namespace import RDFS
from src.thermollm.kg_retriever import KGContextRetriever, ContextBudgetError, PHY, BRICK
from src.thermollm.kg_context_formatter import identifier, dumps
from src.thermollm.retrieval_rules import RetrievalConfig, solar_vector

ROOT=Path(__file__).resolve().parents[1]
KG=ROOT/"environment/sinergym-source/sinergym/data/buildings/5ZoneAutoDXVAVnw_physics.ttl"
AZ="USA_AZ_Davis-Monthan.AFB.722745_TMY3.epw"
TIME="1991-06-01T10:00:00"

class RetrievalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r=KGContextRetriever(KG)
        cls.obs=json.loads((ROOT/"examples/retrieval_step40.json").read_text())
        cls.result=cls.r.retrieve(cls.obs,AZ,TIME)
        cls.zones={str(cls.r.graph.value(z,RDFS.label)):z for z in cls.r.zones}

    def test_all_zones_and_source_fidelity(self):
        self.assertEqual(len(self.r.controlled),5)
        self.assertEqual(len(self.result.context["observations"]["zones"]),6)
        self.assertEqual(len(self.r.graph),7306)
        self.assertTrue(all(t in self.r.graph for t in self.result.triples))
        self.assertLess(len(self.result.triples),len(self.r.graph))
        for z in self.zones.values():
            self.assertIn(identifier(z),self.result.context["graph"]["facts"])
        self.assertTrue(any(p==PHY.viaInterface for s,p,o in self.result.triples))
        self.assertTrue(any(p==BRICK.feeds for s,p,o in self.result.triples))
        self.assertTrue(any(p==PHY.hasMaterial for s,p,o in self.result.triples))

    def test_active_site_and_unknown(self):
        self.assertEqual([str(o) for s,p,o in self.result.triples if p==PHY.weatherFilename],[AZ])
        self.assertFalse(any(p==PHY.originalModelSite for s,p,o in self.result.triples))
        unknown=self.r.retrieve({},None,TIME)
        self.assertIsNone(unknown.context["active_site"])
        self.assertFalse(any(p==PHY.weatherFilename for s,p,o in unknown.triples))
        with self.assertRaises(ValueError): self.r.retrieve({},"bad.epw",TIME)

    def test_reference_mapping_and_no_future(self):
        z=identifier(self.zones["SPACE2-1"])
        self.assertEqual(self.result.context["observations"]["zones"][z]["temperature"]["value"],29.9998)
        z1=identifier(self.zones["SPACE1-1"])
        self.assertIsNone(self.result.context["observations"]["zones"][z1]["pmv"]["value"])
        self.assertIn("sinergym:air_temperature_space2",self.result.audit["point_bindings"])
        obs={**self.obs,"future_weather":[123456789]}
        self.assertEqual(self.r.retrieve(obs,AZ,TIME).prompt_text,self.result.prompt_text)
        with self.assertRaises(ValueError): self.r.retrieve({"sinergym:air_temperature_space2":[1,2]},AZ,TIME)

    def test_context_changes_with_conditions(self):
        changed={**self.obs,"sinergym:direct_solar_radiation":0,"sinergym:outdoor_temperature":23}
        other=self.r.retrieve(changed,AZ,"1991-06-01T22:00:00")
        self.assertNotEqual(other.prompt_text,self.result.prompt_text)
        z=identifier(self.zones["SPACE2-1"])
        def solar(a): return [x["priority"] for x in a.audit["candidate_decisions"] if x["family"]=="solar" and x["zone"]==z]
        self.assertGreater(max(solar(self.result)),max(solar(other)))
        for a in (self.result,other):
            self.assertEqual(len(a.context["controlled_zones"]),5)

    def test_interzone_and_occupied_priority(self):
        z=identifier(self.zones["SPACE2-1"])
        self.assertTrue(any(x["zone"]==z and x["family"]=="hvac" and x["signals"]["occupied_pmv_violation"] for x in self.result.context["selected_paths"]))
        rows=[x for x in self.result.audit["candidate_decisions"] if x["zone"]==z and x["family"]=="interzone"]
        self.assertTrue(any(abs(x["signals"]["neighbor_minus_zone_C"]-(24.7623-29.9998))<1e-8 for x in rows if x["signals"]["neighbor_minus_zone_C"] is not None))

    def test_budget_audit_determinism(self):
        self.assertEqual(self.result.prompt_text,self.r.retrieve(self.obs,AZ,TIME).prompt_text)
        self.assertEqual(self.result.audit["context_bytes"],len(self.result.prompt_text.encode()))
        self.assertLessEqual(self.result.audit["context_bytes"],80000)
        self.assertEqual(len(self.result.audit["candidate_decisions"]),sum(self.result.audit["candidate_counts"].values()))
        self.assertTrue(all(x["anchor"] in self.result.audit["uri_map"] for x in self.result.context["selected_paths"]))
        r=KGContextRetriever(self.r.graph,RetrievalConfig(max_context_bytes=50000,max_packets_per_zone=1))
        result=r.retrieve(self.obs,AZ,TIME)
        self.assertLessEqual(result.audit["context_bytes"],50000)
        self.assertEqual(len(result.context["controlled_zones"]),5)
        tiny=KGContextRetriever(self.r.graph,RetrievalConfig(max_context_bytes=100))
        with self.assertRaises(ContextBudgetError): tiny.retrieve(self.obs,AZ,TIME)

    def test_baseline_envelope_without_ranked_paths(self):
        cfg = RetrievalConfig(max_packets_per_zone=0)
        baseline = self.r.retrieve(self.obs, AZ, TIME, config=cfg)
        summary = baseline.context["baseline_envelope"]
        self.assertEqual(summary, self.result.context["baseline_envelope"])
        self.assertEqual(baseline.audit["context_bytes"], baseline.audit["baseline_context_bytes"])
        self.assertEqual(baseline.context["selected_paths"], [])
        self.assertFalse(any(p in (PHY.hasLayer, PHY.hasMaterial, PHY.hasShadingSurface) for _,p,_ in baseline.triples))
        g = self.r.graph
        ids = {str(g.value(c, RDFS.label)): identifier(c) for c in g.objects(None, PHY.hasConstruction)}
        self.assertAlmostEqual(summary[ids["WALL-1"]]["opaque"]["nominal_resistance_m2K_W"], 2.451246, places=6)
        self.assertAlmostEqual(summary[ids["ROOF-1"]]["opaque"]["nominal_resistance_m2K_W"], 3.546580, places=6)
        self.assertNotIn(ids["Dbl Clr 3mm/13mm Air"], summary)
        self.assertNotIn(ids["Sgl Grey 3mm"], summary)
        for con in summary:
            self.assertIn(con, baseline.context["graph"]["facts"])
        from collections import Counter
        self.assertTrue(all(n <= 5 for n in Counter(p["zone"] for p in self.result.context["selected_paths"]).values()))

    def test_explicit_window_fields_and_missing_layer(self):
        graph = Graph()
        for triple in self.r.graph:
            graph.add(triple)
        wall = next(graph.subjects(RDFS.label, Literal("WALL-1")))
        roof = next(graph.subjects(RDFS.label, Literal("ROOF-1")))
        glazing = next(graph.subjects(RDFS.label, Literal("Sgl Grey 3mm")))
        # Synthetic explicit assembly metadata, not a claim about the real model.
        graph.add((glazing, PHY.input_u_factor, Literal(2.0)))
        graph.add((glazing, PHY.input_solar_heat_gain_coefficient, Literal(0.45)))
        layer = next(graph.objects(wall, PHY.hasLayer))
        graph.remove((layer, PHY.hasMaterial, None))
        r = KGContextRetriever(graph)
        e = r.baseline_envelope
        self.assertNotIn(identifier(wall), e)
        self.assertIn(identifier(roof), e)
        self.assertEqual(e[identifier(glazing)]["glazing"]["u_factor_W_m2K"], 2.0)
        self.assertEqual(e[identifier(glazing)]["glazing"]["solar_heat_gain_coefficient"], 0.45)

    def test_solar_orientation(self):
        morning=solar_vector(datetime(1991,6,1,9),32,-110,-7)
        evening=solar_vector(datetime(1991,6,1,17),32,-110,-7)
        self.assertGreater(morning[0],0)
        self.assertLess(evening[0],0)
        self.assertGreater(morning[2],0)
        self.assertGreater(evening[2],0)
        self.assertIsNone(solar_vector(None,32,-110,-7))

if __name__=="__main__": unittest.main()
