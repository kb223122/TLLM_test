"""Regression checks for the actual five-zone model and geometry primitives."""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

from rdflib import Graph, Literal, URIRef
from rdflib.namespace import RDF, RDFS, SH, PROV

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src/thermollm"))
from kg_builder import Builder, BRICK, PHY
from kg_geometry import polygon, world_vertices
from kg_validator import validate_graph, validate_physics, PHYSICS_SHAPES

DATA = ROOT / "environment/sinergym-source/sinergym/data"
MODEL = DATA / "buildings/5ZoneAutoDXVAVnw.epJSON"
LEGACY = DATA / "buildings/5ZoneAutoDXVAVnw_brick.ttl"


class GeometryTests(unittest.TestCase):
    def test_concave_polygon_and_winding(self):
        pts = [(0,0,0),(2,0,0),(2,1,0),(1,1,0),(1,2,0),(0,2,0)]
        p = polygon(pts)
        self.assertAlmostEqual(p.area,3)
        self.assertAlmostEqual(p.centroid[0],5/6)
        self.assertAlmostEqual(p.centroid[1],5/6)
        self.assertEqual(p.tilt,0)
        self.assertEqual(polygon(pts,True).tilt,180)
    def test_coordinate_transform(self):
        rec={"vertices":[{"vertex_x_coordinate":1,"vertex_y_coordinate":0,"vertex_z_coordinate":0}]}
        zone={"direction_of_relative_north":90,"x_origin":1,"y_origin":0,"z_origin":2}
        result=world_vertices(rec,zone,90,"Relative")[0]
        for x,y in zip(result,(-1,-1,2)):
            self.assertAlmostEqual(x,y)
        self.assertEqual(world_vertices(rec,zone,90,"World"),[(1.,0.,0.)])


class ActualBuildingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.b=Builder(MODEL,LEGACY)
        cls.g=cls.b.build(DATA/"weather")
        cls.report=validate_graph(cls.g,cls.b)
    def test_coverage(self):
        self.assertTrue(self.report["valid"],self.report)
        self.assertEqual(self.report["warnings"],[])
        expected={"HVAC_Zone":6,"Surface":40,"Aperture":6,"ShadingSurface":2,
                  "Construction":12,"Material":23,"ConstructionLayer":29,
                  "ThermalInterface":13,"DirectionalAdjacency":26,
                  "WeatherLocation":len(list((DATA/"weather").glob("*.epw")))}
        for key,value in expected.items():
            self.assertEqual(self.report["counts"][key],value)
    def test_zone_2(self):
        z=self.b.zones["SPACE2-1"]
        self.assertAlmostEqual(float(self.g.value(z,PHY.floorAreaM2)),42.735)
        self.assertAlmostEqual(float(self.g.value(z,PHY.exteriorApertureAreaM2)),9.12)
        self.assertAlmostEqual(float(self.g.value(self.b.surfaces["RIGHT-1"],PHY.azimuthDeg)),120)
        self.assertAlmostEqual(float(self.g.value(self.b.surfaces["RIGHT-1"],PHY.opaqueAreaM2)),27.36)
        expected={"SPACE1-1":12.55821643,"SPACE3-1":12.38967312,"SPACE5-1":18.96,"PLENUM-1":42.735}
        for direction in self.g.subjects(PHY.fromZone,z):
            neighbor=str(self.g.value(self.g.value(direction,PHY.toZone),RDFS.label))
            interface=self.g.value(direction,PHY.viaInterface)
            self.assertAlmostEqual(float(self.g.value(interface,PHY.areaM2)),expected.pop(neighbor),places=6)
        self.assertFalse(expected)
        self.assertEqual(len(list(self.g.objects(z,PHY.hasInternalGain))),3)
        self.assertEqual(len(list(self.g.objects(z,PHY.hasInfiltration))),1)
        self.assertEqual(len(list(self.g.objects(z,PHY.hasOutdoorAirRequirement))),1)
    def test_weather_and_forecast_separation(self):
        az=next(n for n in self.g.subjects(RDF.type,PHY.WeatherLocation)
                if "Davis-Monthan" in str(self.g.value(n,PHY.weatherFilename)))
        self.assertAlmostEqual(float(self.g.value(az,PHY.coolingDryBulb04C)),40.8)
        self.assertAlmostEqual(float(self.g.value(az,PHY.coolingCoincidentWetBulb04C)),18.5)
        self.assertEqual(len(list(self.g.objects(self.b.building,PHY.hasWeatherOption))),14)
        for (typ,name),node in self.b.records.items():
            if typ.startswith("Schedule:"):
                for prop in self.g.predicates(node):
                    if str(prop).startswith(str(PHY)+"input_"):
                        self.assertTrue(str(prop).endswith("schedule_type_limits_name"))
    def test_serialized_graph_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"graph.ttl"
            self.g.serialize(p,format="turtle")
            loaded=Graph().parse(p,format="turtle")
            self.assertTrue(validate_graph(loaded)["valid"])
            self.assertEqual(len(loaded),len(self.g))
    def test_base_mapping_optional(self):
        b=Builder(MODEL)
        g=b.build(DATA/"weather")
        self.assertTrue(validate_graph(g,b)["valid"])
        for name in [f"SPACE{i}-1" for i in range(1,6)]:
            self.assertTrue(list(g.subjects(BRICK.feeds,b.zones[name])))


    def test_physics_shacl_on_generated_and_serialized_graph(self):
        for graph in (self.g, Graph().parse(DATA/"buildings/5ZoneAutoDXVAVnw_physics.ttl")):
            with self.subTest(graph=type(graph).__name__):
                count=len(graph)
                report=validate_graph(graph)
                validate_physics(graph, report)
                self.assertTrue(report["valid"], report)
                self.assertEqual(report["physics_shacl"]["result_count"], 0)
                self.assertEqual(report["physics_shacl"]["meta_shacl"], "passed")
                self.assertEqual(len(graph),count)

    def test_physics_shacl_rejects_independent_corruptions(self):
        # Corrupt a copy of the real graph, never the committed artifact.
        from pyshacl import validate
        bad=Graph()
        for triple in self.g:
            bad.add(triple)
        expected={}
        def set_bad(node, prop, value, reason):
            bad.set((node,prop,value))
            expected[node]=reason
        surface=self.b.surfaces["RIGHT-1"]
        set_bad(surface, PHY.areaM2, Literal(-1.0), "negative surface area")
        set_bad(self.b.surfaces["LEFT-1"], PHY.azimuthDeg, Literal(360.0), "azimuth outside range")
        host=self.b.surfaces["BACK-1"]
        aperture=next(self.g.objects(host,PHY.hasAperture))
        bad.set((aperture, PHY.areaM2, Literal(float(self.g.value(aperture,PHY.areaM2))/2)))
        expected[host]="aperture area sum mismatch"
        pair=self.b.surfaces["SB21"]
        bad.remove((pair,PHY.pairedSurface,None))
        expected[pair]="missing reciprocal surface"
        # Create a physically impossible directional self-link.
        direction=next(self.g.subjects(PHY.viaSurface,pair))
        set_bad(direction,PHY.toZone,self.g.value(direction,PHY.fromZone),"self adjacency")
        con=next(n for n in self.g.subjects(RDF.type,PHY.Construction)
                 if len(list(self.g.objects(n,PHY.hasLayer)))>=2)
        layers=list(self.g.objects(con,PHY.hasLayer))
        bad.set((layers[1],PHY.layerIndex,self.g.value(layers[0],PHY.layerIndex)))
        # The duplicate is a constraint on the construction as a whole.
        expected[con]="construction duplicate index"
        layer=next(n for n in self.g.subjects(RDF.type,PHY.ConstructionLayer) if n not in layers)
        set_bad(layer,PHY.hasMaterial,URIRef("urn:test:not-a-material"),"invalid material reference")
        material=next(self.g.subjects(PHY.densityKgM3,None))
        set_bad(material,PHY.densityKgM3,Literal("unknown"),"nonnumeric density")
        weather=list(self.g.subjects(RDF.type,PHY.WeatherLocation))
        set_bad(weather[0],PHY.latitudeDeg,Literal(91.0),"invalid latitude")
        set_bad(weather[1],PHY.coolingCoincidentWetBulb04C,Literal(100.0),"wet bulb above dry bulb")
        set_bad(weather[2],PHY.hottestDesignMonth,Literal(7.5),"fractional month")
        zone=self.b.zones["SPACE5-1"]
        set_bad(zone,PHY.centroidX,Literal(float("nan")),"nonfinite centroid")
        air_entity=next(n for n in self.g.subjects(PHY.hasAirInlet,None) if n!=zone)
        set_bad(air_entity,PHY.hasAirInlet,URIRef("urn:test:not-an-air-node"),"invalid air node")
        obj=next(n for n in self.g.subjects(RDF.type,PHY.EnergyPlusObject) if n not in expected)
        bad.remove((obj,PROV.wasDerivedFrom,None))
        expected[obj]="missing source provenance"
        shapes=Graph().parse(PHYSICS_SHAPES)
        conforms, results, details=validate(bad,shacl_graph=shapes,advanced=True,
                                           inference="none",meta_shacl=True)
        self.assertFalse(conforms,details)
        self.assertIn("Construction layer indices must be unique",details)
        self.assertIn("Stored aperture area must equal the sum",details)
        failed=set(results.objects(None,SH.focusNode))
        for node,reason in expected.items():
            with self.subTest(reason=reason):
                self.assertIn(node,failed,details)

    def test_python_validator_reports_invalid_literal(self):
        bad=Graph()
        for triple in self.g:
            bad.add(triple)
        bad.set((self.b.surfaces["RIGHT-1"],PHY.areaM2,Literal("unknown")))
        report=validate_graph(bad)
        self.assertFalse(report["valid"])
        self.assertTrue(any("nonnumeric value" in error for error in report["errors"]))


if __name__=="__main__":
    unittest.main()
