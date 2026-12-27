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


def schema(c):
    def obj(**p):
        return dict(
            type="object", properties=p, required=list(p), additionalProperties=False
        )

    def array(item, n):
        return dict(type="array", items=item, minItems=n, maxItems=n)

    def zones(item):
        return obj(**{z: item for z in ZONES})

    string = {"type": "string"}
    pair = obj(
        heating=dict(type="number", minimum=12, maximum=23.25),
        cooling=dict(type="number", minimum=23.25, maximum=30),
    )
    pair["description"] = "Setpoints in degrees Celsius. cooling minus heating must be at least 0.25 Celsius."
    fields = {}
    if c.impact:
        choice = dict(type="string", enum=["A", "B", "C"])
        fields["candidates"] = zones(
            array(
                obj(
                    id=choice,
                    action=pair,
                    thermal_response=string,
                    comfort_risk=string,
                    relative_energy=string,
                    interaction=string,
                    uncertainty=string,
                ),
                3,
            )
        )
        fields["selected"] = zones(choice)
    fields["actions"] = zones(pair)
    if c.horizon > 1:
        fields["plan"] = zones(array(pair, c.horizon))
    return obj(**fields, justification=zones(string), coordination=string)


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
    result = dict(actions={}, justification={}, proposal={}, errors={}, reply_errors=[])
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
        proposed = get("actions", z)
        # Keep recoverable proposals even when the bounds/deadband are invalid.
        result["proposal"][z] = (
            [proposed.get("heating"), proposed.get("cooling")]
            if isinstance(proposed, dict) else proposed
        )
        justification = get("justification", z)
        result["justification"][z] = justification if isinstance(justification, str) else None
        try:
            for key in fields:
                validator = Draft202012Validator(contract[key]["properties"][z])
                error = next(validator.iter_errors(get(key, z)), None)
                if error:
                    # Do not embed arbitrarily long model output in a failure reason.
                    loc = ".".join(str(i) for i in error.absolute_path)
                    raise ValueError(f"{key}{'.' + loc if loc else ''}: {error.validator} validation failed")
            pair = named_pair(proposed)
            require(bool(justification.strip()), "empty justification")
            if c.horizon > 1:
                plan = [named_pair(item) for item in get("plan", z)]
                require(pair == plan[0], "plan must begin with selected action")
            if c.impact:
                options = {
                    a["id"]: named_pair(a["action"]) for a in get("candidates", z)
                }
                require(
                    len(options) == 3
                    and len(set(map(tuple, options.values()))) == 3
                    and options.get(get("selected", z)) == pair,
                    "invalid alternatives or selection",
                )
            result["actions"][z] = pair
            if c.horizon > 1:
                result["plan"][z] = plan
            if c.impact:
                result["candidates"][z] = [
                    dict(a, action=options[a["id"]]) for a in get("candidates", z)
                ]
                result["selected"][z] = get("selected", z)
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
            + "Assess measurements independently first. Use applicable hypotheses and diagnostic explanations only as optional aids. Prefer measurements when evidence conflicts. Mention an evidence ID in the justification only when used."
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
    if c.impact:
        rules.append(
            "Compare three distinct feasible named setpoint objects A/B/C per zone tailored to present conditions. Assess qualitative effects, including uncertain interactions. Select one unchanged pair per zone jointly. No simulated alternatives."
        )
    if c.horizon > 1:
        rules.append(
            f"Plan exactly {c.horizon} named setpoint objects per zone including current action first. Later setpoints are provisional. Only index zero executes before reassessment."
        )
    else:
        rules.append(
            "Select only the current action while considering delayed effects."
        )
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


def contradictions(d, obs):
    """Flag explicit direction claims only. Never gate actuation on prose."""
    flags = {}
    for z, pair in d["actions"].items():
        for i, key in enumerate(("HSP", "CSP")):
            old = obs["zones"][z][5 + i]
            if old is None:
                continue
            for verb in re.findall(
                r"\b(raise|lower|increase|decrease|hold|maintain) (?:the )?"
                + key
                + r"\b",
                d["justification"][z],
                re.I,
            ):
                delta = pair[i] - old
                if (
                    verb.lower() in ("raise", "increase")
                    and delta <= 0
                    or verb.lower() in ("lower", "decrease")
                    and delta >= 0
                    or verb.lower() in ("hold", "maintain")
                    and abs(delta) > 1e-5
                ):
                    flags[z] = f'Check "{verb} {key}" against {old:g} to {pair[i]:g}'
    return flags
