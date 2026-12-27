# ThermoLLM

## Matched E1–E5 experiments

See [EXPERIMENTS.md](EXPERIMENTS.md) for current launchers, configuration, prompt contracts, metrics and recovery. The E5 launcher now uses the matched experiment runner. Older sections describe the original pipeline and legacy launch settings. Start offline with `THERMOLLM_EXECUTION_MODE=dry_run python src/thermollm/controller_revised.py`.

Each E1–E5 control request assesses all five zones together before selecting setpoints. `THERMOLLM_ACTION_IMPACT` toggles three current alternatives per zone. `THERMOLLM_PLAN_HORIZON` sets the number of intervals including the current one. Python resolves one command per zone and executes only the current interval. See the [four response layouts](EXPERIMENTS.md#assessment-first-control-responses).

The matched E1–E5 controller uses strict named heating/cooling outputs and a zone-level fallback policy. Valid zones keep their LLM actions when another zone fails validation. The runner checks the assembled command's bounds and 0.25°C deadband, records per-zone proposals and simulator-reported actions, and distinguishes mixed, all-fallback and zone fallback rates. See [EXPERIMENTS.md](EXPERIMENTS.md) for contracts and metric definitions.

E2, E4 and E5 share the same compact building baseline and condition-selected direct KG context. The baseline includes geometry, adjacency, upstream HVAC connections and available envelope properties, including nominal opaque resistance. Retrieval priorities and reasons are logged but omitted from the final control paths. See [EXPERIMENTS.md](EXPERIMENTS.md#common-direct-kg-baseline-e2-e4-e5) for the exact context and audit example.

ThermoLLM is an LLM-based controller for five-zone HVAC control. This repository contains the controller, baseline implementations, shared evaluation utilities, and the custom Sinergym source and environment files used in the paper.

<img width="50%" alt="image" src="https://github.com/user-attachments/assets/014fc5bc-f7da-4a32-9e71-6117484a00c2" />

## Revised ThermoLLM framework

See [FRAMEWORK.md](FRAMEWORK.md) for the living methodology, implementation record, reproducibility instructions and component status. Component 1 generates a building-physics KG from epJSON and static weather headers. All three revised controllers share the same scored KG retrieval; the hypothesis LLM receives the selected pathways in neutral zone/family/anchor order without numerical priority scores, while facts, observations, physical signals and selection reasons remain available. Scores remain in retrieval and audit records, and diagnosis and final control continue to use their existing contexts.

All three revised final-control prompts define the seven registry statuses, default three-window repetition threshold, verification rules, diagnostic/refinement provenance and evidence IDs. The controller independently evaluates the observations and any directly available context; hypotheses and diagnoses are optional supporting insights, not commands or causal proof. The context ablations and control modes are unchanged.

## Repository layout

- `src/thermollm/` — ThermoLLM controller and Brick context retrieval
- `src/baselines/` — DARLIN, PPO, RBC, and MB2C baselines
- `src/common/` — shared PMV and energy metrics
- `environment/sinergym-source/` — Sinergym package source, environment configuration, building models, weather files, and occupancy schedules

## Environment setup

Install EnergyPlus 25.1.0 and the Python dependencies required by Sinergym and the selected method. The 5-zone model reads five occupancy schedule CSV files. Update the `Schedule:File` paths in `environment/sinergym-source/sinergym/data/buildings/5ZoneAutoDXVAVnw.epJSON` to match their location on your system.

## API credentials

LLM methods require a provider API key. Set it as an environment variable before running the method. Do not commit API keys or other credentials.

## DARLIN retrieval assets

DARLIN also requires its FAISS index, corresponding metadata JSON file, and `DarlinGenerator` dependency. These components are not included in this repository due to their large size. Please contact the authors via email to obtain them.
