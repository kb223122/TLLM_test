"""Validate source coverage, physics SHACL constraints and optional Brick SHACL."""
from __future__ import annotations

import argparse
import json
import hashlib
import math
from collections import Counter
from pathlib import Path

from rdflib import Graph, Literal
from rdflib.namespace import RDF, RDFS, SH, OWL

if __package__:
    from .kg_builder import BRICK, PHY
else:
    from kg_builder import BRICK, PHY


PHYSICS_SHAPES = Path(__file__).with_name("kg_physics_shapes.ttl")


def validate_graph(graph, builder=None):
    errors=[]
    warnings=list(builder.warnings) if builder else []
    counts={}
    def numeric(node, predicate):
        value = graph.value(node, predicate)
        if value is None:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            errors.append(f"{node}: nonnumeric value for {predicate}")
            return None
        if not math.isfinite(number):
            errors.append(f"{node}: nonfinite value for {predicate}")
            return None
        return number

    for cls in (BRICK.HVAC_Zone, PHY.Surface, PHY.Aperture, PHY.ShadingSurface,
                PHY.Construction, PHY.Material, PHY.ConstructionLayer,
                PHY.ThermalInterface, PHY.DirectionalAdjacency, PHY.WeatherLocation, PHY.AirNode):
        counts[str(cls).split("#")[-1]]=len(set(graph.subjects(RDF.type,cls)))
    for n in graph.subjects(RDF.type,PHY.Surface):
        for p in (PHY.belongsToZone, PHY.hasConstruction, PHY.areaM2, PHY.tiltDeg,
                  PHY.boundaryCondition,PHY.verticesJSON):
            if graph.value(n,p) is None:
                errors.append(f"{n}: missing {p}")
        area=numeric(n,PHY.areaM2)
        if area is not None and area<=0:
            errors.append(f"{n}: non-positive area")
        ap=numeric(n,PHY.apertureAreaM2)
        opaque=numeric(n,PHY.opaqueAreaM2)
        if None not in (area,ap,opaque) and abs(area-ap-opaque)>1e-5 + 2e-6*abs(area):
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
            "physics_shacl":"not run; call validate_physics",
            "brick_shacl":"not run; use --brick-ontology with a local Brick release",
            "validation_scope":"RDF coverage and static physical consistency; physics SHACL and Brick SHACL reported separately. No thermal model calibration or control-performance validation."}


def validate_physics(graph, report, shapes_path=PHYSICS_SHAPES):
    """Validate explicit physical data against our versioned SHACL profile.

    Meta-SHACL checks the shape definitions first. No ontology inference is
    necessary here because the converter assigns the relevant types explicitly.
    The original data graph is not modified by validation.
    """
    from pyshacl import validate, __version__ as shacl_version
    shapes_path = Path(shapes_path)
    shapes = Graph().parse(shapes_path, format="turtle")
    conforms, result_graph, details = validate(
        graph, shacl_graph=shapes, inference="none", advanced=True,
        meta_shacl=True, inplace=False,
    )
    if isinstance(result_graph, Graph):
        results = set(result_graph.subjects(RDF.type, SH.ValidationResult))
        severity = Counter(str(result_graph.value(n, SH.resultSeverity)).rsplit("#", 1)[-1]
                           for n in results)
        result_count = len(results)
    else:
        # pySHACL also returns a validation failure object for malformed constraints.
        severity = {}
        result_count = None
    targets = set()
    for predicate in (SH.targetClass, SH.targetSubjectsOf, SH.targetObjectsOf, SH.targetNode):
        targets.update(shapes.subjects(predicate))
    ontology = next(iter(shapes.subjects(RDF.type, OWL.Ontology)), None)
    report["physics_shacl"] = {
        "conforms": bool(conforms),
        "profile": "ThermoLLM generated EnergyPlus physics graph",
        "shapes_file": shapes_path.name,
        "shape_version": str(shapes.value(ontology, OWL.versionInfo)) if ontology else None,
        "shapes_sha256": hashlib.sha256(shapes_path.read_bytes()).hexdigest(),
        "targeted_node_shapes": len(targets),
        "meta_shacl": "passed",
        "validator": f"pySHACL {shacl_version}",
        "result_count": result_count,
        "results_by_severity": dict(severity),
        "details": str(details),
    }
    report["valid"] = report["valid"] and bool(conforms)
    return report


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
    report["brick_shacl"]={"conforms":bool(conforms),"details":details,
                          "ontology": f"Brick ({Path(ontology_path).parent.name}); data instance focus, RDFS inference",
                          "ontology_sha256": hashlib.sha256(Path(ontology_path).read_bytes()).hexdigest()}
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
    report["graph_sha256"]=hashlib.sha256(args.graph.read_bytes()).hexdigest()
    validate_physics(graph, report)
    if args.brick_ontology:
        validate_brick(graph, args.brick_ontology, report)
    if args.report:
        args.report.write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps(report,indent=2))
    raise SystemExit(0 if report["valid"] else 1)


if __name__=="__main__":
    main()
