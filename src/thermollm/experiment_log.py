"""Durable event log and small, replaceable summaries. No simulator dependency."""

import csv, hashlib, json, os, re, subprocess, time
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean
from .experiment_config import ZONES, ROOT
from .hypothesis_schema import digest


def write_json(path, value):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as f:
        json.dump(value, f, indent=2, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def pct(n, d):
    return 100 * n / d if d else None


def latency(values):
    if not values:
        return None, None
    v = sorted(values)
    x = (len(v) - 1) * 0.95
    i = int(x)
    return mean(v), v[i] + (x - i) * (v[min(i + 1, len(v) - 1)] - v[i])


def usage(rows, c):
    known = [r for r in rows if None not in (r["input"], r["output"])]
    a = sum(r["input"] for r in known)
    b = sum(r["output"] for r in known)
    avg, p95 = latency([r["seconds"] for r in rows])
    cost = (
        None
        if None in (c.input_price, c.output_price)
        else (a * c.input_price + b * c.output_price) / 1e6
    )
    return dict(
        calls=len(rows),
        api_failure_pct=pct(sum(not r["success"] for r in rows), len(rows)),
        mean_s=avg,
        p95_s=p95,
        cached_input_tokens=sum(r.get("cached", 0) for r in known),
        known_input_tokens=a,
        known_output_tokens=b,
        known_total_tokens=a + b,
        unknown_usage_calls=len(rows) - len(known),
        known_cost_usd=cost,
        cost_usd=cost if len(known) == len(rows) else None,
    )


def metrics(rows, c, calls):
    n = len(rows)
    avg, p95 = latency([r["decision_s"] for r in rows])
    # Each completed row represents one step and five zone decisions.
    counts = {z: sum(r["zone_decisions"][z]["source"] == "fallback" for r in rows) for z in ZONES}
    fallback_zones = sum(counts.values())
    affected = sum(r["source"] != "llm" for r in rows)
    mixed = sum(r["source"] == "mixed" for r in rows)
    full = sum(r["source"] == "fallback" for r in rows)
    result = dict(
        steps=n,
        decision_mean_s=avg,
        decision_p95_s=p95,
        deadline_miss_pct=pct(sum(r["decision_s"] > 900 for r in rows), n),
        fallback_pct=pct(affected, n),
        fallback_steps=affected,
        fallback_step_pct=pct(affected, n),
        mixed_steps=mixed,
        mixed_step_pct=pct(mixed, n),
        all_fallback_steps=full,
        all_fallback_step_pct=pct(full, n),
        zone_decisions=n * len(ZONES),
        fallback_zone_count=fallback_zones,
        fallback_zone_pct=pct(fallback_zones, n * len(ZONES)),
        llm_zone_count=n * len(ZONES) - fallback_zones,
        llm_zone_pct=pct(n * len(ZONES) - fallback_zones, n * len(ZONES)),
        invalid_output_pct=pct(
            sum(r["invalid"] for r in rows), sum(r["api_success"] for r in rows)
        ),
        flags=sum(len(r["flags"]) for r in rows),
    )
    for z, count in counts.items():
        result[z + "_fallback_count"] = count
        result[z + "_fallback_pct"] = pct(count, n)
    for stage in ["control", "hypothesis_generation", "diagnosis", "all"]:
        selected = [r for r in calls if stage == "all" or r["stage"] == stage]
        if selected or stage == "all":
            result.update({stage + "_" + k: v for k, v in usage(selected, c).items()})
    if c.mode != "simulation" or not n:
        return result
    energy = [r["after"]["system"][-1] for r in rows]
    ok = [r for r in rows if r["accepted"] is not None]
    def matched(r, z):
        accepted = r["accepted"]
        return (r["zone_decisions"][z]["source"] == "llm" and accepted is not None
                and all(abs(a-b) <= 1e-5 for a, b in zip(r["submitted"][z], accepted[z])))

    matched_zones = sum(matched(r, z) for r in rows for z in ZONES)
    result.update(
        llm_accepted_zone_count=matched_zones,
        llm_accepted_zone_pct=pct(matched_zones, n * len(ZONES)),
        llm_proposed_zone_match_pct=pct(matched_zones, result["llm_zone_count"]),
        llm_accepted_pct=pct(sum(r["exact"] is True for r in rows), n),
        unknown_action_steps=n - len(ok),
        readback_mismatches=sum(
            r.get("setpoint_readback_match") is False for r in rows
        ),
        accepted_llm_steps=sum(r["exact"] is True for r in rows),
        missing_energy_steps=energy.count(None),
        hvac_kwh=sum(energy) if None not in energy else None,
        peak_sampled_kw=max(energy) * 4 if None not in energy else None,
        api_usd_per_day=(
            result["all_cost_usd"] * 96 / n
            if result["all_cost_usd"] is not None
            else None
        ),
    )
    total = []
    for z in ZONES:
        values = [r["after"]["zones"][z] for r in rows]
        eligible = [v[3] for v in values if v[2] and v[3] is not None]
        total.extend(eligible)
        result[z + "_pmv_violation_pct"] = pct(
            sum(abs(x) > 0.5 for x in eligible), len(eligible)
        )
    result.update(
        valid_occupied_zone_steps=len(total),
        missing_comfort_samples=sum(
            v[2] is None or (v[2] > 0 and v[3] is None)
            for r in rows
            for v in r["after"]["zones"].values()
        ),
        pmv_violation_pct=pct(sum(abs(x) > 0.5 for x in total), len(total)),
        pmv_excess_hours=0.25 * sum(max(0, abs(x) - 0.5) for x in total),
    )
    changes = [
        abs(x - y)
        for a, b in zip(rows, rows[1:])
        if a["accepted"] and b["accepted"]
        for z in ZONES
        for x, y in zip(a["accepted"][z], b["accepted"][z])
    ]
    result["mean_abs_setpoint_change_C"] = mean(changes) if changes else None
    return result


class Journal:
    def __init__(self, c):
        self.c = c
        self.expected = c.steps if c.mode == "simulation" else None
        self.calls = []
        self.rows = []
        self.tracker = None
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        self.name = re.sub(
            "[^a-zA-Z0-9_.-]",
            "_",
            f"{c.arm}_{c.mode}_{c.start}_{c.end}_{Path(c.weather).stem[:32]}_{c.model}_{c.reasoning}_t{c.temperature}_p{c.horizon}_h{c.history}_i{int(c.impact)}_{ts}",
        )
        self.path = Path(c.output) / c.arm / self.name
        self.path.mkdir(parents=True)
        print("Run", self.path, flush=True)
        try:
            sha = subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                cwd=ROOT,
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            sha = None
        files = list(Path(__file__).parent.glob("*.md")) + list(
            Path(__file__).parent.glob("*.py")
        )
        if c.arm in ("E2", "E4", "E5"):
            files.append(Path(c.kg))
        write_json(
            self.path / "config.json",
            dict(
                settings=vars(c),
                git=sha,
                sha256={
                    p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files
                },
            ),
        )
        self.save("running")
        if c.mlflow:
            try:
                import mlflow

                mlflow.set_experiment(os.getenv("MLFLOW_EXPERIMENT_NAME", "ThermoLLM"))
                mlflow.start_run(run_name=self.name)
                self.tracker = mlflow
                mlflow.log_params(vars(c))
            except Exception as e:
                print("MLflow setup failed", type(e).__name__, flush=True)

    def append(self, name, row):
        with (self.path / name).open("a") as f:
            f.write(json.dumps(row, allow_nan=False) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def save(self, status):
        report = dict(
            arm=self.c.arm,
            mode=self.c.mode,
            status=status,
            expected=self.expected,
            **metrics(self.rows, self.c, self.calls),
        )
        write_json(self.path / "performance_metrics.json", report)
        if self.tracker:
            try:
                self.tracker.log_metrics(
                    {k: v for k, v in report.items() if isinstance(v, (int, float))},
                    step=len(self.rows),
                )
                if status != "running":
                    self.tracker.log_artifacts(str(self.path))
            except Exception as e:
                print("MLflow error", type(e).__name__, flush=True)
            finally:
                if status != "running":
                    try:
                        self.tracker.end_run(
                            status="FINISHED" if status == "complete" else "FAILED"
                        )
                    except Exception:
                        pass

    def commit(self, row):
        from .experiment_control import setpoint_changes

        for z, decision in row["zone_decisions"].items():
            accepted = row["accepted"].get(z) if row["accepted"] else None
            decision["accepted"] = accepted
            decision["accepted_changes"] = (
                setpoint_changes(row["current"]["zones"][z][-2:], accepted)
                if accepted is not None else None
            )
        if self.c.mode == "simulation":
            self.append("transitions.jsonl", row)
        self.rows.append(row)
        if row["after"] is not None:
            from .experiment_control import GLOBAL, LOCAL

            # Save each boundary once, including the initial observation.
            with (self.path / "observations.csv").open("a") as f:
                writer = csv.writer(f)
                if not f.tell():
                    writer.writerow(
                        ["step", *GLOBAL, *[f"{z}_{k}" for z in ZONES for k in LOCAL]]
                    )
                    writer.writerow(
                        [
                            row["step"],
                            *row["current"]["system"],
                            *[x for z in ZONES for x in row["current"]["zones"][z]],
                        ]
                    )
                writer.writerow(
                    [
                        row["step"] + 1,
                        *row["after"]["system"],
                        *[x for z in ZONES for x in row["after"]["zones"][z]],
                    ]
                )
                f.flush()
                os.fsync(f.fileno())
        flat = {
            k: json.dumps(v) if isinstance(v, (dict, list)) else v
            for k, v in row.items()
            if k not in ("current", "after")
        }
        with (self.path / "step_log.csv").open("a") as f:
            writer = csv.DictWriter(f, fieldnames=flat)
            if f.tell() == 0:
                writer.writeheader()
            writer.writerow(flat)
            f.flush()
            os.fsync(f.fileno())
        self.save("running")

    def request(self, client, stage, step, messages, fmt):
        """Persist the request before network I/O and the reply before parsing."""
        c = self.c
        params = dict(
            model=c.model,
            messages=messages,
            response_format=fmt,
            max_completion_tokens=c.tokens,
        )
        if c.temperature is not None:
            params["temperature"] = c.temperature
        if c.reasoning:
            params["reasoning_effort"] = c.reasoning
        event = dict(step=step, stage=stage, request=params, prompt_hash=digest(params))
        filename = (
            "llm_prompt_io.jsonl" if stage == "control" else "auxiliary_llm_io.jsonl"
        )
        self.append(filename, event)
        if c.verbose:
            print(json.dumps(event), flush=True)
        if len(json.dumps([messages, fmt], separators=(",", ":")).encode()) > c.budget:
            raise ValueError("input budget exceeded")
        if c.mode == "dry_run":
            return None
        t = time.perf_counter()
        row = dict(stage=stage, step=step, input=None, output=None, success=False)
        raw = None
        try:
            response = client.chat.completions.create(**params)
            choice = response.choices[0]
            raw = choice.message.content or ""
            row.update(
                success=True,
                model=response.model,
                id=response.id,
                finish=choice.finish_reason,
                cached=getattr(
                    getattr(response.usage, "prompt_tokens_details", None),
                    "cached_tokens",
                    0,
                )
                or 0,
                input=getattr(response.usage, "prompt_tokens", None),
                output=getattr(response.usage, "completion_tokens", None),
            )
            return raw, choice.finish_reason
        except Exception as exc:
            row["error"] = type(exc).__name__
            raise
        finally:
            row["seconds"] = time.perf_counter() - t
            self.calls.append(row)
            self.append(filename, dict(**row, raw_response=raw))
            if c.verbose:
                print(row, raw, flush=True)
