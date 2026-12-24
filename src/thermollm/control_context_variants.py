"""Final-control-only context projections for matched ablations.

The upstream KG, history, verification and diagnosis pipeline stays unchanged.
Derived knowledge is deliberately retained; these are not KG-free pipelines.
"""
from __future__ import annotations
from copy import deepcopy
from .hypothesis_schema import require

VARIANTS=("full","no_direct_kg","insights_only")

def _without_graph_citations(test):
    if test is None: return None
    return {k:deepcopy(v) for k,v in test.items() if k!="evidence"}

def _summary(window):
    """A tested hypothesis result, not a replay of the raw temporal data."""
    outcome=window["outcome"]
    return {"id":window["id"],"status":window["status"],
            "horizon_steps":window["end_step"]-window["start_step"],
            "outcome":{k:deepcopy(outcome[k]) for k in ("metric","zone","direction","unit","min_change","delta")},
            "guards_passed":all(c["passed"] is True for c in window["conditions"])}

def project_control_context(payload,variant):
    require(variant in VARIANTS,"unknown control context variant")
    if variant=="full":
        # Preserve existing full prompt context exactly apart from mode metadata.
        return {**payload,"context_variant":variant}
    c=payload["retrieved_context"]
    full_history=variant=="no_direct_kg"
    observations=c["observations"]
    def values(mapping): return {m:{"value":deepcopy(v["value"])} for m,v in mapping.items()}
    # Stable zone identities and labels are necessary for actuation, not a spatial graph.
    clean={"schema":"thermollm.current_observation.v1","timestamp":c["timestamp"],
           "controlled_zones":list(c["controlled_zones"]),
           "zone_labels":{z:c["graph"]["facts"].get(z,{}).get("rdfs:label",z) for z in observations["zones"]},
           "observations":{"weather_and_system":values(observations["weather_and_system"]),
                           "zones":{z:values(m) for z,m in observations["zones"].items()}}}
    by_zone={}; allowed={}
    for z,original in payload["zone_evidence"].items():
        # Deep copy prevents accidentally altering the persistent registry or another arm.
        hs=deepcopy(original["hypotheses"]); ds=deepcopy(original["diagnostic_insights"])
        refs=set()
        for h in hs:
            h["hypothesis"]=_without_graph_citations(h["hypothesis"])
            refs.add(h["id"])
            windows=h.pop("verification_windows")
            refs.update(e["id"] for e in windows)
            h["verification_windows" if full_history else "verification_summaries"]=windows if full_history else [_summary(e) for e in windows]
        for d in ds:
            d["refinement_test"]=_without_graph_citations(d.get("refinement_test"))
            for finding in d["findings"]:
                finding.pop("kg_evidence",None)
                if not full_history: finding.pop("observation_refs",None)
            refs.add(d["diagnosis_id"]); refs.add(d["parent_hypothesis_id"])
            if d["refinement_id"]: refs.add(d["refinement_id"])
            refs.update(d["evidence_ids"])
            windows=d.pop("verification_windows")
            d["verification_windows" if full_history else "verification_summaries"]=windows if full_history else [_summary(e) for e in windows]
        by_zone[z]={"hypotheses":hs,"diagnostic_insights":ds}
        if full_history:
            ts=deepcopy(original["comparable_transitions"])
            # Drop explicit KG-adjacency-derived neighbor lists; all observed
            # zone series remain in rolling history. The retrieval score may
            # still be computed using physical context upstream.
            for t in ts:
                t.pop("neighbor_temperatures_start",None)
                t.pop("neighbor_temperatures_end",None)
                refs.add(t["id"])
            by_zone[z]["comparable_transitions"]=ts
        allowed[z]=sorted(refs)
    result={"schema":payload["schema"],"context_variant":variant,
            "decision_step":payload["decision_step"],"retrieved_context":clean,
            "zone_evidence":by_zone,"allowed_evidence_refs_by_zone":allowed,
            "interpretation":("No direct graph or raw graph citations. Hypotheses/diagnoses are KG-derived conditional knowledge. "
              "Current guard checks are partial, not future eligibility. "+
              ("Completed history and comparable observed joint transitions are supplied; these do not identify counterfactual outcomes."
               if full_history else "No raw rolling history, comparable transitions, per-window samples or observation citations. Only summarized hypothesis verification and diagnostic knowledge; unknown recent dynamics remain unknown."))}
    if full_history: result["operational_frames"]=deepcopy(payload["operational_frames"])
    return result
