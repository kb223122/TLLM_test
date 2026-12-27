import json, tempfile, unittest
from jsonschema import Draft202012Validator
from types import SimpleNamespace as NS
from pathlib import Path
from unittest.mock import patch
from src.thermollm.experiment import Experiment, offline, pairs, same
from src.thermollm.experiment_config import Settings, ZONES
from src.thermollm.experiment_control import parse, observe, keys, POWER, schema, setpoint_changes
from src.thermollm.experiment_log import Journal, metrics


def output(n=1, impact=False):
    def pair(cooling):
        return {"heating": 12, "cooling": cooling}

    d = dict(zone_assessments={z: "Warm and occupied, avoid excess cooling." for z in ZONES})
    if impact:
        d["candidates"] = {
            z: [
                dict(id=i, action=pair(k), thermal_response="cool", comfort_risk="low",
                     relative_energy="higher", interaction="unknown", uncertainty="high")
                for i, k in zip("ABC", [26, 27, 28])
            ]
            for z in ZONES
        }
    d["coordination"] = "Joint response"
    if impact:
        d["selected"] = {z: "A" for z in ZONES}
        if n > 1:
            d["future_plan"] = {z: [pair(27) for _ in range(n - 1)] for z in ZONES}
    elif n > 1:
        d["plan"] = {z: [pair(26)] + [pair(27) for _ in range(n - 1)] for z in ZONES}
    else:
        d["actions"] = {z: pair(26) for z in ZONES}
    return d


class Client:
    def __init__(self):
        self.chat = NS(completions=self)
        self.reply = output()

    def create(self, **kwargs):
        d = (
            self.reply
            if kwargs["response_format"]["type"] == "json_schema"
            else {"hypotheses": []}
        )
        if isinstance(d, Exception):
            raise d
        return NS(
            model="mock",
            id="id",
            usage=NS(prompt_tokens=5, completion_tokens=4),
            choices=[NS(message=NS(content=d if isinstance(d, str) else json.dumps(d)), finish_reason="stop")],
        )


class TestExperiments(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        raw = {k: 1 for k in keys("custom")}
        raw[POWER] = 4000
        for i in range(1, 6):
            raw[f"clg_setpoint_space{i}"] = 30
        self.obs = observe(raw, "custom")

    def make(self, arm, **opts):
        c = Settings(arm, output=self.tmp.name, verbose=False, **opts)
        return Experiment(c, Journal(c), Client() if c.mode != "dry_run" else None)

    def test_isolation(self):
        prompts = []
        for i in range(1, 6):
            exp = self.make(f"E{i}", mode="dry_run")
            offline(exp)
            request = json.loads((exp.log.path / "llm_prompt_io.jsonl").read_text())[
                "request"
            ]
            data = json.loads(request["messages"][1]["content"])
            self.assertEqual("physical_context" in data, i in (2, 4, 5))
            self.assertEqual("history" in data, i >= 3)
            self.assertEqual("zone_evidence" in data, i == 5)
            if i in (2, 4, 5):
                physical = data["physical_context"]
                self.assertTrue(physical["baseline_envelope"])
                audit = json.loads((exp.log.path / "retrieval.jsonl").read_text())
                self.assertLessEqual(audit["context_bytes"], 80000)
                self.assertLessEqual(audit["baseline_context_bytes"], audit["context_bytes"])
                self.assertEqual(len(physical["paths"]), len(audit["selected_paths"]))
                for path, recorded in zip(physical["paths"], audit["selected_paths"]):
                    self.assertNotIn("priority", path)
                    self.assertNotIn("reasons", path)
                    self.assertEqual(path, {k: v for k, v in recorded.items() if k not in ("priority", "reasons")})
                    self.assertIn("priority", recorded)
                    self.assertIn("reasons", recorded)
                instruction = "The physical context contains baseline building facts and a subset of pathway details selected from the building knowledge graph using current observations."
                self.assertIn(instruction, request["messages"][0]["content"])
            else:
                self.assertFalse((exp.log.path / "retrieval.jsonl").exists())
                self.assertNotIn("The physical context contains baseline building facts", request["messages"][0]["content"])
            prompts.append(data)
        self.assertTrue(all(x["current"] == prompts[0]["current"] for x in prompts))
        self.assertEqual(prompts[1]["physical_context"], prompts[3]["physical_context"])
        self.assertEqual(prompts[1]["physical_context"], prompts[4]["physical_context"])

    def test_four_response_layouts_for_all_arms(self):
        layouts = {
            (False, 1): ["zone_assessments", "coordination", "actions"],
            (True, 1): ["zone_assessments", "candidates", "coordination", "selected"],
            (False, 5): ["zone_assessments", "coordination", "plan"],
            (True, 5): ["zone_assessments", "candidates", "coordination", "selected", "future_plan"],
        }
        for (impact, n), fields in layouts.items():
            for arm in ("E1", "E2", "E3", "E4", "E5"):
                with self.subTest(arm=arm, impact=impact, horizon=n):
                    exp = self.make(arm, impact=impact, horizon=n, llm_feedback=True)
                    d = output(n, impact)
                    if impact:
                        d["selected"][ZONES[1]] = "C"
                        d["candidates"][ZONES[1]].reverse()  # IDs, not array indices
                    exp.client.reply = d
                    row = exp.decide(0, "1991-06-01T10:00:00", self.obs)
                    self.assertEqual(row["source"], "llm", row["reason"])
                    self.assertEqual(sum(r["stage"] == "control" for r in exp.log.calls), 1)
                    lines = (exp.log.path / "llm_prompt_io.jsonl").read_text().splitlines()
                    req = json.loads(lines[0])["request"]
                    contract = req["response_format"]["json_schema"]
                    self.assertIs(contract["strict"], True)
                    self.assertEqual(list(contract["schema"]["properties"]), fields)
                    self.assertEqual(contract["schema"]["required"], fields)
                    Draft202012Validator(contract["schema"]).validate(d)
                    system = req["messages"][0]["content"]
                    self.assertEqual([line.split(":")[0] for line in system.splitlines()[-len(fields):]], fields)
                    self.assertNotIn("justification", system.lower())
                    self.assertEqual("candidate" in system.lower(), impact)
                    # E5 also has unrelated provisionally_supported registry statuses.
                    self.assertEqual("provisional" in system.lower().replace(".", " ").split(), n > 1)
                    self.assertEqual(row["proposal"][ZONES[1]], [12, 28 if impact else 26])
                    self.assertEqual(row["submitted"], row["proposal"])
                    self.assertEqual(row["selected"], d.get("selected"))
                    self.assertEqual(row["justification"], d["zone_assessments"])
                    self.assertEqual(row["coordination"], d["coordination"])
                    if n > 1:
                        for z in ZONES:
                            self.assertEqual(row["plan"][z], [row["submitted"][z]] + [[12, 27]] * (n - 1))
                    else:
                        self.assertIsNone(row["plan"])
                    row.update(accepted=row["submitted"], after=self.obs, exact=True)
                    exp.remember(row)
                    fb = exp.previous["zones"][ZONES[0]]
                    self.assertEqual(fb["assessment"], d["zone_assessments"][ZONES[0]])
                    self.assertNotIn("plan", fb)

    def test_all_horizons(self):
        z = ZONES[0]
        for n in (1, 2, 4, 5, 7):
            for impact in (True, False):
                c = Settings("E1", impact=impact, horizon=n)
                d = output(n, impact)
                Draft202012Validator(schema(c)).validate(d)
                self.assertEqual(set(parse(json.dumps(d), c)["actions"]), set(ZONES))
                current = (d["candidates"][z][0]["action"] if impact else
                           d["plan"][z][0] if n > 1 else d["actions"][z])
                current.update(heating=23.25, cooling=23.25)
                for arm in ("E1", "E2", "E3", "E4", "E5"):
                    parsed = parse(json.dumps(d), Settings(arm, horizon=n, impact=impact))
                    self.assertEqual(set(parsed["errors"]), {z})
                    self.assertEqual(parsed["proposal"][z], [23.25, 23.25])

    def test_bad_zone_fields_do_not_hide_other_zones(self):
        z = ZONES[1]
        for impact, n in ((False, 5), (True, 1), (True, 5)):
            c = Settings("E1", impact=impact, horizon=n)
            for key in set(output(n, impact)) - {"coordination"}:
                for bad in (None, "", [], {"invalid": 3}):
                    d = output(n, impact)
                    d[key][z] = bad
                    result = parse(json.dumps(d), c)
                    self.assertEqual(set(result["errors"]), {z})
                    self.assertEqual(set(result["actions"]), set(ZONES) - {z})
            if n > 1:
                d = output(n, impact)
                d["future_plan" if impact else "plan"][z].pop()
                self.assertEqual(set(parse(json.dumps(d), c)["errors"]), {z})
            if impact:
                for field, value in (("id", "A"), ("action", {"heating":12, "cooling":26}),
                                     ("comfort_risk", "   ")):
                    d = output(n, impact)
                    d["candidates"][z][-1][field] = value
                    result = parse(json.dumps(d), c)
                    self.assertEqual(set(result["errors"]), {z})
                    if field == "id":
                        self.assertIsNone(result["proposal"][z])

    def test_direction_reporting(self):
        self.assertEqual(setpoint_changes([12, 30], [13, 26]), {
            "heating": {"delta_C": 1, "direction": "increased"},
            "cooling": {"delta_C": -4, "direction": "decreased"},
        })
        changes = setpoint_changes([None, 26.000001], [12, 26])
        self.assertIsNone(changes["heating"])
        self.assertEqual(changes["cooling"]["direction"], "unchanged")

    def test_feedback_and_metrics(self):
        exp = self.make("E3", history=1, llm_feedback=True, fallback_feedback=True)
        conflicting = output()
        conflicting["zone_assessments"][ZONES[0]] = "Raise CSP to save energy"
        for i, response in enumerate((conflicting, {}, TimeoutError())):
            exp.client.reply = response
            row = exp.decide(i, f"1991-06-01T10:{15*i:02d}:00", self.obs)
            row.update(accepted=pairs([12, 27] * 5), exact=False, after=self.obs)
            exp.log.commit(row)
            exp.remember(row)
            self.assertEqual(row["source"], "fallback" if i else "llm")
            self.assertEqual(bool(row["flags"]), i == 0)
            self.assertTrue(all(v["source"] == row["source"] for v in exp.previous["zones"].values()))
            self.assertEqual(len(exp.past), 1)
        m = metrics(exp.log.rows, exp.c, exp.log.calls)
        self.assertEqual(m["llm_accepted_pct"], 0)
        self.assertEqual(m["hvac_kwh"], 3)
        self.assertEqual(m["all_unknown_usage_calls"], 1)
        self.assertEqual(m["all_known_total_tokens"], 18)
        self.assertIsNone(m["all_cost_usd"])
        self.assertFalse(same(parse(json.dumps(output()), exp.c)["actions"], row["accepted"]))

    def test_zone_fallback_and_feedback(self):
        for impact, horizon in ((False, 1), (False, 5), (True, 1), (True, 5)):
            for failure in ("gap", "bounds", "missing_assessment", "bad_plan", "bad_candidate", "bad_selection"):
                if failure == "bad_plan" and horizon == 1:
                    continue
                if failure in ("bad_candidate", "bad_selection") and not impact:
                    continue
                exp = self.make("E1", impact=impact, horizon=horizon,
                                llm_feedback=True, fallback_feedback=False)
                d = output(horizon, impact)
                z = ZONES[1]
                current = (d["candidates"][z][0]["action"] if impact else
                           d["plan"][z][0] if horizon > 1 else d["actions"][z])
                if failure == "gap":
                    current.update(heating=23.25, cooling=23.25)
                elif failure == "bounds":
                    current["heating"] = 24
                elif failure == "missing_assessment":
                    del d["zone_assessments"][z]
                elif failure == "bad_plan":
                    d["future_plan" if impact else "plan"][z][-1] = {"heating": 23.25, "cooling": 23.25}
                elif failure == "bad_candidate":
                    d["candidates"][z][-1]["action"]["cooling"] = 23
                else:
                    d["selected"][z] = "D"
                exp.client.reply = d
                row = exp.decide(0, "1991-06-01T10:00:00", self.obs)
                self.assertEqual(row["source"], "mixed")
                self.assertEqual(row["zone_decisions"][z]["source"], "fallback")
                self.assertTrue(row["zone_decisions"][z]["reason"])
                self.assertTrue(all(row["submitted"][x] == [12, 26] for x in ZONES if x != z))
                row.update(accepted=row["submitted"], exact=False, after=self.obs)
                exp.log.commit(row)
                exp.remember(row)
                self.assertEqual(set(exp.previous["zones"]), set(ZONES) - {z})
                m = metrics(exp.log.rows, exp.c, exp.log.calls)
                self.assertEqual(m["fallback_zone_count"], 1)
                self.assertEqual(m["fallback_zone_pct"], 20)
                self.assertEqual(m["fallback_step_pct"], 100)
                self.assertEqual(m["mixed_steps"], 1)
                self.assertEqual(m["all_fallback_steps"], 0)
                self.assertEqual(m["llm_accepted_zone_count"], 4)
                self.assertEqual(m[z + "_fallback_count"], 1)
                self.assertEqual(row["zone_decisions"][z]["accepted"], row["submitted"][z])

    def test_whole_reply_failures_and_valid_reply(self):
        exp = self.make("E1", fallback_feedback=True)
        for reply, expected in ((output(), "llm"), ("not JSON", "fallback"), (TimeoutError(), "fallback")):
            exp.client.reply = reply
            row = exp.decide(0, "1991-06-01T10:00:00", self.obs)
            self.assertEqual(row["source"], expected)
            self.assertTrue(all(x["source"] == expected for x in row["zone_decisions"].values()))
            row.update(accepted=row["submitted"], exact=expected == "llm", after=self.obs)
            exp.log.commit(row)
            exp.remember(row)
            self.assertEqual(bool(exp.previous), expected == "fallback")
        m = metrics(exp.log.rows, exp.c, exp.log.calls)
        self.assertEqual(m["fallback_zone_count"], 10)
        self.assertEqual(m["all_fallback_steps"], 2)
        self.assertEqual(m["mixed_steps"], 0)

    def test_e5_live_mock(self):
        exp = self.make("E5")
        row = exp.decide(0, "1991-06-01T10:00:00", self.obs)
        self.assertEqual(row["source"], "llm", row["reason"])
        self.assertEqual(
            [r["stage"] for r in exp.log.calls], ["hypothesis_generation", "control"]
        )
        row.update(accepted=row["submitted"], after=self.obs, exact=True)
        exp.remember(row)
        self.assertIsNone(exp.previous)
        self.assertEqual(
            exp.decide(1, "1991-06-01T10:15:00", self.obs)["source"], "llm"
        )

    def test_settings(self):
        with patch.dict(
            "os.environ",
            {
                "THERMOLLM_PLAN_HORIZON": "6",
                "THERMOLLM_HISTORY_STEPS": "3",
                "THERMOLLM_ACTION_IMPACT": "1",
            },
            clear=True,
        ):
            c = Settings.read("E4")
            self.assertEqual((c.horizon, c.history, c.impact), (6, 3, True))

    def test_mixed_simulator_command(self):
        from src.thermollm.experiment import simulate
        import numpy as np

        exp = self.make("E1", end="1991-06-01", fallback_feedback=True)
        del exp.client.reply["zone_assessments"][ZONES[1]]

        class Env:
            observation_variables = keys("custom")
            action_variables = [
                f"{m}_Setpoint_RL_space{i}"
                for i in range(1, 6)
                for m in ("Heating", "Cooling")
            ]
            weather_path = exp.c.weather
            action_space = NS(contains=lambda a: a.shape == (10,))

            def get_wrapper_attr(self, key):
                return getattr(self, key)

            def reset(self, seed):
                self.t = 0
                return np.ones(len(self.observation_variables)), self.info()

            def info(self):
                return {"time_elapsed(hours)": (self.t + 1) / 4, "timestep": self.t,
                        "month": 6, "day": 1, "hour": 0}

            def step(self, a):
                if self.t == 1:
                    raise KeyboardInterrupt
                self.t += 1
                # Occupied warm readings trigger the deterministic fallback for Z2.
                expected = [12, 26, 12, 23.25, 12, 26, 12, 26, 12, 26]
                assert list(a) == expected, list(a)
                report = expected.copy()
                report[3] = 24
                return np.ones(len(self.observation_variables)), 0, False, False, dict(self.info(), action=report)

            def close(self):
                pass

        with patch.dict("sys.modules", {"gymnasium": NS(make=lambda *a, **k: Env()), "sinergym": NS()}):
            with self.assertRaises(KeyboardInterrupt):
                simulate(exp)
        row = json.loads((exp.log.path / "transitions.jsonl").read_text())
        self.assertEqual(row["source"], "mixed")
        self.assertEqual(row["zone_decisions"][ZONES[1]]["accepted"], [12, 24])
        self.assertEqual(row["zone_decisions"][ZONES[1]]["submitted"], [12, 23.25])
        decision = row["zone_decisions"][ZONES[1]]
        self.assertEqual(decision["submitted_changes"]["cooling"]["delta_C"], 22.25)
        self.assertEqual(decision["accepted_changes"]["cooling"]["delta_C"], 23)
        self.assertEqual(set(exp.previous["zones"]), {ZONES[1]})
        m = json.loads((exp.log.path / "performance_metrics.json").read_text())
        self.assertEqual(m["llm_accepted_zone_count"], 4)
        self.assertEqual(m["fallback_steps"], 1)

    def test_simulated_clock_replay_and_interruption(self):
        from src.thermollm.experiment import simulate
        import numpy as np

        for arm in ("E1", "E2", "E3", "E4", "E5"):
            exp = self.make(arm, end="1991-06-01")

            class Env:
                observation_variables = keys("custom")
                action_variables = [
                    f"{m}_Setpoint_RL_space{i}"
                    for i in range(1, 6)
                    for m in ("Heating", "Cooling")
                ]
                weather_path = exp.c.weather
                action_space = NS(contains=lambda a: a.shape == (10,))

                def get_wrapper_attr(self, key):
                    return getattr(self, key)

                def reset(self, seed):
                    self.t = 0
                    return np.ones(len(self.observation_variables)), self.info()

                def info(self):
                    return {
                        "time_elapsed(hours)": (self.t + 1) / 4,
                        "timestep": self.t,
                        "month": 6,
                        "day": 1,
                        "hour": 0,
                    }

                def step(self, a):
                    if self.t == 1:
                        raise KeyboardInterrupt
                    self.t += 1
                    assert list(a) == [12, 26] * 5
                    return (
                        np.ones(len(self.observation_variables)),
                        0,
                        False,
                        False,
                        dict(self.info(), action=[12, 27] * 5),
                    )

                def close(self):
                    self.closed = True

            env = Env()
            with patch.dict(
                "sys.modules",
                {"gymnasium": NS(make=lambda *a, **k: env), "sinergym": NS()},
            ):
                with self.assertRaises(KeyboardInterrupt):
                    simulate(exp)
            self.assertTrue(env.closed)
            root = exp.log.path
            self.assertEqual(
                json.loads((root / "performance_metrics.json").read_text())["steps"], 1
            )
            record = json.loads((root / "transitions.jsonl").read_text())
            self.assertFalse(record["exact"])
            self.assertEqual(record["time"], "1991-06-01T00:15:00")
            replay = self.make(
                arm, mode="replay", trace=str(root / "transitions.jsonl")
            )
            offline(replay)
            self.assertIsNone(replay.log.rows[0]["accepted"])
            self.assertNotIn(
                "hvac_kwh",
                json.loads((replay.log.path / "performance_metrics.json").read_text()),
            )
