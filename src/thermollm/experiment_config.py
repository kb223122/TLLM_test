"""Single configuration surface for the five matched experiments."""

from dataclasses import dataclass
from datetime import date
import math, os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ZONES = [f"SPACE{i}-1" for i in range(1, 6)]
KG = (
    ROOT
    / "environment/sinergym-source/sinergym/data/buildings/5ZoneAutoDXVAVnw_physics.ttl"
)


def flag(key, default="0"):
    value = os.getenv(key, default).lower()
    if value not in ("0", "1", "true", "false", "yes", "no"):
        raise ValueError(key)
    return value in ("1", "true", "yes")


@dataclass(frozen=True)
class Settings:
    arm: str
    mode: str = "simulation"
    model: str = "gpt-6-luna"
    reasoning: str = "none"
    temperature: float | None = 0.0
    horizon: int = 1
    history: int = 10
    impact: bool = False
    llm_feedback: bool = False
    fallback_feedback: bool = False
    start: str = "1991-06-01"
    end: str = "1991-06-07"
    weather: str = "USA_AZ_Davis-Monthan.AFB.722745_TMY3.epw"
    env: str = "Eplus-5zone-zonal-arizona-continuous-v1"
    pmv: str = "custom"
    seed: int = 0
    budget: int = 240000
    tokens: int = 9000
    timeout: float = 120
    kg: str = str(KG)
    output: str = "runs"
    trace: str = ""
    mlflow: bool = False
    verbose: bool = True
    input_price: float | None = None
    output_price: float | None = None

    @property
    def steps(self):
        return (
            (date.fromisoformat(self.end) - date.fromisoformat(self.start)).days + 1
        ) * 96

    def __post_init__(self):
        if self.arm not in ("E1", "E2", "E3", "E4", "E5") or self.mode not in (
            "simulation",
            "replay",
            "dry_run",
        ):
            raise ValueError("invalid arm/mode")
        if min(
            self.horizon,
            self.history,
            self.tokens,
            self.budget,
            self.steps,
            self.timeout,
        ) <= 0 or not math.isfinite(self.timeout):
            raise ValueError("invalid horizon, history, budget, timeout or period")
        if (
            self.pmv not in ("custom", "energyplus")
            or not self.model.strip()
            or Path(self.weather).name != self.weather
        ):
            raise ValueError("invalid PMV, model or EPW filename")
        if self.temperature is not None and not 0 <= self.temperature <= 2:
            raise ValueError("temperature")
        if any(
            x is not None and (not math.isfinite(x) or x < 0)
            for x in (self.input_price, self.output_price)
        ):
            raise ValueError("price")
        if self.mode == "replay" and not self.trace:
            raise ValueError("replay requires THERMOLLM_TRACE")
        if self.arm in ("E2", "E4", "E5") and not Path(self.kg).is_file():
            raise FileNotFoundError(self.kg)

    @classmethod
    def read(cls, arm):
        defaults = cls(arm, kg=os.getenv("THERMOLLM_PHYSICS_KG", str(KG)))
        aliases = dict(
            mode="THERMOLLM_EXECUTION_MODE",
            model="AGENT_OPENAI_MODEL",
            temperature="AGENT_TEMPERATURE",
            reasoning="AGENT_REASONING_EFFORT",
            tokens="AGENT_MAX_TOKENS",
            history="THERMOLLM_HISTORY_STEPS",
            impact="THERMOLLM_ACTION_IMPACT",
            horizon="THERMOLLM_PLAN_HORIZON",
            budget="THERMOLLM_CONTROL_CONTEXT_BYTES",
            kg="THERMOLLM_PHYSICS_KG",
            pmv="PMV_SOURCE",
            mlflow="MLFLOW_ENABLED",
            input_price="OPENAI_INPUT_PRICE_PER_1M",
            output_price="OPENAI_OUTPUT_PRICE_PER_1M",
        )
        data = dict(vars(defaults))
        if flag("THERMOLLM_FIVE_STEP_PLAN"):
            data["horizon"] = 5
        for k, v in data.items():
            key = aliases.get(k, "THERMOLLM_" + k.upper())
            if k == "arm" or key not in os.environ:
                continue
            raw = os.environ[key]
            if k in ("temperature", "input_price", "output_price"):
                data[k] = float(raw) if raw else None
            elif k == "timeout":
                data[k] = float(raw)
            else:
                data[k] = flag(key) if isinstance(v, bool) else type(v)(raw)
        if data["model"] == "gpt-6-luna":
            if data["input_price"] is None:
                data["input_price"] = 0.10
            if data["output_price"] is None:
                data["output_price"] = 0.50
        return cls(**data)
