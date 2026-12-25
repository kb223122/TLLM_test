import json, tempfile, unittest
from types import SimpleNamespace as NS
from pathlib import Path
from unittest.mock import patch
from src.thermollm.experiment import Experiment, offline, pairs, same
from src.thermollm.experiment_config import Settings, ZONES
from src.thermollm.experiment_control import parse, contradictions, observe, keys, POWER
from src.thermollm.experiment_log import Journal, metrics


def output(n=1, impact=False):
    actions = {z: [12, 26] for z in ZONES}
    d = dict(
        actions=actions,
        justification={z: "Raise CSP to save energy" for z in ZONES},
        coordination="Joint response",
    )
    if n > 1:
        d["plan"] = {z: [actions[z]] * n for z in ZONES}
    if impact:
        d.update(
            selected={z: "A" for z in ZONES},
            candidates={
                z: [
                    dict(
                        id=i,
                        action=[12, k],
                        thermal_response="cool",
                        comfort_risk="low",
                        relative_energy="higher",
                        interaction="unknown",
                        uncertainty="high",
                    )
                    for i, k in zip("ABC", [26, 27, 28])
                ]
                for z in ZONES
            },
        )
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
            choices=[NS(message=NS(content=json.dumps(d)), finish_reason="stop")],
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
            prompts.append(data)
        self.assertTrue(all(x["current"] == prompts[0]["current"] for x in prompts))
        self.assertEqual(prompts[1]["physical_context"], prompts[4]["physical_context"])

    def test_all_horizons(self):
        for n in (1, 2, 4, 5, 7):
            for impact in (True, False):
                c = Settings("E1", impact=impact, horizon=n)
                d = output(n, impact)
                parse(json.dumps(d), c)
                d["actions"][ZONES[0]] = [23.25, 23.25]
                with self.assertRaises(ValueError):
                    parse(json.dumps(d), c)

    def test_feedback_and_metrics(self):
        exp = self.make("E3", history=1, llm_feedback=True, fallback_feedback=True)
        for i, response in enumerate((output(), {}, TimeoutError())):
            exp.client.reply = response
            row = exp.decide(i, f"1991-06-01T10:{15*i:02d}:00", self.obs)
            row.update(accepted=pairs([12, 27] * 5), exact=False, after=self.obs)
            exp.log.commit(row)
            exp.remember(row)
            self.assertEqual(row["source"], "fallback" if i else "llm")
            self.assertEqual(bool(row["flags"]), i == 0)
            self.assertEqual(exp.previous["source"], row["source"])
            self.assertEqual(len(exp.past), 1)
        m = metrics(exp.log.rows, exp.c, exp.log.calls)
        self.assertEqual(m["llm_accepted_pct"], 0)
        self.assertEqual(m["hvac_kwh"], 3)
        self.assertEqual(m["all_unknown_usage_calls"], 1)
        self.assertEqual(m["all_known_total_tokens"], 18)
        self.assertIsNone(m["all_cost_usd"])
        self.assertFalse(same(output()["actions"], row["accepted"]))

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
