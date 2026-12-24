"""Build a static, inspectable building-physics KG. No runtime or future observations."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote

from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDF, RDFS, OWL, XSD, SKOS

if __package__:
    from .kg_geometry import bearing, polygon, subtract, world_vertices
else:
    from kg_geometry import bearing, polygon, subtract, world_vertices

BRICK = Namespace("https://brickschema.org/schema/Brick#")
EXT = Namespace("urn:sinergym-brick-ext#")
PHY = Namespace("https://w3id.org/thermollm/physics#")
PROV = Namespace("http://www.w3.org/ns/prov#")
REF = Namespace("https://brickschema.org/schema/Brick/ref#")
QUDT = Namespace("http://qudt.org/schema/qudt/")
BASE = Namespace("https://example.org/sinergym/5zone#")
ONTOLOGY = Path(__file__).with_name("kg_ontology.ttl")
# The entire input record is represented for these physically relevant object types.
# Schedules remain identity/metadata only, to avoid leaking future operating values.
PREFIXES = ("AirLoopHVAC", "AirTerminal", "AvailabilityManager", "Branch", "Coil",
            "Construction", "Controller", "Curve", "DesignSpecification",
            "ElectricEquipment", "Fan", "HeatBalanceAlgorithm", "Lights", "Material",
            "NodeList", "OutdoorAir", "People", "SetpointManager",
            "Shading", "Sizing", "SurfaceConvectionAlgorithm", "ThermostatSetpoint",
            "WindowMaterial", "WindowShadingControl", "ZoneControl", "ZoneHVAC",
            "ZoneInfiltration", "ZoneVentilation", "ZoneMixing", "ZoneCrossMixing",
            "ZoneAirMassFlowConservation", "AirflowNetwork", "InternalMass",
            "OtherEquipment", "GasEquipment", "SteamEquipment", "HotWaterEquipment",
            "Space", "ZoneList", "PlantLoop", "Pump", "Boiler", "Chiller",
            "HeatExchanger", "WaterHeater")
EXACT = {"Building", "Zone", "BuildingSurface:Detailed", "FenestrationSurface:Detailed",
         "GlobalGeometryRules", "Site:Location", "Site:GroundTemperature:BuildingSurface",
         "Version"}
# Units for explicit physical attributes and raw EPJSON properties where unambiguous.
UNITS = {"thickness":"m", "conductivity":"W/(m K)", "density":"kg/m3",
         "specific_heat":"J/(kg K)", "thermal_resistance":"m2 K/W",
         "design_flow_rate":"m3/s", "maximum_air_flow_rate":"m3/s",
         "constant_minimum_air_flow_fraction":"1", "ceiling_height":"m", "volume":"m3",
         "solar_transmittance_at_normal_incidence":"1", "solar_absorptance":"1",
         "thermal_absorptance":"1", "visible_absorptance":"1",
         "lighting_level":"W", "design_level":"W", "watts_per_zone_floor_area":"W/m2",
         "watts_per_person":"W/person", "number_of_people":"person",
         "people_per_floor_area":"person/m2", "floor_area_per_person":"m2/person",
         "outdoor_air_flow_per_person":"m3/(s person)",
         "outdoor_air_flow_per_zone_floor_area":"m3/(s m2)",
         "outdoor_air_flow_per_zone":"m3/s", "outdoor_air_flow_air_changes_per_hour":"1/h",
         "latitude":"deg", "longitude":"deg", "time_zone":"h", "elevation":"m"}


def slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", name)


def clean_id(name: str) -> str:
    return quote(name, safe="")


def literal(value):
    return Literal(value)


class Builder:
    def __init__(self, model_path: Path, base_ttl: Path | None = None):
        self.model_path = model_path
        self.model = json.loads(model_path.read_text(encoding="utf-8"))
        self.g = Graph()
        for p, n in (("brick", BRICK), ("phys", PHY), ("ext", EXT), ("prov", PROV),
                     ("bldg", BASE)):
            self.g.bind(p, n)
        self.g.parse(ONTOLOGY, format="turtle")
        if base_ttl:
            self.g.parse(base_ttl, format="turtle")
        # Match the existing entity identifiers by their Brick labels, regardless of base namespace.
        self.legacy = defaultdict(list)
        for s, label in self.g.subject_objects(RDFS.label):
            if isinstance(s, URIRef):
                self.legacy[str(label).casefold()].append(s)
        self.ns = Namespace(f"https://w3id.org/thermollm/building/{clean_id(model_path.stem)}#")
        self.building = self.find(model_path.stem, BRICK.Building) or self.ns["building"]
        self.g.add((self.building, RDF.type, BRICK.Building))
        self.g.add((self.building, RDFS.label, Literal(model_path.stem)))
        self.source = self.ns["source-epjson"]
        self.entity(self.source, PHY.SourceFile, model_path.name)
        self.add(self.source, PHY.sha256, hashlib.sha256(model_path.read_bytes()).hexdigest())
        self.add(self.source, PHY.energyPlusVersion, next(iter(self.model.get("Version", {}).values()), {}).get("version_identifier"))
        self.g.add((self.building, PROV.wasDerivedFrom, self.source))
        self.normalize_legacy()
        self.zones = {}
        self.records = {}
        self.by_name = defaultdict(list)
        self.surfaces = {}
        self.geometry = {}
        self.zone_centres = {}
        self.warnings = []
        self.rules = next(iter(self.model.get("GlobalGeometryRules", {}).values()), {})
        self.north = float(next(iter(self.model.get("Building", {}).values()), {}).get("north_axis", 0))
        self.coord = self.rules.get("coordinate_system", "Relative")
        self.clockwise = self.rules.get("vertex_entry_direction", "Counterclockwise").casefold() == "clockwise"
        # Legacy site is the model's original geographic metadata, not the active simulation site.
        for site in list(self.g.subjects(RDF.type, BRICK.Site)):
            if (site, BRICK.hasPart, self.building) in self.g:
                self.g.remove((site, BRICK.hasPart, self.building))
                self.g.add((self.building, PHY.originalModelSite, site))

    def normalize_legacy(self):
        """Correct legacy Brick assertions in the new graph, preserving source TTL unchanged."""
        for ref in self.g.subjects(RDF.type, REF.TimeseriesReference):
            identifier=self.g.value(ref,RDF.value)
            if identifier is not None:
                self.add(ref,REF.hasTimeseriesId,str(identifier))
                if "air_occ_space" in str(identifier):
                    self.g.remove((ref,SKOS.definition,None))
                    self.add(ref,SKOS.definition,"Sinergym occupancy observation; interpret using the runtime point mapping.")
        # The known QUDT units are referenced by standard Brick properties.
        known_units={"W-PER-M2","KiloW-HR","PERCENT","DEG_C","UNITLESS","M-PER-SEC","M2","M3","DEG"}
        for u in set(self.g.objects(None,BRICK.hasUnit)):
            if str(u).startswith("http://qudt.org/vocab/unit/") and str(u).rsplit("/",1)[-1] in known_units:
                self.g.add((u,RDF.type,QUDT.Unit))
        for n in list(self.g.subjects(RDF.type,BRICK.Lighting_System)):
            # EPJSON Lights records denote lighting loads, not collections of fixtures.
            self.g.remove((n,RDF.type,BRICK.Lighting_System))
            self.g.add((n,RDF.type,BRICK.Lighting_Equipment))
        for site in list(self.g.subjects(RDF.type,BRICK.Site)):
            for weather in list(self.g.objects(site,BRICK.hasPart)):
                if (weather,RDF.type,BRICK.Weather_Station) in self.g:
                    self.g.remove((site,BRICK.hasPart,weather))
                    self.add(self.building,PHY.hasWeatherStation,weather)
        for loop in list(self.g.subjects(RDF.type,BRICK.Air_Loop)):
            for point in list(self.g.objects(loop,BRICK.hasPoint)):
                if (point,RDF.type,BRICK.Electrical_Energy_Usage_Sensor) in self.g:
                    # Meter is Electricity:HVAC for the building, not a per-AHU submeter.
                    self.g.remove((loop,BRICK.hasPoint,point))
                    self.add(self.building,BRICK.hasPoint,point)

    def find(self, name, typ=None):
        candidates = self.legacy.get(name.casefold(), [])
        return next((n for n in candidates if typ is None or (n, RDF.type, typ) in self.g), None)

    def node(self, kind, name):
        return self.ns[f"{kind}/{clean_id(name)}"]

    def entity(self, node, cls, name):
        self.g.add((node, RDF.type, cls))
        self.g.add((node, RDFS.label, Literal(name)))
        return node

    def add(self, s, p, v):
        if v is None or isinstance(v, float) and not math.isfinite(v):
            return
        self.g.add((s, p, v if isinstance(v, URIRef) else literal(v)))

    def quantity(self, s, p, value):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            self.add(s, p, round(float(value), 8))

    def position(self, n, xyz):
        for p, x in zip((PHY.centroidX, PHY.centroidY, PHY.centroidZ), xyz):
            self.quantity(n, p, x)

    def make_records(self):
        for typ, objects in sorted(self.model.items()):
            if not (typ in EXACT or typ.startswith(PREFIXES) or typ.startswith("Schedule:")):
                continue
            for name, record in sorted(objects.items()):
                n = self.node("epjson", f"{typ}/{name}")
                self.entity(n, PHY.EnergyPlusObject, name)
                self.add(n, PHY.objectType, typ)
                self.add(n, PHY.sourceObjectName, name)
                self.add(n, PROV.wasDerivedFrom, self.source)
                self.records[typ, name] = n
                self.by_name[name.casefold()].append(n)
                self.add(self.building, PHY.hasModelObject, n)
        for (typ, name), n in self.records.items():
            record = self.model[typ][name]
            # No schedule time/value sequences, external occupancy files, dates, or forecast information.
            if typ.startswith("Schedule:"):
                for key in ("schedule_type_limits_name",):
                    self.raw(n, key, record.get(key))
                continue
            for key, value in sorted(record.items()):
                if "vertex" in key or key == "vertices":
                    continue
                self.raw(n, key, value)

    def raw(self, n, key, value):
        if value is None:
            return
        if isinstance(value, list):
            for i,v in enumerate(value):
                self.raw(n, f"{key}[{i}]", v)
            return
        if isinstance(value, dict):
            for k,v in sorted(value.items()):
                self.raw(n, f"{key}.{k}", v)
            return
        leaf = key.rsplit(".", 1)[-1]
        p = PHY["input_" + quote(key, safe="")]
        self.g.add((p, RDF.type, OWL.DatatypeProperty))
        self.g.add((p, RDFS.label, Literal(key)))
        if leaf in UNITS:
            self.add(p, PHY.unitSymbol, UNITS[leaf])
        self.add(n, p, value)
        if isinstance(value, str) and (leaf.endswith("_name") or leaf in ("outside_layer",) or leaf.startswith("layer_")):
            matches = self.by_name.get(value.casefold(), [])
            if len(matches) == 1:
                self.add(n, PHY.referencesObject, matches[0])

    def make_zones(self):
        for name, record in sorted(self.model.get("Zone", {}).items()):
            n = self.find(name, BRICK.HVAC_Zone) or self.node("zone", name)
            self.entity(n, BRICK.HVAC_Zone, name)
            self.add(n, PHY.hasModelObject, self.records["Zone", name])
            # Replace the old flattened thermal summary with the detailed structured facts.
            for comment in list(self.g.objects(n,RDFS.comment)):
                if str(comment).startswith("Derived EnergyPlus zone context:"):
                    self.g.remove((n,RDFS.comment,comment))
            self.add(self.building, BRICK.hasPart, n)
            self.zones[name] = n
            self.quantity(n, PHY.volumeM3, record.get("volume"))
            self.quantity(n, PHY.ceilingHeightM, record.get("ceiling_height"))
            self.quantity(n, PHY.zoneMultiplier, record.get("multiplier", 1))
            self.add(n, PHY.role, "return_plenum" if any(
                x.get("zone_name") == name for x in self.model.get("AirLoopHVAC:ReturnPlenum", {}).values())
                else "conditioned" if any(x.get("zone_or_zonelist_name") == name for x in self.model.get("ZoneControl:Thermostat", {}).values())
                else "other")

    def make_materials(self):
        materials = {}
        for typ, objects in sorted(self.model.items()):
            if not typ.startswith(("Material", "WindowMaterial")):
                continue
            for name, rec in sorted(objects.items()):
                n = self.records[typ, name]
                self.g.add((n, RDF.type, PHY.Material))
                materials[name] = n
                for field, prop in (("thickness",PHY.thicknessM),("conductivity",PHY.conductivityWmK),
                                    ("density",PHY.densityKgM3),("specific_heat",PHY.specificHeatJKgK),
                                    ("thermal_resistance",PHY.nominalResistanceM2KW),
                                    ("solar_transmittance_at_normal_incidence",PHY.solarTransmittance),
                                    ("solar_absorptance",PHY.solarAbsorptance)):
                    self.quantity(n, prop, rec.get(field))
        for name, rec in self.model.get("Construction", {}).items():
            n = self.records["Construction", name]
            self.g.add((n,RDF.type,PHY.Construction))
            layers = [(1,rec.get("outside_layer"))]+[(int(k.split("_")[-1]),v) for k,v in rec.items() if re.fullmatch(r"layer_\d+",k)]
            for i, mat in sorted(layers):
                if not mat:
                    continue
                layer = self.entity(self.node("layer",f"{name}/{i}"),PHY.ConstructionLayer,f"{name} layer {i}")
                self.add(n,PHY.hasLayer,layer)
                self.add(layer,PHY.layerIndex,i)
                if mat not in materials:
                    self.warnings.append(f"Unresolved material: {name}/{mat}")
                    continue
                self.add(layer,PHY.hasMaterial,materials[mat])

    def make_surfaces(self):
        zones = self.model.get("Zone", {})
        surfaces = self.model.get("BuildingSurface:Detailed", {})
        windows = self.model.get("FenestrationSurface:Detailed", {})
        by_zone = defaultdict(list)
        aperture_area = defaultdict(float)
        for name, rec in sorted(surfaces.items()):
            zn = rec.get("zone_name")
            if zn not in zones:
                self.warnings.append(f"Surface {name} references missing zone {zn}")
                continue
            n = self.records["BuildingSurface:Detailed",name]
            self.g.add((n,RDF.type,PHY.Surface))
            self.surfaces[name] = n
            self.add(self.zones[zn],PHY.hasSurface,n)
            self.add(n,PHY.belongsToZone,self.zones[zn])
            self.add(n,PHY.surfaceType,rec.get("surface_type"))
            self.add(n,PHY.boundaryCondition,rec.get("outside_boundary_condition"))
            self.add(n,PHY.sunExposure,rec.get("sun_exposure"))
            self.add(n,PHY.windExposure,rec.get("wind_exposure"))
            self.link_construction(n,rec)
            geom = self.surface_geom(n,rec,zones[zn])
            self.geometry[name] = geom
            by_zone[zn].append((name,geom,rec,self.world(rec,zones[zn])))
        for name,rec in sorted(windows.items()):
            parent = rec.get("building_surface_name")
            if parent not in self.surfaces:
                self.warnings.append(f"Aperture {name} has missing parent {parent}")
                continue
            zn = surfaces[parent]["zone_name"]
            n = self.records["FenestrationSurface:Detailed",name]
            self.g.add((n,RDF.type,PHY.Aperture))
            self.add(self.surfaces[parent],PHY.hasAperture,n)
            self.add(n,PHY.belongsToZone,self.zones[zn])
            self.add(n,PHY.surfaceType,rec.get("surface_type"))
            self.link_construction(n,rec)
            geom = self.surface_geom(n,rec,zones[zn])
            multiplier = float(rec.get("multiplier",1))
            self.quantity(n,PHY.surfaceMultiplier,multiplier)
            aperture_area[parent] += geom.area*multiplier
        for name,n in self.surfaces.items():
            area = self.geometry[name].area
            if aperture_area[name] > area+1e-6:
                self.warnings.append(f"Apertures exceed parent area: {name}")
            self.quantity(n,PHY.opaqueAreaM2,max(0, area-aperture_area[name]))
            self.quantity(n,PHY.apertureAreaM2,aperture_area[name])
        for zn, entries in by_zone.items():
            floors = [(g,r) for _,g,r,_ in entries if r.get("surface_type","").casefold()=="floor"]
            area = sum(g.area for g,_ in floors)
            if area:
                centre = [sum(g.centroid[i]*g.area for g,_ in floors)/area for i in range(3)]
                heights = [p[2] for _,_,_,vs in entries for p in vs]
                centre[2] = (min(heights)+max(heights))/2
                self.zone_centres[zn] = tuple(centre)
                self.position(self.zones[zn],centre)
                self.quantity(self.zones[zn],PHY.floorAreaM2,area)
                self.quantity(self.zones[zn],PHY.minimumElevationM,min(heights))
                self.quantity(self.zones[zn],PHY.maximumElevationM,max(heights))
            exterior = [name for name,g,r,_ in entries if r.get("outside_boundary_condition","").casefold()=="outdoors"]
            exterior_walls = [x for x in exterior if surfaces[x].get("surface_type","").casefold()=="wall"]
            self.quantity(self.zones[zn],PHY.exteriorWallGrossAreaM2,sum(self.geometry[x].area for x in exterior_walls))
            self.quantity(self.zones[zn],PHY.exteriorApertureAreaM2,sum(aperture_area[x] for x in exterior))
            self.add(self.zones[zn],PHY.envelopeRole,"perimeter" if exterior_walls else "no_exterior_wall")
        # Explicit environmental boundary nodes; weather selection happens at runtime.
        outdoor = self.entity(self.node("boundary","outdoor"),PHY.EnvironmentBoundary,"Outdoor environment")
        ground = self.entity(self.node("boundary","ground"),PHY.EnvironmentBoundary,"Ground")
        self.add(self.building,PHY.hasEnvironmentalBoundary,outdoor)
        self.add(self.building,PHY.hasEnvironmentalBoundary,ground)
        for (typ,name),node in self.records.items():
            if typ=="Site:GroundTemperature:BuildingSurface":
                self.add(ground,PHY.hasModelObject,node)
        for name,n in self.surfaces.items():
            condition = surfaces[name].get("outside_boundary_condition","").casefold()
            if condition == "outdoors":
                self.add(n,PHY.exchangesWith,outdoor)
            elif condition.startswith("ground"):
                self.add(n,PHY.exchangesWith,ground)
        self.make_interfaces(surfaces)
        self.make_shading(surfaces,zones)

    def world(self, rec, zone):
        return world_vertices(rec,zone,self.north,self.coord)

    def surface_geom(self,n,rec,zone):
        points = self.world(rec,zone)
        geom = polygon(points,self.clockwise)
        self.quantity(n,PHY.areaM2,geom.area)
        self.position(n,geom.centroid)
        self.quantity(n,PHY.azimuthDeg,geom.azimuth)
        self.quantity(n,PHY.tiltDeg,geom.tilt)
        for p,x in zip((PHY.normalX,PHY.normalY,PHY.normalZ),geom.normal):
            self.quantity(n,p,x)
        # Ordered true-north coordinates; JSON is a compact ordered numeric vector, not prose.
        self.add(n,PHY.verticesJSON,json.dumps(points,separators=(",",":")))
        return geom

    def link_construction(self,n,rec):
        c = self.records.get(("Construction",rec.get("construction_name")))
        if c:
            self.add(n,PHY.hasConstruction,c)
        else:
            self.warnings.append(f"Missing construction for {n}")

    def make_interfaces(self,surfaces):
        for a,rec in sorted(surfaces.items()):
            if rec.get("outside_boundary_condition","").casefold()!="surface":
                continue
            b = rec.get("outside_boundary_condition_object")
            if b not in self.surfaces or a not in self.surfaces:
                self.warnings.append(f"Missing paired boundary: {a}/{b}")
                continue
            other = surfaces[b]
            if other.get("outside_boundary_condition_object") != a:
                self.warnings.append(f"Nonreciprocal paired boundary: {a}/{b}")
                continue
            if a >= b:
                continue
            z1,z2 = rec["zone_name"],other["zone_name"]
            g1,g2 = self.geometry[a],self.geometry[b]
            if abs(g1.area-g2.area)>1e-5:
                self.warnings.append(f"Unequal paired surface areas: {a}/{b}")
            if sum(x*y for x,y in zip(g1.normal,g2.normal)) > -0.999:
                self.warnings.append(f"Paired surface normals not opposed: {a}/{b}")
            interface = self.entity(self.node("interface",f"{a}|{b}"),PHY.ThermalInterface,f"{a} / {b}")
            self.quantity(interface,PHY.areaM2,min(g1.area,g2.area))
            for s,z,nbr,geom in ((a,z1,z2,g1),(b,z2,z1,g2)):
                self.add(interface,PHY.hasBoundarySurface,self.surfaces[s])
                self.add(interface,PHY.connectsZone,self.zones[z])
                self.add(self.surfaces[s],PHY.facesZone,self.zones[nbr])
                self.add(self.surfaces[s],PHY.pairedSurface,self.surfaces[b if s==a else a])
                self.add(self.zones[z],PHY.hasThermalInterface,interface)
                self.add(self.zones[z],EXT.adjacentTo,self.zones[nbr])
                direction = self.entity(self.node("direction",f"{s}/{nbr}"),PHY.DirectionalAdjacency,f"{z} toward {nbr} via {s}")
                self.add(direction,PHY.fromZone,self.zones[z])
                self.add(direction,PHY.toZone,self.zones[nbr])
                self.add(direction,PHY.viaInterface,interface)
                self.add(direction,PHY.viaSurface,self.surfaces[s])
                self.quantity(direction,PHY.azimuthDeg,geom.azimuth)
                self.quantity(direction,PHY.tiltDeg,geom.tilt)
                if z in self.zone_centres and nbr in self.zone_centres:
                    delta = subtract(self.zone_centres[nbr],self.zone_centres[z])
                    self.quantity(direction,PHY.neighbourCentroidBearingDeg,bearing(delta))
                    self.quantity(direction,PHY.neighbourElevationDifferenceM,delta[2])

    def make_shading(self,surfaces,zones):
        for typ in ("Shading:Zone:Detailed","Shading:Building:Detailed","Shading:Site:Detailed"):
            for name,rec in sorted(self.model.get(typ,{}).items()):
                n = self.records[typ,name]
                self.g.add((n,RDF.type,PHY.ShadingSurface))
                base = rec.get("base_surface_name")
                if base in self.surfaces:
                    self.add(self.surfaces[base],PHY.hasShadingSurface,n)
                    self.surface_geom(n,rec,zones[surfaces[base]["zone_name"]])
                else:
                    # Site shading relative coordinates are not rotated with the building.
                    self.surface_geom(n,rec,{}) if typ!="Shading:Site:Detailed" else None
                    if typ=="Shading:Site:Detailed":
                        if __package__:
                            from .kg_geometry import vertices
                        else:
                            from kg_geometry import vertices
                        points=vertices(rec)
                        self.quantity(n,PHY.areaM2,polygon(points,self.clockwise).area)
                        self.add(n,PHY.verticesJSON,json.dumps(points,separators=(",",":")))

    def make_systems(self):
        # Map EnergyPlus named HVAC instances to existing Brick entities, or create standard
        # equipment for common types when no legacy mapping exists.
        mapping = {"AirLoopHVAC":BRICK.Air_Handling_Unit,
                   "AirTerminal:SingleDuct:VAV:Reheat":BRICK.Variable_Air_Volume_Box_With_Reheat,
                   "Fan:VariableVolume":BRICK.Supply_Fan,
                   "Coil:Cooling:DX:TwoSpeed":BRICK.Direct_Expansion_Cooling_Coil,
                   "Coil:Heating:Electric":BRICK.Heating_Coil,
                   "AirLoopHVAC:ReturnPlenum":BRICK.Return_Air_Plenum,
                   "ZoneControl:Thermostat":BRICK.Thermostat}
        inlet_owners, outlet_owners = defaultdict(set),defaultdict(set)
        hvac_entities = {}
        def connect(entity, key, value):
            if isinstance(value,str) and ("inlet" in key or "outlet" in key) and key.endswith("node_name"):
                airnode = self.entity(self.node("airnode",value),PHY.AirNode,value)
                self.add(entity,PHY.hasAirInlet if "inlet" in key else PHY.hasAirOutlet,airnode)
                (inlet_owners if "inlet" in key else outlet_owners)[value].add(entity)

        for (typ,name), n in self.records.items():
            rec = self.model[typ][name]
            if typ in mapping:
                entity = self.find(name,mapping[typ]) or self.node("hvac",f"{typ}/{name}")
                self.entity(entity,mapping[typ],name)
                self.add(entity,PHY.hasModelObject,n)
                hvac_entities[typ,name] = entity
            else:
                entity = n
            for key,value in rec.items():
                connect(entity,key,value)
                if key=="nodes" and isinstance(value,list):
                    for item in value:
                        for k,v in item.items():
                            connect(entity,k,v)
            for key in ("zone_name","zone_or_zonelist_name","zone_or_zonelist_or_space_or_spacelist_name"):
                if rec.get(key) in self.zones:
                    z = self.zones[rec[key]]
                    self.add(z,PHY.hasModelObject,n)
                    self.add(n,PHY.belongsToZone,z)
                    if typ=="ZoneControl:Thermostat":
                        self.add(entity,BRICK.hasLocation,z)
                    elif typ in ("People","Lights","ElectricEquipment","OtherEquipment","GasEquipment","SteamEquipment","HotWaterEquipment"):
                        self.add(z,PHY.hasInternalGain,n)
                    elif typ.startswith("ZoneInfiltration"):
                        self.add(z,PHY.hasInfiltration,n)
                    elif typ.startswith("ZoneVentilation"):
                        self.add(z,PHY.hasVentilation,n)
                    elif typ=="Sizing:Zone":
                        self.add(z,PHY.hasZoneSizing,n)
                        oa=self.records.get(("DesignSpecification:OutdoorAir",rec.get("design_specification_outdoor_air_object_name")))
                        if oa:
                            self.add(z,PHY.hasOutdoorAirRequirement,oa)
        for (typ,name), entity in hvac_entities.items():
            if typ=="AirLoopHVAC":
                rec=self.model[typ][name]
                for field,prop in (("supply_side_inlet_node_name",PHY.hasSupplySideInlet),
                                   ("supply_side_outlet_node_names",PHY.hasSupplySideOutlet),
                                   ("demand_side_inlet_node_names",PHY.hasDemandSideInlet),
                                   ("demand_side_outlet_node_name",PHY.hasDemandSideOutlet)):
                    value=rec.get(field)
                    if value:
                        airnode=self.entity(self.node("airnode",value),PHY.AirNode,value)
                        self.add(entity,prop,airnode)
                for sizing,values in self.model.get("Sizing:System",{}).items():
                    if values.get("airloop_name")==name:
                        self.add(entity,PHY.hasAirLoopSizing,self.records["Sizing:System",sizing])
        # Branch component endpoints are assigned to their actual component, not to the branch.
        for branch_name, branch in self.model.get("Branch",{}).items():
            branch_node = self.records["Branch",branch_name]
            for component in branch.get("components",[]):
                key=(component.get("component_object_type"),component.get("component_name"))
                actual=hvac_entities.get(key) or self.records.get(key)
                if actual:
                    self.add(branch_node,PHY.hasBranchComponent,actual)
                    for k,v in component.items():
                        connect(actual,k,v)
        for node,upstream in outlet_owners.items():
            for a in upstream:
                for b in inlet_owners[node]:
                    if a!=b:
                        self.add(a,PHY.airPathTo,b)
        for name,rec in self.model.get("ZoneHVAC:EquipmentConnections",{}).items():
            zn=rec.get("zone_name")
            if zn not in self.zones:
                continue
            n=self.records["ZoneHVAC:EquipmentConnections",name]
            self.add(self.zones[zn],PHY.hasZoneEquipmentConnection,n)
            # Expand zone inlet and return node lists into explicit air path endpoints.
            for field,kind in (("zone_air_inlet_node_or_nodelist_name","inlet"),
                               ("zone_return_air_node_or_nodelist_name","outlet")):
                name_or_list=rec.get(field)
                if not name_or_list:
                    continue
                node_list=self.model.get("NodeList",{}).get(name_or_list)
                names=[x["node_name"] for x in node_list.get("nodes",[])] if node_list else [name_or_list]
                for air_name in names:
                    airnode=self.entity(self.node("airnode",air_name),PHY.AirNode,air_name)
                    self.add(self.zones[zn],PHY.hasAirInlet if kind=="inlet" else PHY.hasAirOutlet,airnode)
                    if kind=="inlet":
                        for upstream in outlet_owners[air_name]:
                            self.add(upstream,PHY.airPathTo,self.zones[zn])
                    else:
                        for downstream in inlet_owners[air_name]:
                            self.add(self.zones[zn],PHY.airPathTo,downstream)
            list_name=rec.get("zone_conditioning_equipment_list_name")
            eq_list=self.model.get("ZoneHVAC:EquipmentList",{}).get(list_name,{})
            for eq in eq_list.get("equipment",[]):
                adu=self.model.get("ZoneHVAC:AirDistributionUnit",{}).get(eq.get("zone_equipment_name"),{})
                terminal=hvac_entities.get((adu.get("air_terminal_object_type"),adu.get("air_terminal_name")))
                if terminal:
                    self.add(terminal,BRICK.feeds,self.zones[zn])
        for (typ,name), terminal in hvac_entities.items():
            if typ.startswith("AirTerminal"):
                rec=self.model[typ][name]
                coil=hvac_entities.get((rec.get("reheat_coil_object_type"),rec.get("reheat_coil_name")))
                if coil:
                    self.add(terminal,BRICK.hasPart,coil)

    def make_weather(self,weather_dir):
        for path in sorted(weather_dir.glob("*.epw")):
            # Read only the static metadata headers. Never read the hourly records.
            with path.open(encoding="utf-8-sig",errors="replace",newline="") as f:
                rows=[next(csv.reader([f.readline()])) for _ in range(8)]
            loc=rows[0]
            if len(loc)<10 or loc[0].upper()!="LOCATION":
                raise ValueError(f"Invalid EPW location header: {path}")
            n=self.entity(self.node("weather",path.name),PHY.WeatherLocation,loc[1].strip())
            self.add(self.building,PHY.hasWeatherOption,n)
            for prop,value in zip((PHY.city,PHY.region,PHY.country,PHY.weatherDataSource,PHY.stationIdentifier),loc[1:6]):
                if value.strip() not in ("","-"):
                    self.add(n,prop,value.strip())
            for prop,value in zip((PHY.latitudeDeg,PHY.longitudeDeg,PHY.utcOffsetHours,PHY.elevationM),loc[6:10]):
                self.quantity(n,prop,float(value))
            self.add(n,PHY.weatherFilename,path.name)
            self.add(n,PHY.headerSha256,hashlib.sha256(json.dumps(rows,separators=(",",":")).encode()).hexdigest())
            design=rows[1]
            # All bundled files use ASHRAE 2009 layout: Heating, coldest month, HDB 99.6%, HDB 99%;
            # Cooling, hottest month, DB range, CDB 0.4%, MCWB 0.4%, CDB 1%, MCWB 1%.
            if len(design)>3 and design[0].upper()=="DESIGN CONDITIONS" and design[1]=="1" and "2009" in design[2]:
                self.add(n,PHY.climateDesignSource,design[2])
                try:
                    h=next(i for i,x in enumerate(design) if x.casefold()=="heating")
                    c=next(i for i,x in enumerate(design) if x.casefold()=="cooling")
                    for prop,index in ((PHY.coldestDesignMonth,h+1),(PHY.heatingDryBulb996C,h+2),
                                       (PHY.heatingDryBulb99C,h+3),(PHY.hottestDesignMonth,c+1),
                                       (PHY.coolingDailyRangeC,c+2),(PHY.coolingDryBulb04C,c+3),
                                       (PHY.coolingCoincidentWetBulb04C,c+4),(PHY.coolingDryBulb1C,c+5),
                                       (PHY.coolingCoincidentWetBulb1C,c+6),(PHY.coolingDryBulb2C,c+7),
                                       (PHY.coolingCoincidentWetBulb2C,c+8)):
                        self.quantity(n,prop,float(design[index]))
                except (ValueError,IndexError):
                    self.warnings.append(f"Unrecognized climate design layout: {path.name}")
            else:
                self.warnings.append(f"No supported climate design data: {path.name}")

    def build(self,weather_dir):
        self.make_records()
        self.make_zones()
        self.make_materials()
        self.make_surfaces()
        self.make_systems()
        self.make_weather(weather_dir)
        self.quantity(self.building,PHY.buildingNorthAxisDeg,self.north)
        self.add(self.building,PHY.coordinateSystem,self.coord)
        return self.g


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--epjson",type=Path,required=True)
    p.add_argument("--base-ttl",type=Path,help="Optional existing Brick equipment and point mapping")
    p.add_argument("--weather-dir",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--report",type=Path,required=True)
    p.add_argument("--brick-ontology",type=Path,help="Optional versioned local Brick ontology for SHACL validation")
    args=p.parse_args()
    if not args.weather_dir.is_dir():
        p.error("Weather directory does not exist")
    builder=Builder(args.epjson,args.base_ttl)
    graph=builder.build(args.weather_dir)
    if __package__:
        from .kg_validator import validate_graph, validate_physics, validate_brick
    else:
        from kg_validator import validate_graph, validate_physics, validate_brick
    report=validate_graph(graph,builder)
    validate_physics(graph,report)
    if args.brick_ontology:
        validate_brick(graph,args.brick_ontology,report)
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(report,indent=2,sort_keys=True)+"\n")
    if not report["valid"]:
        raise SystemExit("Validation failed; see "+str(args.report))
    args.output.parent.mkdir(parents=True,exist_ok=True)
    graph.serialize(args.output,format="turtle")
    report["graph_sha256"]=hashlib.sha256(args.output.read_bytes()).hexdigest()
    args.report.write_text(json.dumps(report,indent=2,sort_keys=True)+"\n")
    print(json.dumps(report,indent=2))


if __name__=="__main__":
    main()
