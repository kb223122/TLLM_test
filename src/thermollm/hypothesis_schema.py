"""Strict output contract for prospective, testable KG hypotheses."""
from __future__ import annotations
import json
import math
import hashlib

CATEGORIES = ("solar", "envelope", "thermal_storage", "interzone", "internal_gains",
              "air_exchange", "hvac", "weather_location")
ZONE_METRICS = {"temperature", "humidity", "occupancy", "pmv", "damper", "active_hsp", "active_csp",
                "applied_hsp", "applied_csp", "outdoor_minus_zone", "neighbor_minus_zone"}
GLOBAL_METRICS = {"outdoor_temperature", "outdoor_humidity", "direct_solar_radiation", "wind_speed",
                  "hvac_energy_kwh"}
OUTCOMES = {"temperature", "pmv", "damper", "hvac_energy_kwh"}
# Thresholds are proposed test definitions, not estimates of thermal parameters.
UNITS = {**dict.fromkeys(("temperature","active_hsp","active_csp","applied_hsp","applied_csp",
                         "outdoor_temperature","outdoor_minus_zone","neighbor_minus_zone"),"degC"),
         "humidity":"%RH","outdoor_humidity":"%RH","occupancy":"people","pmv":"PMV",
         "damper":"fraction","direct_solar_radiation":"W/m2","wind_speed":"m/s","hvac_energy_kwh":"kWh"}
OBS_ALIAS = {"active_hsp":"hsp", "active_csp":"csp"}
ANCHOR_PREDICATES = {
    "solar":{"phys:azimuthDeg","phys:tiltDeg","phys:sunExposure","phys:hasAperture","phys:hasShadingSurface"},
    "envelope":{"phys:boundaryCondition","phys:hasConstruction","phys:opaqueAreaM2","phys:areaM2"},
    "thermal_storage":{"phys:hasConstruction"},
    "interzone":{"phys:fromZone","phys:toZone","phys:viaInterface","phys:viaSurface"},
    "internal_gains":{"phys:hasInternalGain"},
    "air_exchange":{"phys:hasInfiltration","phys:hasOutdoorAirRequirement"},
    "hvac":{"phys:hasZoneSizing","phys:hasZoneEquipmentConnection"},
}
SITE_PREDICATES={"phys:city","phys:region","phys:country","phys:latitudeDeg","phys:longitudeDeg",
                 "phys:elevationM","phys:utcOffsetHours","phys:coolingDryBulb04C","phys:coolingDryBulb1C",
                 "phys:heatingDryBulb99C","phys:hottestDesignMonth","phys:coldestDesignMonth"}
SCHEMA_VERSION = "thermollm.hypothesis.v1"

class HypothesisValidationError(ValueError):
    pass

def require(ok, message):
    if not ok:
        raise HypothesisValidationError(message)

def canonical(obj):
    return json.dumps(obj,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False)

def digest(obj):
    return hashlib.sha256(canonical(obj).encode()).hexdigest()

def fields(obj, keys, name):
    require(isinstance(obj,dict) and set(obj)==set(keys.split()), f"{name}: incorrect fields")

def bounded_text(x,n,name):
    require(isinstance(x,str) and 0<len(x.strip())<=n, f"{name}: expected 1..{n} characters")

def finite(x):
    return type(x) in (int,float) and math.isfinite(x)

def scalar_equal(a,b):
    return type(a)==type(b) and a==b or finite(a) and finite(b) and a==b

def available(context,metric,zone,neighbor):
    obs=context["observations"]
    zobs=obs["zones"]
    if metric in GLOBAL_METRICS:
        return metric in obs["weather_and_system"]
    if metric=="outdoor_minus_zone":
        return "temperature" in zobs[zone] and "outdoor_temperature" in obs["weather_and_system"]
    if metric=="neighbor_minus_zone":
        return "temperature" in zobs[zone] and "temperature" in zobs[neighbor]
    # Applied setpoints are the controller's later action log, not current active setpoints.
    if metric in ("applied_hsp","applied_csp"):
        return ("hsp" if metric.endswith("hsp") else "csp") in zobs[zone]
    return OBS_ALIAS.get(metric,metric) in zobs[zone]

def check_metric(obj,context,target,outcome=False):
    metric,zone,neighbor=obj["metric"],obj["zone"],obj["neighbor"]
    require(isinstance(metric,str) and metric in (OUTCOMES if outcome else ZONE_METRICS|GLOBAL_METRICS),"unsupported metric")
    zones=context["observations"]["zones"]
    if metric in GLOBAL_METRICS:
        require(zone is None and neighbor is None,"global metric must have null zone and neighbor")
    else:
        require(isinstance(zone,str) and zone in zones,"unknown metric zone")
        if outcome: require(zone==target,"zone outcome must target hypothesis zone")
        if metric.startswith("applied_"): require(zone in context["controlled_zones"],"applied action requires a controlled zone")
        if metric=="neighbor_minus_zone":
            require(isinstance(neighbor,str) and neighbor in zones and neighbor!=zone,"invalid neighbor")
            edges=context["graph"]["relationships"]
            require(any(e[0]==zone and e[1]=="ext:adjacentTo" and e[2]==neighbor or
                        e[0]==neighbor and e[1]=="ext:adjacentTo" and e[2]==zone for e in edges),
                    "neighbor difference requires a retrieved adjacency")
        else: require(neighbor is None,"neighbor only valid for neighbor_minus_zone")
    require(available(context,metric,zone,neighbor),"metric has no telemetry mapping")

def validate_hypothesis(h,context,allowed_zones):
    fields(h,"zone categories mechanism evidence conditions prediction confounders control_relevance","hypothesis")
    z=h["zone"]
    require(isinstance(z,str) and z in allowed_zones,"target zone not requested")
    cats=h["categories"]
    require(isinstance(cats,list) and 1<=len(cats)<=3 and all(isinstance(c,str) and c in CATEGORIES for c in cats)
            and len(set(cats))==len(cats),"invalid categories")
    bounded_text(h["mechanism"],220,"mechanism")
    bounded_text(h["control_relevance"],160,"control relevance")
    conf=h["confounders"]
    require(isinstance(conf,list) and 1<=len(conf)<=4,"1..4 confounders required")
    for c in conf: bounded_text(c,100,"confounder")
    evidence=h["evidence"]
    require(isinstance(evidence,list) and 2<=len(evidence)<=8,"2..8 exact KG facts required")
    graph=context["graph"]; physical=False
    for e in evidence:
        require(isinstance(e,list) and len(e)==3 and isinstance(e[0],str) and isinstance(e[1],str),"invalid evidence triple")
        s,p,o=e
        require(type(o) in (str,int,float,bool) and (type(o)!=float or math.isfinite(o)),"invalid evidence value")
        val=graph["facts"].get(s,{}).get(p)
        literal=val is not None and any(scalar_equal(v,o) for v in (val if isinstance(val,list) else [val]))
        relation=e in graph["relationships"]
        require(literal or relation,"evidence is not an exact retrieved graph triple")
        if p.startswith(("phys:","brick:","ext:")): physical=True
    require(physical,"at least one physical predicate required")
    paths=context["selected_paths"]
    # Each physical category must ground through a selected path belonging to the target.
    for cat in cats:
        if cat=="weather_location":
            site=context["active_site"]
            require(site is not None and any(e[0]==site and e[1] in SITE_PREDICATES for e in evidence),
                    "weather_location requires active site fact")
        else:
            require(any(p["zone"]==z and p["family"]==cat and (
                any(e[0]==p["anchor"] and e[1] in ANCHOR_PREDICATES[cat] for e in evidence)
                or cat=="hvac" and any(e[1]=="brick:feeds" and e[2]==z for e in evidence))
                for p in paths),f"{cat}: cite a mechanism-specific predicate of a selected target-zone pathway")
    require(any(c!="weather_location" for c in cats),"weather/location must connect to physical zone pathway")
    pred=h["prediction"]
    fields(pred,"metric zone neighbor direction min_change horizon_steps","prediction")
    check_metric(pred,context,z,True)
    require(pred["direction"] in ("increase","decrease","stable"),"invalid prediction direction")
    require(finite(pred["min_change"]) and pred["min_change"]>0,"positive test tolerance required")
    require(type(pred["horizon_steps"])==int and 1<=pred["horizon_steps"]<=8,"horizon must be 1..8 steps")
    conditions=h["conditions"]
    require(isinstance(conditions,list) and 1<=len(conditions)<=5,"1..5 observable conditions required")
    for c in conditions:
        fields(c,"metric zone neighbor statistic op value","condition")
        check_metric(c,context,z)
        require(c["statistic"] in ("start","throughout","change"),"invalid statistic")
        require(c["op"] in ("ge","le","gt","lt","abs_le","abs_ge"),"invalid comparison")
        require(finite(c["value"]),"condition value must be finite numeric")
        if c["op"].startswith("abs_"): require(c["value"]>=0,"absolute bound must be nonnegative")
        if c["metric"].startswith("applied_"):
            require(c["statistic"]!="start","applied actions only available after decision")
        # Avoid conditioning on predicted response itself (including derived differences).
        dependent=(c["metric"]==pred["metric"] and c["zone"]==pred["zone"]) or (
            pred["metric"]=="temperature" and c["metric"] in ("outdoor_minus_zone","neighbor_minus_zone")
            and pred["zone"] in (c["zone"],c["neighbor"]))
        require(not dependent or c["statistic"]=="start","condition leaks the future outcome")
    return h

def identity(h):
    """Same conditional test, irrespective of wording, citations or order."""
    conditions=[{**c,"value":float(c["value"])+0.0} for c in h["conditions"]]
    prediction={**h["prediction"],"min_change":float(h["prediction"]["min_change"])}
    return "H_"+digest({"zone":h["zone"],"categories":sorted(h["categories"]),
            "conditions":sorted(conditions,key=canonical),"prediction":prediction})[:20]
