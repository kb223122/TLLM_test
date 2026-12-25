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
    pair = array(dict(type="number", minimum=12, maximum=30), 2)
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
    from jsonschema import validate

    def unique(items):
        require(len(dict(items)) == len(items), "duplicate JSON key")
        return dict(items)

    d = json.loads(raw, object_pairs_hook=unique)
    validate(d, schema(c))
    cfg = ControlConfig()
    for z in ZONES:
        pair = validate_pair(d["actions"][z], cfg)
        require(
            bool(d["justification"][z].strip() and d["coordination"].strip()),
            "empty justification",
        )
        if c.horizon > 1:
            for item in d["plan"][z]:
                validate_pair(item, cfg)
            require(pair == d["plan"][z][0], "plan must begin with selected action")
        if c.impact:
            options = {
                a["id"]: validate_pair(a["action"], cfg) for a in d["candidates"][z]
            }
            require(
                len(set(map(tuple, options.values()))) == 3
                and options.get(d["selected"][z]) == pair,
                "invalid alternatives or selection",
            )
    return d


def messages(c, step, stamp, obs, past, feedback, kg=None, insights=None):
    rules = [PROMPT.read_text().strip()]
    data = dict(
        step=step,
        time=stamp,
        current=obs,
        system_columns=[
            "outdoor_C",
            "outdoor_RH_pct",
            "direct_solar_W_m2",
            "wind_m_s",
            "previous_HVAC_kWh",
        ],
        zone_columns=[
            "air_C",
            "RH_pct",
            "people",
            "PMV",
            "damper_fraction",
            "active_HSP_C",
            "active_CSP_C",
        ],
        pmv_source=c.pmv,
    )
    if c.pmv == "custom":
        data["pmv_assumptions"] = (
            "radiant=air, RH 40%, air 0.15 m/s, met 1.1, clo 0.5 Jun-Sep else 1.0"
        )
    if c.arm in ("E2", "E4", "E5"):
        data["physical_context"] = kg
        rules.append(
            "Use retrieved geometry, solar exposure, materials, neighboring zones and equipment to assess plausible loads. Selection and order do not establish causal importance or measured heat transfer."
        )
    if c.arm in ("E3", "E4", "E5"):
        data["history"] = dict(
            columns=["time", "system", "zones", "accepted_pairs_to_next_step"],
            rows=list(past),
        )
        rules.append(
            "History uses the current column order, oldest first. Compare changes after accepted commands across zones and account for delays and simultaneous disturbances. Associations alone cannot identify causal effects."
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
        data["previous_feedback"] = feedback
    if c.impact:
        rules.append(
            "Compare three distinct feasible pairs A/B/C per zone tailored to present conditions. Assess qualitative effects, including uncertain interactions. Select one unchanged pair per zone jointly. No simulated alternatives."
        )
    if c.horizon > 1:
        rules.append(
            f"Plan exactly {c.horizon} pairs per zone including current action first. Later pairs are provisional. Only index zero executes before reassessment."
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
