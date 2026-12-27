"""Common measurements, strict structured outputs and isolated context assembly."""

import json, math, re
from pathlib import Path
from .experiment_config import ZONES
from .control_decision import ControlConfig, validate_pair
from .hypothesis_schema import require, finite

GLOBAL = [
    "outdoor_temperature",
    "outdoor_humidity",
    "direct_solar_radiation",
    "wind_speed",
    "total_hvac_energy_kwh",
]
LOCAL = [
    "air_temperature",
    "air_humidity",
    "air_occ",
    "pmv",
    "damper_position",
    "htg_setpoint",
    "clg_setpoint",
]
POWER = "HVAC_electricity_demand_rate"
PROMPT = Path(__file__).with_name("experiment_prompt.md")


def keys(pmv):
    return (
        GLOBAL[:-1]
        + [POWER]
        + [
            f"{'new_pmv' if k=='pmv' and pmv=='custom' else k}_space{i}"
            for i in range(1, 6)
            for k in LOCAL
        ]
    )


def observe(raw, pmv):
    """Map unnormalised Sinergym observations once, retaining unknown values."""

    def number(k):
        v = raw[k]
        return float(v) if v is not None and math.isfinite(float(v)) else None

    watts = number(POWER)
    zones = {}
    for i, z in enumerate(ZONES, 1):
        row = [
            number(f"{'new_pmv' if k=='pmv' and pmv=='custom' else k}_space{i}")
            for k in LOCAL
        ]
        if row[2] is None or row[2] < 0:
            row[2] = None
        if not row[2]:
            row[3] = None
        zones[z] = row
    return dict(
        system=[number(k) for k in GLOBAL[:-1]]
        + [None if watts is None else watts / 4000],
        zones=zones,
    )


def refs(obs):
    result = dict(zip(GLOBAL, obs["system"]))
    for i, z in enumerate(ZONES, 1):
        result.update({f"{k}_space{i}": v for k, v in zip(LOCAL, obs["zones"][z])})
    return {"sinergym:" + k: v for k, v in result.items()}


def _object(**fields):
    return dict(type="object", properties=fields, required=list(fields), additionalProperties=False)


def _sections(c):
    """One ordered source for both the strict schema and the active instructions."""
    def array(item, n):
        return dict(type="array", items=item, minItems=n, maxItems=n)

    def zones(item):
        return _object(**{z: item for z in ZONES})

    string = {"type": "string"}
    pair = _object(
        heating=dict(type="number", minimum=12, maximum=23.25),
        cooling=dict(type="number", minimum=23.25, maximum=30),
    )
    pair["description"] = "Setpoints in degrees Celsius. cooling minus heating must be at least 0.25 Celsius."
    yield "zone_assessments", zones(string), (
        "For each zone, briefly link the context and evidence to thermal demand, occupied comfort risk "
        "and opportunities to save energy."
    )
    if c.impact:
        choice = dict(type="string", enum=["A", "B", "C"])
        candidate = _object(
            id=choice,
            action=pair,
            thermal_response=string,
            comfort_risk=string,
            relative_energy=string,
            interaction=string,
            uncertainty=string,
        )
        yield "candidates", zones(array(candidate, 3)), (
            "Compare three distinct feasible current actions A, B and C per zone. "
            "Tailor them to the evidence. Estimate delayed thermal response, comfort risk, "
            "relative energy and cross-zone effects qualitatively. State uncertainty."
        )
    yield "coordination", string, (
        "Summarize how to balance all five zones' comfort and shared HVAC energy based on each zones' demand and control GOAL."
    )
    if c.impact:
        yield "selected", zones(choice), "Choose one current candidate ID per zone as a joint decision."
        if c.horizon > 1:
            yield "future_plan", zones(array(pair, c.horizon - 1)), (
                f"Give exactly {c.horizon - 1} provisional setpoint objects per zone starting "
                "next interval. Only the selected current action executes."
            )
    elif c.horizon > 1:
        yield "plan", zones(array(pair, c.horizon)), (
            f"Give exactly {c.horizon} setpoint objects per zone starting now. "
            "Only the first executes. Later steps are provisional to account for thermal delays and future impacts."
        )
    else:
        yield "actions", zones(pair), "Give the current heating and cooling setpoints for each zone."


def schema(c):
    return _object(**{key: field for key, field, _ in _sections(c)})


def _proposal(zone, c):
    """Recover a unique proposed pair for audit, even if another field fails."""
    if c.impact:
        candidates = zone["candidates"]
        if not isinstance(candidates, list) or zone["selected"] not in ("A", "B", "C"):
            return None
        matches = [item.get("action") for item in candidates
                   if isinstance(item, dict) and item.get("id") == zone["selected"]]
        return matches[0] if len(matches) == 1 else None
    if c.horizon > 1:
        plan = zone["plan"]
        return plan[0] if isinstance(plan, list) and plan else None
    return zone["actions"]


def parse(raw, c):
    """Decode once, then validate each zone independently against its schema.

    An unreadable/non-object response raises. A readable object may contain
    incomplete zone records; preserve valid zones and return explicit errors.
    """
    from jsonschema import Draft202012Validator

    def unique(items):
        require(len(dict(items)) == len(items), "duplicate JSON key")
        return dict(items)

    def reject_constant(value):
        raise ValueError(f"non-JSON number: {value}")

    def safe_float(value):
        number = float(value)
        # An overflowing number invalidates its zone instead of breaking logging.
        return number if math.isfinite(number) else None

    d = json.loads(raw, object_pairs_hook=unique, parse_constant=reject_constant,
                   parse_float=safe_float)
    require(isinstance(d, dict), "reply must be a JSON object")
    contract = schema(c)["properties"]
    fields = [key for key in contract if key != "coordination"]
    result = dict(actions={}, zone_assessments={}, proposal={}, errors={}, reply_errors=[])
    if c.horizon > 1:
        result["plan"] = {}
    if c.impact:
        result["candidates"] = {}
        result["selected"] = {}
    coordination = d.get("coordination")
    if not isinstance(coordination, str) or not coordination.strip():
        result["reply_errors"].append("missing or invalid coordination")
    else:
        result["coordination"] = coordination
    if set(d) - set(contract):
        result["reply_errors"].append("unexpected top-level fields")
    for key in fields:
        if isinstance(d.get(key), dict) and set(d[key]) - set(ZONES):
            result["reply_errors"].append(f"unexpected zone keys in {key}")

    def get(key, zone):
        value = d.get(key)
        return value.get(zone) if isinstance(value, dict) else None

    cfg = ControlConfig()

    def named_pair(value):
        return validate_pair([value["heating"], value["cooling"]], cfg)

    for z in ZONES:
        zone = {key: get(key, z) for key in fields}
        proposed = _proposal(zone, c)
        result["proposal"][z] = (
            [proposed.get("heating"), proposed.get("cooling")]
            if isinstance(proposed, dict) else None
        )
        assessment = zone["zone_assessments"]
        result["zone_assessments"][z] = assessment if isinstance(assessment, str) else None
        try:
            for key, value in zone.items():
                validator = Draft202012Validator(contract[key]["properties"][z])
                error = next(validator.iter_errors(value), None)
                if error:
                    # Do not embed arbitrarily long model output in a failure reason.
                    loc = ".".join(str(i) for i in error.absolute_path)
                    raise ValueError(f"{key}{'.' + loc if loc else ''}: {error.validator} validation failed")
            require(bool(assessment.strip()), "empty zone assessment")
            if c.impact:
                candidates = zone["candidates"]
                options = {a["id"]: named_pair(a["action"]) for a in candidates}
                require(len(options) == 3 and len(set(map(tuple, options.values()))) == 3,
                        "expected three distinct IDs and setpoint pairs")
                require(all(v.strip() for a in candidates for k, v in a.items()
                            if k not in ("action", "id")), "empty impact evaluation")
                pair = options[zone["selected"]]
                if c.horizon > 1:
                    plan = [pair] + [named_pair(item) for item in zone["future_plan"]]
                result["candidates"][z] = [dict(a, action=options[a["id"]]) for a in candidates]
                result["selected"][z] = zone["selected"]
            elif c.horizon > 1:
                plan = [named_pair(item) for item in zone["plan"]]
                pair = plan[0]
            else:
                pair = named_pair(zone["actions"])
            result["actions"][z] = pair
            if c.horizon > 1:
                result["plan"][z] = plan
        except ValueError as exc:
            result["errors"][z] = str(exc)
    return result


def validate_command(command):
    """Final safety check on the assembled internal zone map."""
    require(set(command) == set(ZONES), "combined command missing or adding zones")
    return {z: validate_pair(command[z], ControlConfig()) for z in ZONES}


def prompt_observations(system, zones):
    system_fields = (
        "outdoor_temperature_C",
        "outdoor_relative_humidity_pct",
        "direct_solar_W_m2",
        "wind_speed_m_s",
        "previous_HVAC_kWh",
    )
    zone_fields = (
        "air_temperature_C",
        "relative_humidity_pct",
        "occupancy_people",
        "pmv",
        "damper_fraction",
        "active_hsp_C",
        "active_csp_C",
    )
    return {
        "system": dict(zip(system_fields, system, strict=True)),
        "zones": {
            zone: dict(zip(zone_fields, readings, strict=True))
            for zone, readings in zones.items()
        },
    }


def prompt_setpoints(pair):
    if pair is None:
        return None
    if isinstance(pair, (list, tuple)) and len(pair) == 2:
        return {"heating_C": pair[0], "cooling_C": pair[1]}
    # A malformed model proposal can still be included as diagnostic feedback.
    return {"unparsed_setpoints": pair}


def messages(c, step, stamp, obs, past, feedback, kg=None, insights=None):
    rules = [PROMPT.read_text().strip()]
    data = dict(
        step=step,
        time=stamp,
        current=prompt_observations(obs["system"], obs["zones"]),
        pmv_source=c.pmv,
    )
    if c.pmv == "custom":
        data["pmv_assumptions"] = (
            "radiant=air, RH 40%, air 0.15 m/s, met 1.1, clo 0.5 Jun-Sep else 1.0"
        )
    if c.arm in ("E2", "E4", "E5"):
        data["physical_context"] = kg
        rules.append(
            "The physical context contains baseline building facts and a subset of pathway details selected from the building knowledge graph using current observations. Use the supplied facts to assess plausible loads. A pathway’s inclusion does not establish causality, and its omission does not establish absence."
        )
    if c.arm in ("E3", "E4", "E5"):
        data["history"] = [
            {
                "time": time,
                **prompt_observations(system, zones),
                "accepted_setpoints_to_next_step": (
                    {zone: prompt_setpoints(pair) for zone, pair in accepted.items()}
                    if accepted is not None
                    else None
                ),
            }
            for time, system, zones, accepted in past
        ]
        rules.append(
            "History is ordered oldest first. Each entry contains observations at its timestamp and accepted setpoints for the interval starting at that timestamp. The energy reading describes the preceding interval. Compare changes after accepted commands across zones and account for delays and simultaneous disturbances. Associations alone cannot identify causal effects."
        )
    if c.arm == "E5":
        data["zone_evidence"] = insights
        glossary = (
            Path(__file__)
            .with_name("control_prompt.md")
            .read_text()
            .split("EVIDENCE GLOSSARY", 1)[1]
            .split("INDEPENDENT CONTROL JUDGMENT")[0]
        )
        rules.append(
            "EVIDENCE GLOSSARY"
            + glossary.replace(
                "Cite only relevant IDs allowed for the zone; this applies to candidate assessments and final justification.",
                "",
            )
            + "Assess measurements independently first. Use applicable hypotheses and diagnostic explanations only as optional aids. Prefer measurements when evidence conflicts. Cite only evidence IDs used in the relevant zone assessment."
        )
    if feedback:
        data["previous_feedback"] = {
            "zones": {
                zone: {
                    key: prompt_setpoints(value)
                    if key in ("proposal", "submitted", "accepted")
                    else value
                    for key, value in decision.items()
                }
                for zone, decision in feedback["zones"].items()
            }
        }
    rules.extend(f"{key}: {instruction}" for key, _, instruction in _sections(c))
    return [
        dict(role="system", content="\n".join(rules)),
        dict(
            role="user",
            content=json.dumps(data, separators=(",", ":"), allow_nan=False),
        ),
    ]


def fallback(obs, stamp):
    low, high = (23.0, 26.0) if 6 <= int(stamp[5:7]) <= 9 else (20.0, 23.5)
    result = {}
    for z, (temp, _, occ, pmv, *_) in obs["zones"].items():
        h, k = (12.0, 30.0) if occ == 0 else (low, high)
        if pmv is not None and temp is not None:
            if pmv < -0.5:
                h = min(23.25, max(low, temp + 0.5))
            if pmv > 0.5:
                h, k = 12.0, max(23.25, min(high, temp - 0.5))
        result[z] = validate_pair([h, k], ControlConfig())
    return result


def setpoint_changes(active, pair):
    """Compare each command with the pre-action readings, including on mixed steps."""
    changes = {}
    for key, old, new in zip(("heating", "cooling"), active, pair, strict=True):
        if old is None:
            changes[key] = None
            continue
        delta = new - old
        direction = "unchanged" if abs(delta) <= 1e-5 else "increased" if delta > 0 else "decreased"
        changes[key] = dict(delta_C=delta, direction=direction)
    return changes


def contradictions(d, obs):
    """Flag explicit direction claims only. Never gate actuation on prose."""
    expected = {
        "raise": "increased", "increase": "increased",
        "lower": "decreased", "decrease": "decreased",
        "hold": "unchanged", "maintain": "unchanged",
    }
    flags = {}
    for z, pair in d["actions"].items():
        active = obs["zones"][z][-2:]
        changes = setpoint_changes(active, pair)
        for i, (key, field) in enumerate((("HSP", "heating"), ("CSP", "cooling"))):
            old = active[i]
            if old is None:
                continue
            for verb in re.findall(
                r"\b(raise|lower|increase|decrease|hold|maintain) (?:the )?"
                + key
                + r"\b",
                d["zone_assessments"][z],
                re.I,
            ):
                if expected[verb.lower()] != changes[field]["direction"]:
                    flags[z] = f'Check "{verb} {key}" against {old:g} to {pair[i]:g}'
    return flags
