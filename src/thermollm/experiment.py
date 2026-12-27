"""Shared experiment loop. Simulator and OpenAI are imported only when needed."""

import json, os, sys, signal, time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "thermollm"
from .experiment_config import Settings, ROOT, ZONES
from .experiment_control import (
    messages,
    observe,
    refs,
    keys,
    parse,
    contradictions,
    setpoint_changes,
    fallback,
    schema,
    validate_command,
    POWER,
)
from .experiment_log import Journal
from .hypothesis_schema import require, finite


def pairs(vector):
    if vector is None or len(vector) != 10:
        return None
    nums = [float(n) for n in vector]
    if not all(map(finite, nums)):
        return None
    return {z: nums[i * 2 : i * 2 + 2] for i, z in enumerate(ZONES)}


def same(a, b):
    return (
        None
        if not a or not b
        else all(abs(x - y) <= 1e-5 for z in ZONES for x, y in zip(a[z], b[z]))
    )


class Auxiliary:
    def __init__(self, client, log):
        self.client = client
        self.log = log

    def for_stage(self, stage):
        def call(msg):
            raw, finish = self.log.request(
                self.client, stage, self.step, msg, {"type": "json_object"}
            )
            require(finish == "stop", "incomplete auxiliary reply")
            return raw

        return call


class Experiment:
    def __init__(self, c, log, client):
        self.c = c
        self.log = log
        self.client = client
        self.previous = None
        self.past = deque(maxlen=c.history)
        self.runtime = None
        self.retriever = None
        if c.arm == "E5":
            from .revised_runtime import RevisedRuntime

            self.runtime = RevisedRuntime(
                kg_path=c.kg,
                weather_filename=c.weather,
                zone_names=ZONES,
                output_dir=log.path,
                scope=log.name,
                auxiliary=Auxiliary(client, log) if client else None,
            )
            self.retriever = self.runtime.retriever
        elif c.arm in ("E2", "E4"):
            from .kg_retriever import KGContextRetriever

            self.retriever = KGContextRetriever(c.kg)
        if self.retriever:
            from rdflib.namespace import RDFS
            from .kg_context_formatter import identifier

            self.ids = {
                str(self.retriever.graph.value(z, RDFS.label)): identifier(z)
                for z in self.retriever.controlled
            }
            require(
                set(self.ids) == set(ZONES) and c.weather in self.retriever.sites,
                "zone/weather mismatch",
            )

    def build(self, t, stamp, obs):
        kg = insights = None
        if self.retriever:
            if self.runtime:
                from .control_context import build_control_context, ControlContextConfig

                rt = self.runtime
                result = rt.update_evidence(t, refs(obs), stamp)
                payload = build_control_context(
                    result,
                    rt.history,
                    rt.registry,
                    t,
                    ControlContextConfig(max_input_bytes=max(self.c.budget, 240000)),
                )
                # Keep E4 and E5 raw observations identical. No extra archived matches.
                insights = {
                    z: {
                        k: v
                        for k, v in payload["zone_evidence"][uid].items()
                        if k != "comparable_transitions"
                    }
                    for z, uid in self.ids.items()
                }
            else:
                result = self.retriever.retrieve(refs(obs), self.c.weather, stamp)
            ctx = result.context
            paths = sorted(
                ctx["selected_paths"],
                key=lambda p: (p["zone"], p["family"], p["anchor"]),
            )
            kg = dict(
                zone_ids=self.ids,
                graph=ctx["graph"],
                baseline_envelope=ctx["baseline_envelope"],
                paths=[{k: v for k, v in p.items() if k not in ("priority", "reasons")} for p in paths],
            )
            self.log.append(
                "retrieval.jsonl",
                dict(
                    step=t,
                    # Keep the former compact index for existing analysis scripts.
                    selected=[
                        [p["zone"], p["family"], p["anchor"], p["priority"]]
                        for p in paths
                    ],
                    selected_paths=paths,
                    baseline_context_bytes=result.audit["baseline_context_bytes"],
                    context_bytes=result.audit["context_bytes"],
                    max_context_bytes=result.audit["max_context_bytes"],
                ),
            )
        return messages(self.c, t, stamp, obs, self.past, self.previous, kg, insights)

    def decide(self, t, stamp, obs):
        c = self.c
        start = time.perf_counter()
        d = None
        raw = None
        reason = None
        success = False
        fmt = dict(
            type="json_schema",
            json_schema=dict(name="hvac_control", strict=True, schema=schema(c)),
        )
        phase = "context"
        try:
            msg = self.build(t, stamp, obs)
            phase = "control"
            reply = self.log.request(self.client, "control", t, msg, fmt)
            if c.mode == "dry_run":
                return
            raw, finish = reply
            success = True
            require(finish == "stop", "incomplete response")
            d = parse(raw, c)
        except Exception as e:
            if (
                c.mode == "dry_run"
                or isinstance(e, MemoryError)
                or (
                    isinstance(e, OSError)
                    and not isinstance(e, (TimeoutError, ConnectionError))
                )
            ):
                raise
            if type(e).__name__ in (
                "AuthenticationError",
                "BadRequestError",
                "NotFoundError",
                "PermissionDeniedError",
            ):
                raise
            reason = ("invalid_output" if success else phase) + ": " + type(e).__name__
            if isinstance(e, ValueError) or type(e).__name__ == "ValidationError":
                reason += " " + str(e).splitlines()[0][:100]
        # A rejected whole reply has no usable zone actions. A readable reply
        # retains every independently validated zone, even if its peers failed.
        valid = d["actions"] if d is not None else {}
        proposals = d["proposal"] if d is not None else {z: None for z in ZONES}
        why = d["zone_assessments"] if d is not None else {z: None for z in ZONES}
        errors = d["errors"] if d is not None else {z: reason for z in ZONES}
        reply_errors = d["reply_errors"] if d is not None else [reason]
        flags = contradictions(d, obs) if d else {}
        backup = fallback(obs, stamp) if len(valid) < len(ZONES) else {}
        submit = validate_command({z: valid[z] if z in valid else backup[z] for z in ZONES})
        zone_decisions = {
            z: dict(
                source="llm" if z in valid else "fallback",
                reason=errors.get(z),
                proposal=proposals[z],
                justification=why[z],
                submitted=submit[z],
                submitted_changes=setpoint_changes(obs["zones"][z][-2:], submit[z]),
                accepted_changes=None,
                accepted=None,
                flag=flags.get(z),
            )
            for z in ZONES
        }
        source = "llm" if len(valid) == len(ZONES) else "mixed" if valid else "fallback"
        row = dict(
            step=t,
            time=stamp,
            current=obs,
            proposal=proposals,
            justification=why,  # Legacy log column now holds the pre-decision assessments.
            coordination=d.get("coordination") if d else None,
            selected=d.get("selected") if d else None,
            plan=d.get("plan") if d else None,
            submitted=submit,
            source=source,
            reason=reason or ("; ".join(reply_errors) if reply_errors else None),
            reply_errors=reply_errors,
            zone_decisions=zone_decisions,
            flags=flags,
            api_success=success,
            invalid=success and bool(errors or reply_errors),
            decision_s=time.perf_counter() - start,
        )
        self.log.append(
            "decisions.jsonl",
            dict(
                row,
                **(
                    {"evidence_update": self.runtime.last_stage} if self.runtime else {}
                ),
            ),
        )
        if c.verbose:
            print("Decision", t, source, flush=True)
            for z, decision in zone_decisions.items():
                print(z, decision["source"].upper(), decision["submitted"],
                      "reason:", decision["reason"], "proposal:", decision["proposal"],
                      "assessment:", decision["justification"], "changes:", decision["submitted_changes"],
                      flush=True)
            if row["reason"]:
                print("Reply issue:", row["reason"], flush=True)
        return row

    def remember(self, row):
        c = self.c
        accepted = row["accepted"]
        if c.arm in ("E3", "E4", "E5"):
            self.past.append(
                [
                    row["time"],
                    row["current"]["system"],
                    row["current"]["zones"],
                    accepted,
                ]
            )
        if self.runtime and accepted:
            self.runtime.record_transition(
                row["step"], [x for z in ZONES for x in accepted[z]], True
            )
        # Older recorded trajectories have only a step-wide source.
        decisions = row.get("zone_decisions") or {
            z: dict(
                source=row["source"],
                reason=row.get("reason"),
                proposal=(row.get("proposal") or {}).get(z) if isinstance(row.get("proposal"), dict) else None,
                justification=(row.get("justification") or {}).get(z) if isinstance(row.get("justification"), dict) else None,
                submitted=(row.get("submitted") or {}).get(z),
                flag=(row.get("flags") or {}).get(z),
            )
            for z in ZONES
        }
        feedback = {}
        for z, decision in decisions.items():
            enabled = (c.llm_feedback if decision["source"] == "llm" else c.fallback_feedback)
            if enabled:
                # Keep feedback small and compatible with old traces. Never feed a
                # provisional plan or a hypothetical replay action into the next step.
                feedback[z] = {
                    key: decision.get(key) for key in ("source", "reason", "proposal", "submitted", "flag")
                }
                feedback[z]["assessment"] = decision.get("justification")
                feedback[z]["accepted"] = accepted.get(z) if accepted else None
        self.previous = {"zones": feedback} if feedback else None


def offline(exp):
    """Replay a recorded trajectory. Never insert hypothetical actions into history."""
    c = exp.c
    if not c.trace:
        raw = {
            k.split(":")[1]: v
            for k, v in json.loads(
                (ROOT / "examples/retrieval_step40.json").read_text()
            ).items()
        }
        raw[POWER] = 4000 * raw["total_hvac_energy_kwh"]
        for i in range(1, 6):
            k = f"pmv_space{i}"
            if raw[k] == "unoccupied":
                raw[k] = None
        exp.decide(40, "1991-06-01T10:00:00", observe(raw, "energyplus"))
        return
    path = Path(c.trace)
    config = path.with_name("config.json")
    if config.exists():
        source = json.loads(config.read_text())["settings"]
        require(
            source["weather"] == c.weather
            and source["pmv"] == c.pmv
            and source["mode"] == "simulation",
            "trace weather, PMV or mode mismatch",
        )
    prev = None
    with path.open() as f:
        for line in f:
            item = json.loads(line)
            stamp = item["time"]
            t = item["step"]
            if prev:
                require(
                    t == prev["step"] + 1
                    and datetime.fromisoformat(stamp)
                    - datetime.fromisoformat(prev["time"])
                    == timedelta(minutes=15)
                    and item["current"] == prev["after"],
                    "trace gap",
                )
            row = exp.decide(t, stamp, item["current"])
            if row:
                exp.log.commit(dict(row, accepted=None, exact=None, after=None))
            exp.remember(item)
            prev = item
    require(prev is not None, "empty trace")


def simulate(exp):
    import gymnasium as gym
    import sinergym
    import numpy as np

    c = exp.c
    start = datetime.fromisoformat(c.start)
    end = datetime.fromisoformat(c.end)
    period = tuple(v for d in (start, end) for v in (d.day, d.month, d.year))
    env = gym.make(
        c.env,
        env_name=exp.log.name,
        weather_files=[c.weather],
        building_config=dict(timesteps_per_hour=4, runperiod=period),
    )
    try:
        names = list(env.get_wrapper_attr("observation_variables"))
        require(
            set(keys(c.pmv)) <= set(names),
            "missing observations: " + str(set(keys(c.pmv)) - set(names)),
        )
        act = list(env.get_wrapper_attr("action_variables"))
        require(
            act
            == [
                f"{mode}_Setpoint_RL_space{i}"
                for i in range(1, 6)
                for mode in ("Heating", "Cooling")
            ],
            "unexpected actuator order: " + str(act),
        )
        vec, info = env.reset(seed=c.seed)
        require(
            Path(env.get_wrapper_attr("weather_path")).name == c.weather,
            "weather mismatch",
        )
        require(info["timestep"] == 0, "unexpected initial step")

        def read(v):
            require(len(v) == len(names), "observation size mismatch")
            return observe(dict(zip(names, v)), c.pmv)

        # Sinergym may return its first observation at the end of interval one.
        # Use the reported clock and verify each completed interval.
        elapsed = float(info["time_elapsed(hours)"])
        require(0 <= elapsed <= 0.25001, "unexpected initial simulator clock")
        origin = start + timedelta(seconds=round(elapsed * 3600))
        obs = read(vec)
        # At reset EnergyPlus may already have consumed the first 15 minutes.
        # Only count intervals still controllable before the run-period boundary.
        require(abs(elapsed * 4 - round(elapsed * 4)) < 1e-5, "off-grid reset clock")
        intervals = c.steps - round(elapsed * 4)
        exp.log.expected = intervals
        for t in range(intervals):
            moment = origin + timedelta(minutes=15 * t)
            # Some EnergyPlus callbacks label an exact hour by its starting hour.
            earlier = moment - timedelta(seconds=1)
            clocks = {(moment.month, moment.day, moment.hour)}
            if moment.minute == 0:
                clocks.add((earlier.month, earlier.day, earlier.hour))
            require(
                (info["month"], info["day"], info["hour"]) in clocks,
                "simulator date/time mismatch",
            )
            stamp = moment.isoformat()
            row = exp.decide(t, stamp, obs)
            validate_command(row["submitted"])
            command = np.array(
                [x for z in ZONES for x in row["submitted"][z]], dtype=np.float32
            )
            require(env.action_space.contains(command), "simulator bounds mismatch")
            vec, reward, done, truncated, info = env.step(command)
            require(
                not truncated and info["timestep"] == t + 1,
                "unconfirmed or truncated transition",
            )
            actual_elapsed = float(info["time_elapsed(hours)"])
            expected_elapsed = elapsed + (t + 1) / 4
            clock_delta = actual_elapsed - expected_elapsed
            if abs(clock_delta) >= 1e-5:
                print(
                    "[TIME WARNING] "
                    f"step={t} expected_elapsed_hours={expected_elapsed:.8f} "
                    f"actual_elapsed_hours={actual_elapsed:.8f} "
                    f"delta_hours={clock_delta:+.8f}; continuing."
                )
            accepted = pairs(info.get("action"))
            obs = read(vec)
            for z, decision in row["zone_decisions"].items():
                decision["accepted"] = accepted.get(z) if accepted else None
            row.update(
                accepted=accepted,
                exact=(
                    same(row["proposal"], accepted) if row["source"] == "llm" else False
                ),
                submission_match=same(row["submitted"], accepted),
                after=obs,
                setpoint_readback_match=(
                    same(accepted, {z: obs["zones"][z][-2:] for z in ZONES})
                    if all(None not in v[-2:] for v in obs["zones"].values())
                    else None
                ),
                reward=float(reward),
            )
            exp.log.commit(row)
            if c.verbose:
                for z, decision in row["zone_decisions"].items():
                    print(z, decision["source"].upper(), "submitted:", decision["submitted"],
                          "simulator reported:", decision["accepted"], flush=True)
            exp.remember(row)
            if done:
                require(t + 1 == intervals, "early termination")
                break
        if exp.runtime:
            exp.runtime.finalize_observation(
                intervals,
                refs(obs),
                (origin + timedelta(minutes=15 * intervals)).isoformat(),
            )
    finally:
        env.close()


def main(arm):
    c = Settings.read(arm)
    client = None
    if c.mode != "dry_run":
        import jsonschema
        from openai import OpenAI

        if os.getenv("USE_LLM_API", "1").lower() in ("0", "false", "no"):
            raise ValueError(
                "Live mode requires API access. Use dry_run for offline checks."
            )
        client = OpenAI(timeout=c.timeout, max_retries=0)
        client.models.retrieve(c.model)
    log = Journal(c)
    status = "incomplete"

    def interrupt(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    try:
        exp = Experiment(c, log, client)
        if c.mode == "simulation":
            simulate(exp)
        else:
            offline(exp)
        status = "complete"
    finally:
        log.save(status)


if __name__ == "__main__":
    main(ARM)
