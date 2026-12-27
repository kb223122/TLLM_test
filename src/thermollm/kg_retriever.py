"""Component 2: condition-aware retrieval from a static physics-enriched Brick KG.

Only currently observed values are accepted. No history, forecasts, learned
coefficients, hidden simulator state, LLM calls, or changes to source graph.
"""
from __future__ import annotations
import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from collections import defaultdict
from rdflib import Graph, Literal, URIRef
from rdflib.namespace import RDF, RDFS
if __package__:
    from .kg_builder import BRICK, PHY, EXT, REF
    from .kg_context_formatter import identifier, leaf, serialize, dumps
    from .retrieval_rules import RetrievalConfig, assess, solar_vector, number
else:
    from kg_builder import BRICK, PHY, EXT, REF
    from kg_context_formatter import identifier, leaf, serialize, dumps
    from retrieval_rules import RetrievalConfig, assess, solar_vector, number

ZONE = "role envelopeRole floorAreaM2 volumeM3 ceilingHeightM centroidX centroidY centroidZ minimumElevationM maximumElevationM exteriorWallGrossAreaM2 exteriorApertureAreaM2 zoneMultiplier".split()
SURFACE = "surfaceType boundaryCondition sunExposure windExposure areaM2 opaqueAreaM2 apertureAreaM2 normalX normalY normalZ azimuthDeg tiltDeg centroidX centroidY centroidZ surfaceMultiplier".split()
MATERIAL = "thicknessM conductivityWmK densityKgM3 specificHeatJKgK nominalResistanceM2KW solarTransmittance solarAbsorptance".split()
ADJ = "azimuthDeg tiltDeg neighbourCentroidBearingDeg neighbourElevationDifferenceM areaM2".split()
SITE = "weatherFilename city country region latitudeDeg longitudeDeg utcOffsetHours elevationM coldestDesignMonth hottestDesignMonth coolingDryBulb04C coolingDryBulb1C heatingDryBulb99C climateDesignSource headerSha256".split()
RAW = """number_of_people number_of_people_calculation_method people_per_floor_area floor_area_per_person
lighting_level watts_per_zone_floor_area watts_per_person design_level design_level_calculation_method
fraction_latent fraction_radiant fraction_lost fraction_visible fraction_convected
design_flow_rate design_flow_rate_calculation_method flow_per_zone_floor_area air_changes_per_hour
constant_term_coefficient temperature_term_coefficient velocity_term_coefficient velocity_squared_term_coefficient
outdoor_air_flow_per_person outdoor_air_flow_per_zone outdoor_air_flow_per_zone_floor_area outdoor_air_method
maximum_air_flow_rate constant_minimum_air_flow_fraction zone_minimum_air_flow_input_method
fixed_minimum_air_flow_rate maximum_flow_rate maximum_supply_air_flow_rate
zone_cooling_design_supply_air_temperature zone_heating_design_supply_air_temperature
cooling_design_air_flow_rate heating_design_air_flow_rate
solar_transmittance_at_normal_incidence front_side_solar_reflectance_at_normal_incidence
back_side_solar_reflectance_at_normal_incidence visible_transmittance_at_normal_incidence
thermal_resistance thermal_absorptance visible_absorptance u_factor solar_heat_gain_coefficient
front_side_infrared_hemispherical_emissivity back_side_infrared_hemispherical_emissivity
nominal_capacity rated_air_flow_rate rated_total_cooling_capacity rated_heating_capacity
rated_cop rated_cooling_cop fan_total_efficiency pressure_rise maximum_flow_rate
design_supply_air_flow_rate""".split()
KINDS = {"Zone_Air_Temperature_Sensor":"temperature","Zone_Air_Humidity_Sensor":"humidity",
"Occupancy_Sensor":"occupancy","Heating_Zone_Air_Temperature_Setpoint":"hsp",
"Cooling_Zone_Air_Temperature_Setpoint":"csp","Damper_Position_Sensor":"damper",
"Outside_Air_Temperature_Sensor":"outdoor_temperature","Outside_Air_Humidity_Sensor":"outdoor_humidity",
"Solar_Irradiance_Sensor":"direct_solar_radiation","Wind_Speed_Sensor":"wind_speed",
"Electrical_Energy_Usage_Sensor":"hvac_energy_kwh"}
WEATHER = {"outdoor_temperature","outdoor_humidity","direct_solar_radiation","wind_speed","hvac_energy_kwh"}

@dataclass(frozen=True)
class Packet:
    zone: URIRef
    family: str
    anchor: URIRef
    triples: frozenset
    facts: dict
    neighbor: URIRef | None = None

@dataclass
class RetrievalResult:
    context: dict
    prompt_text: str
    audit: dict
    triples: frozenset

class ContextBudgetError(ValueError):
    pass

class KGContextRetriever:
    def __init__(self, graph, config=None, controlled_zones=None):
        self.graph = Graph().parse(str(graph)) if not isinstance(graph,Graph) else graph
        self.cfg = config or RetrievalConfig()
        g = self.graph
        self.zones = sorted(set(g.subjects(PHY.role,None)) & set(g.subjects(PHY.hasSurface,None)),key=str)
        self.controlled = sorted(set(controlled_zones) if controlled_zones is not None else
                                 {z for z in self.zones if str(g.value(z,PHY.role))=="conditioned"},key=str)
        if not self.controlled or not set(self.controlled)<=set(self.zones):
            raise ValueError("No valid controlled zones found")
        self.global_triples = set()
        self.baseline_envelope = {}
        self.point_maps = {z:self._point_map(g.objects(z,BRICK.hasPoint)) for z in self.zones}
        self.weather_points = {k:v for k,v in self._point_map(p for p in g.subjects(REF.hasExternalReference,None) if any(KINDS.get(leaf(t)) in WEATHER for t in g.objects(p,RDF.type))).items() if k in WEATHER}
        self.sites = {}
        for w in g.objects(None,PHY.hasWeatherOption):
            filename = g.value(w,PHY.weatherFilename)
            if filename is not None:
                if str(filename) in self.sites and self.sites[str(filename)] != w:
                    raise ValueError("Duplicate weather option")
                self.sites[str(filename)] = w
        self.packets = defaultdict(list)
        self._compile()

    def _node(self, out, node, fields=(), raw=False):
        if node is None: return
        predicates = {RDF.type,RDFS.label,PHY.objectType,PHY.sourceObjectName} | {PHY[k] for k in fields}
        if raw: predicates |= {PHY["input_"+k] for k in RAW}
        for p in predicates:
            out.update(self.graph.triples((node,p,None)))

    def _children(self,out,node,predicate,fields=(),raw=False):
        children = sorted(set(self.graph.objects(node,predicate)),key=str)
        for child in children:
            out.add((node,predicate,child))
            self._node(out,child,fields,raw)
        return children

    def _values(self,node,keys):
        return {k:v.toPython() for k in keys if isinstance(v:=self.graph.value(node,PHY[k]),Literal)}

    def _point_map(self,points):
        result = {}
        for p in sorted(set(points),key=str):
            for ref in self.graph.objects(p,REF.hasExternalReference):
                rid = self.graph.value(ref,REF.hasTimeseriesId)
                if rid is None: continue
                kinds = {KINDS.get(leaf(t)) for t in self.graph.objects(p,RDF.type)}-{None}
                if not kinds and ("pmv" in str(rid).lower()): kinds={"pmv"}
                for k in kinds:
                    if k in result and result[k] != (p,ref,str(rid)):
                        raise ValueError("Ambiguous point mapping: "+k)
                    result[k]=(p,ref,str(rid))
        return result

    def _assembly(self,out,node):
        for c in self._children(out,node,PHY.hasConstruction):
            for layer in self._children(out,c,PHY.hasLayer,["layerIndex"]):
                self._children(out,layer,PHY.hasMaterial,MATERIAL,True)

    def _envelope_baseline(self, out, surface, glazing=False):
        """Retain construction links and compact, traceable envelope properties.

        The summary is separate from the source RDF facts. Never expose the
        layer/material detail by default or infer glazing U/SHGC from optics.
        """
        g = self.graph

        def single(node, predicate):
            values = list(g.objects(node, predicate))
            return values[0] if len(values) == 1 else None

        def positive(node, predicate):
            value = number(single(node, predicate))
            return value if value is not None and value > 0 else None

        construction = single(surface, PHY.hasConstruction)
        if construction is None:
            return
        out.add((surface, PHY.hasConstruction, construction))
        self._node(out, construction)
        cid = identifier(construction)
        kind = "glazing" if glazing else "opaque"
        entry = self.baseline_envelope.setdefault(cid, {})
        if kind in entry:
            return

        layers = list(g.objects(construction, PHY.hasLayer))
        indices = [number(single(layer, PHY.layerIndex)) for layer in layers]
        materials = [single(layer, PHY.hasMaterial) for layer in layers]
        complete = (bool(layers) and None not in indices
                    and sorted(indices) == list(range(1, len(layers) + 1))
                    and None not in materials)
        if glazing:
            properties = {}
            sources = [(construction, "construction")]
            if complete and len(materials) == 1:
                material = materials[0]
                if str(single(material, PHY.objectType)) == "WindowMaterial:SimpleGlazingSystem":
                    sources.append((material, "simple_glazing_system"))
            for source, label in sources:
                for predicate, key in ((PHY.input_u_factor, "u_factor_W_m2K"),
                                       (PHY.input_solar_heat_gain_coefficient, "solar_heat_gain_coefficient")):
                    value = number(single(source, predicate))
                    valid = value is not None and (value > 0 if key == "u_factor_W_m2K" else 0 <= value <= 1)
                    if key not in properties and valid:
                        properties[key] = value
                        properties[key + "_source"] = label
            if properties:
                entry[kind] = properties
        else:
            resistance = positive(construction, PHY.nominalResistanceM2KW)
            method = "explicit_construction_value"
            if resistance is None and complete:
                terms = []
                for material in materials:
                    r = positive(material, PHY.nominalResistanceM2KW)
                    if r is None:
                        thickness = positive(material, PHY.thicknessM)
                        conductivity = positive(material, PHY.conductivityWmK)
                        r = thickness / conductivity if thickness and conductivity else None
                    if r is None:
                        break
                    terms.append(r)
                if len(terms) == len(materials):
                    resistance = number(sum(terms))
                    method = "sum_of_layer_R_or_thickness_over_conductivity_no_surface_films"
            if resistance is not None:
                entry[kind] = dict(nominal_resistance_m2K_W=round(resistance, 6), method=method)
        # Missing properties are absent, not zero or guessed.
        if not entry:
            self.baseline_envelope.pop(cid, None)

    def _surface(self,s):
        out=set()
        self._node(out,s,SURFACE)
        self._assembly(out,s)
        for a in self._children(out,s,PHY.hasAperture,SURFACE):
            self._assembly(out,a)
        self._children(out,s,PHY.hasShadingSurface,SURFACE+["verticesJSON"])
        # Boundary topology is retained; no assertion of actual heat flux.
        for p in (PHY.pairedSurface,PHY.facesZone,PHY.exchangesWith,PHY.hasEnvironmentalBoundary):
            self._children(out,s,p, SURFACE if p==PHY.pairedSurface else ())
        return out

    def _packet(self,z,family,anchor,triples,facts=None,neighbor=None):
        self.packets[z].append(Packet(z,family,anchor,frozenset(triples),facts or {},neighbor))

    def _compile(self):
        g=self.graph
        base=self.global_triples
        # Retain building-wide topology even when no detailed packet fits.
        for b in sorted(set(g.subjects(PHY.hasWeatherOption,None)) | set(g.subjects(BRICK.hasPart,None)),key=str):
            if (b,RDF.type,BRICK.Building) in g:
                self._node(base,b,["buildingNorthAxisDeg","coordinateSystem"])
        for z in self.zones:
            self._node(base,z,ZONE)
            
            for b in g.subjects(BRICK.hasPart,z):
                base.add((b,BRICK.hasPart,z)); self._node(base,b)
            for s in self._children(base,z,PHY.hasSurface,["surfaceType","boundaryCondition","areaM2","apertureAreaM2","azimuthDeg","tiltDeg"]):
                self._envelope_baseline(base, s)
                for a in self._children(base,s,PHY.hasAperture,["areaM2","azimuthDeg","tiltDeg","surfaceMultiplier"]):
                    self._envelope_baseline(base, a, glazing=True)
                boundary=str(g.value(s,PHY.boundaryCondition))
                if z not in self.controlled: continue
                detail=self._surface(s)
                facts=self._values(s,SURFACE)
                if boundary.lower()=="outdoors":
                    self._packet(z,"envelope",s,detail,facts)
                    if str(g.value(s,PHY.sunExposure)).lower()=="sunexposed":
                        self._packet(z,"solar",s,detail,facts)
                elif boundary.lower().startswith("ground"):
                    self._packet(z,"envelope",s,detail,facts)
                # One largest opaque construction is always a storage candidate.
            if z in self.controlled:
                surfaces=list(g.objects(z,PHY.hasSurface))
                if surfaces:
                    s=max(surfaces,key=lambda x:(number(g.value(x,PHY.opaqueAreaM2)) or 0,str(x)))
                    self._packet(z,"thermal_storage",s,self._surface(s),self._values(s,SURFACE))
            for neigh in g.objects(z,EXT.adjacentTo):
                base.add((z,EXT.adjacentTo,neigh)); self._node(base,neigh,ZONE)
            for a in sorted(set(g.subjects(PHY.fromZone,z)),key=str):
                self._node(base,a,["azimuthDeg","neighbourCentroidBearingDeg","neighbourElevationDifferenceM"])
                for p in (PHY.fromZone,PHY.toZone,PHY.viaInterface,PHY.viaSurface):
                    self._children(base,a,p,["areaM2"] if p==PHY.viaInterface else ())
                neighbor=g.value(a,PHY.toZone)
                detail=set()
                for interface in g.objects(a,PHY.viaInterface):
                    self._children(detail,interface,PHY.connectsZone,ZONE)
                    for s in self._children(detail,interface,PHY.hasBoundarySurface,SURFACE):
                        detail.update(self._surface(s))
                    self._node(detail,interface,["areaM2"])
                    facts=self._values(interface,["areaM2"])
                    if z in self.controlled: self._packet(z,"interzone",a,detail,facts,neighbor)
            if z not in self.controlled: continue
            gains=set()
            for p in (PHY.hasInternalGain,):
                self._children(gains,z,p,raw=True)
            if gains: self._packet(z,"internal_gains",z,gains)
            exchange=set()
            for p in (PHY.hasInfiltration,PHY.hasOutdoorAirRequirement):
                self._children(exchange,z,p,raw=True)
            if exchange: self._packet(z,"air_exchange",z,exchange)
            hvac=set()
            for p in (PHY.hasZoneSizing,PHY.hasZoneEquipmentConnection):
                self._children(hvac,z,p,raw=True)
            # Reverse feeds traversal reaches common upstream equipment, never
            # expands downstream sibling terminals. hasPart ancestors retained.
            queue=[z]; seen={z}
            while queue:
                child=queue.pop()
                for p in (BRICK.feeds,BRICK.hasPart):
                    for parent in sorted(set(g.subjects(p,child)),key=str):
                        if (parent,RDF.type,BRICK.Building) in g: continue
                        base.add((parent,p,child)); self._node(base,parent)
                        if parent not in seen: seen.add(parent); queue.append(parent)
            for node in seen-{z}:
                self._children(hvac,node,PHY.hasModelObject,raw=True)
                for p in (PHY.hasAirInlet,PHY.hasAirOutlet,PHY.hasAirLoopSizing,
                          PHY.hasSupplySideInlet,PHY.hasSupplySideOutlet,PHY.hasDemandSideInlet,PHY.hasDemandSideOutlet):
                    self._children(hvac,node,p,raw=True)
            air_nodes={o for s,p,o in hvac if p in (PHY.hasAirInlet,PHY.hasAirOutlet,PHY.hasSupplySideInlet,PHY.hasSupplySideOutlet,PHY.hasDemandSideInlet,PHY.hasDemandSideOutlet)}
            for n in air_nodes:
                hvac.update((n,PHY.airPathTo,o) for o in g.objects(n,PHY.airPathTo) if o in air_nodes)
            if hvac: self._packet(z,"hvac",z,hvac)
        

    @staticmethod
    def _observations(mapping,values):
        out={}
        for k,(p,ref,rid) in mapping.items():
            v=values.get(rid)
            if isinstance(v,(list,dict,tuple)): raise ValueError("Current scalar required for "+rid)
            out[k]={"value":number(v),"point":identifier(p),"ref":rid}
        if out.get("occupancy",{}).get("value")==0 and "pmv" in out:
            out["pmv"]["value"]=None
        return out

    def retrieve(self,current_by_ref,weather_filename=None,timestamp=None,*,focus_zones=None,config=None):
        cfg=config or self.cfg
        targets=self.controlled if focus_zones is None else [z for z in self.controlled if identifier(z) in focus_zones]
        if focus_zones is not None and set(focus_zones)!={identifier(z) for z in targets}:
            raise ValueError("Unknown diagnostic focus zone")
        if not isinstance(current_by_ref,dict): raise TypeError("Expected current scalar reference mapping")
        weather_name=Path(weather_filename).name if weather_filename else None
        site=self.sites.get(weather_name)
        if weather_name and site is None: raise ValueError("Unknown weather option: "+weather_name)
        base=set(self.global_triples)
        if site is not None:
            self._node(base,site,SITE)
            base.update(self.graph.triples((None,PHY.hasWeatherOption,site)))
        static,uri_map=serialize(base)
        obs={z:self._observations(self.point_maps[z],current_by_ref) for z in self.zones}
        weather=self._observations(self.weather_points,current_by_ref)
        vals=lambda mapping:{k:v["value"] for k,v in mapping.items()}
        sv=self._values(site,SITE) if site else {}
        sun=solar_vector(timestamp,number(sv.get("latitudeDeg")),number(sv.get("longitudeDeg")),number(sv.get("utcOffsetHours")))
        context={"schema":"thermollm.condition_aware_kg.v1","timestamp":str(timestamp) if timestamp else None,
                 "active_site":identifier(site) if site else None,
                 "controlled_zones":[identifier(z) for z in self.controlled],
                 "observations":{"weather_and_system":weather,"zones":{identifier(z):obs[z] for z in self.zones}},
                 "graph":static,"baseline_envelope":self.baseline_envelope,"selected_paths":[],
                 "interpretation":"Facts are static model metadata; observations are pre-action current values. HVAC energy is preceding-interval system energy. Scores are retrieval priorities, not causal estimates or predictions. An omitted path is not evidence of absence. Unknown values are null. No forecast or history is used."}
        baseline_bytes = len(dumps(context).encode())
        if baseline_bytes > cfg.max_context_bytes:
            raise ContextBudgetError("Mandatory building baseline exceeds max_context_bytes; increase budget")
        ranked={}
        for z in targets:
            rows=[]
            for p in self.packets[z]:
                score,signals,reasons=assess(p.family,p.facts,vals(obs[z]),vals(weather),vals(obs.get(p.neighbor,{})),sun,cfg)
                rows.append((score,p,signals,reasons))
            ranked[z]=sorted(rows,key=lambda x:(-x[0],x[1].family,str(x[1].anchor)))
        # Round robin across controlled zones; choose different families first,
        # then extra pathways. A shared fact is serialized only once.
        queues={}
        for z,rows in ranked.items():
            first=[]; rest=[]; families=set()
            for row in rows:
                if row[1].family in families: rest.append(row)
                else: first.append(row); families.add(row[1].family)
            queues[z]=first+rest
        selected=defaultdict(int); audit_rows=[]; triples=base
        while any(queues.values()):
            for z in targets:
                if not queues[z]: continue
                score,p,signals,reasons=queues[z].pop(0)
                record={"zone":identifier(z),"family":p.family,"anchor":identifier(p.anchor),
                        "priority":score,"signals":signals,"reasons":reasons}
                if selected[z]>=cfg.max_packets_per_zone:
                    audit_rows.append({**record,"status":"zone_limit"}); continue
                proposed=triples|p.triples
                serialized,ids=serialize(proposed)
                trial={**context,"graph":serialized,"selected_paths":context["selected_paths"]+[record]}
                if len(dumps(trial).encode())>cfg.max_context_bytes:
                    audit_rows.append({**record,"status":"byte_limit"}); continue
                context=trial; triples=proposed; uri_map=ids; selected[z]+=1
                audit_rows.append({**record,"status":"selected"})
        prompt=dumps(context)
        for mapping in [*self.point_maps.values(),self.weather_points]:
            for p,ref,rid in mapping.values():
                uri_map[identifier(p)]=str(p)
                uri_map[identifier(ref)]=str(ref)
        point_bindings={rid:{"point_uri":str(p),"reference_uri":str(ref)} for mapping in [*self.point_maps.values(),self.weather_points] for p,ref,rid in mapping.values()}
        audit={"uri_map":uri_map,"point_bindings":point_bindings,"candidate_counts":{identifier(z):len(ranked[z]) for z in targets},
               "candidate_decisions":audit_rows,"selected_count":sum(selected.values()),
               "source_triples":len(self.graph),"retrieved_triples":len(triples),
               "context_bytes":len(prompt.encode()),"baseline_context_bytes":baseline_bytes,"max_context_bytes":cfg.max_context_bytes,
               "active_weather":weather_name,"focus_zones":[identifier(z) for z in targets],"config":vars(cfg)}
        return RetrievalResult(context,prompt,audit,frozenset(triples))

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kg",required=True)
    parser.add_argument("--observations-json",required=True)
    parser.add_argument("--weather")
    parser.add_argument("--timestamp")
    parser.add_argument("--output",required=True)
    parser.add_argument("--audit",required=True)
    parser.add_argument("--max-context-bytes",type=int,default=80000)
    parser.add_argument("--max-packets-per-zone",type=int,default=5)
    args=parser.parse_args()
    values=json.loads(Path(args.observations_json).read_text())
    r=KGContextRetriever(args.kg,RetrievalConfig(max_context_bytes=args.max_context_bytes,
                         max_packets_per_zone=args.max_packets_per_zone)).retrieve(values,args.weather,args.timestamp)
    Path(args.output).write_text(r.prompt_text+"\n")
    Path(args.audit).write_text(json.dumps(r.audit,indent=2,sort_keys=True)+"\n")
    print(json.dumps({k:r.audit[k] for k in ("selected_count","source_triples","retrieved_triples","context_bytes")}))
if __name__=="__main__": main()
