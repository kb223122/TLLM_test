"""Regression checks for the actual five-zone model and geometry primitives."""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

from rdflib import Graph
from rdflib.namespace import RDF, RDFS

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src/thermollm"))
from kg_builder import Builder, BRICK, PHY
from kg_geometry import polygon, world_vertices
from kg_validator import validate_graph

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


if __name__=="__main__":
    unittest.main()
