"""Collect complete matched simulations. Run from the repository root."""

import csv, json, sys
from pathlib import Path


def compare(root):
    rows = []
    for p in sorted(root.glob("E*/*/performance_metrics.json")):
        report = json.loads(p.read_text())
        if (
            report["mode"] != "simulation"
            or report["status"] != "complete"
            or report["steps"] != report["expected"]
        ):
            continue
        config = json.loads(p.with_name("config.json").read_text())
        settings = config["settings"]
        rows.append(
            dict(
                run=p.parent.name,
                git=config["git"],
                **{
                    k: settings[k]
                    for k in (
                        "weather",
                        "env",
                        "start",
                        "end",
                        "seed",
                        "model",
                        "temperature",
                        "reasoning",
                        "pmv",
                        "impact",
                        "horizon",
                        "history",
                        "llm_feedback",
                        "fallback_feedback",
                        "budget",
                        "tokens",
                    )
                },
                **report
            )
        )
    if not rows:
        raise ValueError("No complete simulation runs")
    with (root / "comparison.csv").open("w") as f:
        w = csv.DictWriter(
            f, fieldnames=list(dict.fromkeys(k for row in rows for k in row))
        )
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    compare(Path(sys.argv[1] if len(sys.argv) > 1 else "runs"))
