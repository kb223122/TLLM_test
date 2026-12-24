"""Validate model coverage and physical graph invariants; optional Brick SHACL validation."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from rdflib import Graph, Literal
from rdflib.namespace import RDF, RDFS

if __package__:
    from .kg_builder import BRICK, PHY
else:
    from kg_builder import BRICK, PHY


def validate_graph(graph, builder=None):
    errors=[]
    warnings=list(builder.warnings) if builder else []
    counts={}
    for cls in (BRICK.HVAC_Zone, PHY.Surface, PHY.Aperture, PHY.ShadingSurface,
                PHY.Construction, PHY.Material, PHY.ConstructionLayer,
                PHY.ThermalInterface, PHY.DirectionalAdjacency, PHY.WeatherLocation, PHY.AirNode):
        counts[str(cls).split("#")[-1]]=len(set(graph.subjects(RDF.type,cls)))
    for n in graph.subjects(RDF.type,PHY.Surface):
        for p in (PHY.belongsToZone, PHY.hasConstruction, PHY.areaM2, PHY.tiltDeg,
                  PHY.boundaryCondition,PHY.verticesJSON):
            if graph.value(n,p) is None:
                errors.append(f"{n}: missing {p}")
        area=graph.value(n,PHY.areaM2)
        if area is not None and float(area)<=0:
            errors.append(f"{n}: non-positive area")
        ap=graph.value(n,PHY.apertureAreaM2)
        opaque=graph.value(n,PHY.opaqueAreaM2)
        if None not in (area,ap,opaque) and abs(float(area)-float(ap)-float(opaque))>1e-5:
            errors.append(f"{n}: aperture and opaque areas do not reconcile")
    for n in graph.subjects(RDF.type,PHY.Aperture):
        if len(set(graph.subjects(PHY.hasAperture,n)))!=1 or graph.value(n,PHY.hasConstruction) is None:
            errors.append(f"{n}: missing/ambiguous parent or construction")
    for n in graph.subjects(RDF.type,PHY.ThermalInterface):
        surfaces=set(graph.objects(n,PHY.hasBoundarySurface))
        zones=set(graph.objects(n,PHY.connectsZone))
        if len(surfaces)!=2 or len(zones)!=2:
            errors.append(f"{n}: expected two surfaces and two different zones")
        else:
            a,b=sorted(surfaces)
            if (a,PHY.pairedSurface,b) not in graph or (b,PHY.pairedSurface,a) not in graph:
                errors.append(f"{n}: asymmetric surface pair")
            directions=set(graph.subjects(PHY.viaInterface,n))
            if len(directions)!=2:
                errors.append(f"{n}: expected two directed views")
    for n in graph.subjects(RDF.type,PHY.Construction):
        layers=list(graph.objects(n,PHY.hasLayer))
        if not layers:
            errors.append(f"{n}: missing construction layers")
        for layer in layers:
            if graph.value(layer,PHY.hasMaterial) is None or graph.value(layer,PHY.layerIndex) is None:
                errors.append(f"{layer}: missing material or index")
    for n in graph.subjects(RDF.type,PHY.WeatherLocation):
        for p in (PHY.weatherFilename,PHY.latitudeDeg,PHY.longitudeDeg,PHY.utcOffsetHours,PHY.elevationM):
            if graph.value(n,p) is None:
                errors.append(f"{n}: missing {p}")
    if builder:
        checks={PHY.Surface:"BuildingSurface:Detailed",PHY.Aperture:"FenestrationSurface:Detailed",
                PHY.Construction:"Construction",BRICK.HVAC_Zone:"Zone"}
        for cls,typ in checks.items():
            if counts[str(cls).split("#")[-1]]!=len(builder.model.get(typ,{})):
                errors.append(f"Coverage mismatch for {typ}")
        if len(set(builder.zones.values()))!=len(builder.zones):
            errors.append("Zone identifiers are not unique")
        # These are source inconsistencies, not silently repaired geometry.
        errors.extend(w for w in warnings if w.startswith(("Unresolved material","Missing paired",
                      "Nonreciprocal","Unequal paired","Paired surface normals","Apertures exceed",
                      "Missing construction","Surface ","Aperture ")))
    return {"valid":not errors,"triples":len(graph),"counts":counts,
            "errors":errors,"warnings":warnings,
            "brick_shacl":"not run; use --brick-ontology with a local Brick release",
            "validation_scope":"RDF source coverage, references, geometry, interfaces and weather metadata; not thermal model calibration."}


def validate_brick(graph, ontology_path, report):
    from pyshacl import validate
    brick=Graph().parse(ontology_path,format="turtle")
    # Restrict focus to actual KG data nodes so published ontology classes
    # imported for RDFS classification are not themselves treated as building instances.
    from rdflib import URIRef
    focus=[n for n in set(graph.subjects()) if isinstance(n,URIRef)
           and not str(n).startswith(str(PHY)) and not str(n).startswith("urn:sinergym-brick-ext#")]
    conforms,_,details=validate(graph, shacl_graph=brick, ont_graph=brick,
                               inference="rdfs",advanced=True,focus_nodes=focus)
    report["brick_shacl"]={"conforms":bool(conforms),"details":details}
    report["valid"]=report["valid"] and bool(conforms)
    return report

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("graph",type=Path)
    p.add_argument("--brick-ontology",type=Path,help="Local versioned Brick.ttl including SHACL shapes")
    p.add_argument("--report",type=Path)
    args=p.parse_args()
    graph=Graph().parse(args.graph,format="turtle")
    report=validate_graph(graph)
    if args.brick_ontology:
        validate_brick(graph, args.brick_ontology, report)
    if args.report:
        args.report.write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps(report,indent=2))
    raise SystemExit(0 if report["valid"] else 1)


if __name__=="__main__":
    main()
