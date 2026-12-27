# ThermoLLM E1–E5 experiment guide

Use the repository root as the working directory. All five entry points are under `src/thermollm/`. These are the matched experiments. The original `controller.py` and the earlier no-direct-KG and insights-only entry points retain their previous interfaces. Those two legacy projections still use upstream KG and history.

| Arm | Entry point | Extra context beyond current readings |
|---|---|---|
| E1 | controller_revised_observation_only.py | None |
| E2 | controller_revised_kg_only.py | Condition-selected physical KG |
| E3 | controller_revised_history_only.py | Last N completed transitions |
| E4 | controller_revised_kg_history.py | Both E2 and E3 |
| E5 | controller_revised.py | E4 plus hypotheses, verification and diagnostic interpretations |

## Start with an offline check

Use Python 3.10+ in a compatible environment. Review dependency changes in a separate environment before changing a working HPC installation.

```bash
python -m pip install -r requirements-experiments.txt
python -m unittest discover -s tests -v
for file in controller_revised_observation_only controller_revised_kg_only controller_revised_history_only controller_revised_kg_history controller_revised
do
  THERMOLLM_EXECUTION_MODE=dry_run python -u "src/thermollm/$file.py"
done
```

Dry runs use the Arizona step-40 example, with numeric PMV taken directly from the fixture. They make no network calls and start with empty operational history and registry. Use a recorded trace to inspect history. Dry runs omit auxiliary generation and diagnosis, so do not expect populated E5 insights on a fresh run. The schema appears inside the printed request.

## Live simulation

Install the customized Sinergym environment and EnergyPlus 25.1.0 as described in README. Check the five occupancy schedule paths, selected weather file and Eplus-5zone-zonal registration on the server. Supply OPENAI_API_KEY securely in the shell. Use persistent storage for logs. Live modes use the OpenAI SDK model lookup before starting. This checks model access only. Confirm parameter and schema compatibility with a short run before launching a batch. Model lookup and configuration errors can stop the run.

```bash
export THERMOLLM_EXECUTION_MODE=simulation
export THERMOLLM_OUTPUT="$HOME/thermollm-runs"
export THERMOLLM_START=1991-06-01 THERMOLLM_END=1991-06-01
export THERMOLLM_PLAN_HORIZON=1 THERMOLLM_HISTORY_STEPS=10
export THERMOLLM_ACTION_IMPACT=0 THERMOLLM_LLM_FEEDBACK=0 THERMOLLM_FALLBACK_FEEDBACK=0
python -u src/thermollm/controller_revised_kg_history.py > e4.log 2>&1
```

The command incurs API charges. Follow scheduler rules for compute jobs. Check the first prompts, timestamps, actual EPW, thermostat readback, fallback reasons and energy before full evaluation. Do not mix dry-run, replay and simulation results.

### Configuration

Edit defaults in `experiment_config.py` or override them in the shell. Use 0/1 for switches.

| Environment variable | Default and purpose |
|---|---|
| THERMOLLM_EXECUTION_MODE | simulation, dry_run or replay |
| THERMOLLM_ENV, THERMOLLM_WEATHER | Five-zone Arizona environment and USA_AZ_Davis-Monthan.AFB.722745_TMY3.epw. Explicit EPW filename overrides the environment weather. KG arms check the active site. |
| THERMOLLM_START, THERMOLLM_END, THERMOLLM_SEED | Inclusive 1991-06-01 through 1991-06-07, seed 0 |
| AGENT_OPENAI_MODEL, AGENT_REASONING_EFFORT, AGENT_TEMPERATURE | gpt-6-luna, none, 0. Empty effort or temperature omits that parameter. |
| AGENT_MAX_TOKENS, THERMOLLM_CONTROL_CONTEXT_BYTES | 9000 completion tokens per request and 240000 serialized input bytes including schema. The byte ceiling is distinct from a token count. Oversize input is rejected without silent truncation. |
| THERMOLLM_TIMEOUT | SDK timeout in seconds, default 120 per call, retries disabled |
| THERMOLLM_PLAN_HORIZON | Positive integer including the current step, default 1. Overrides legacy THERMOLLM_FIVE_STEP_PLAN. Large horizons may exhaust the completion budget. |
| THERMOLLM_HISTORY_STEPS | Positive integer, default 10, for the shared final control history only. E5 maintains a separate verifier buffer and episode registry. |
| THERMOLLM_ACTION_IMPACT | 0. Enable to compare three state-specific alternatives per zone in the same call. These are qualitative judgments. |
| THERMOLLM_LLM_FEEDBACK, THERMOLLM_FALLBACK_FEEDBACK | Both 0. Independently include the previous completed interval's record for each zone according to its LLM or fallback source. Enable only in labelled feedback experiments since this adds memory to E1/E2. |
| THERMOLLM_PHYSICS_KG | Path to 5ZoneAutoDXVAVnw_physics.ttl |
| PMV_SOURCE | custom or energyplus. Custom assumes radiant temperature equals air temperature, 40% RH, 0.15 m/s, 1.1 met and 0.5 clo June–September, otherwise 1.0 clo. |
| THERMOLLM_OUTPUT, THERMOLLM_VERBOSE | runs, 1. Set verbose to 0 to suppress full prompt and response printing. |
| OPENAI_INPUT_PRICE_PER_1M, OPENAI_OUTPUT_PRICE_PER_1M | Standard USD estimates 0.10 and 0.50 for gpt-6-luna. Set both for other models. Check current rates. Estimates use flat rates without cache, tier or negotiated adjustments. |
| MLFLOW_ENABLED, MLFLOW_EXPERIMENT_NAME, MLFLOW_TRACKING_URI | Opt-in (0), ThermoLLM, MLflow's configured store. When enabled, the entire run directory including telemetry and prompts is uploaded at close. Use an approved private store. |

## Code flow and validity

1. The launcher chooses an arm. `experiment.py` reads settings, creates a journal, constructs only required context providers and runs the selected mode. Simulator setup validates variable names, actuator order, time and weather. Each step checks the simulator clock and time index. If reset already consumed 15 minutes, the first decision occurs at 00:15 and the reported expected number of controlled transitions decreases by one. Compare identical observation windows. A truncated or unconfirmed step cannot count as completed.
2. `experiment_control.py` maps current measurements to ordered columns shared by all arms. Outdoor temperature, RH, direct radiation, wind and preceding system electricity are distinct from each zone's current air temperature, RH, people, occupied PMV, damper and active setpoints. Missing readings stay null. The history table joins each earlier pre-action row to the reported command for the following interval. No forecast, future row or tentative plan is fed back.
3. E2/E4/E5 load the enriched RDF graph once. `kg_retriever.py` creates the common building baseline and uses current observations, site and timestamp to select physical pathways. The control prompt receives the baseline, selected graph facts and signals in neutral zone/family/anchor order; selection scores and reasons are audit only. E5 uses `RevisedRuntime.update_evidence` with the same retriever to run the prospective verifier and conditionally call the hypothesis generator and diagnostician. Only E5 adds the evidence bundle; auxiliary hypothesis and diagnostic explanations remain available. Archived similar transitions are excluded from the final prompt to preserve the common raw history window.
4. `experiment_prompt.md` defines the common objective and setpoint constraints. The message builder adds only the available context instructions. E5 reads the evidence glossary in `control_prompt.md`. The ordered sections below supply both the response instructions and the strict schema. Python validates each zone before resolving its current command.
5. An unreadable, incomplete or unavailable reply triggers all-zone rule-based fallback (fatal API configuration/authentication errors still stop the run). A readable reply with an invalid or missing zone action, assessment, candidate, selected ID or plan triggers fallback only for that zone. A malformed shared coordination summary or extraneous keys are recorded as reply-level errors without discarding independently valid zones. The shared rule-based controller relaxes unoccupied zones and uses seasonal comfort bounds and PMV correction elsewhere. Unknown occupancy uses conservative seasonal bounds. The joint command is validated again before actuation. Each zone record stores source, reason, recoverable proposal, assessment, submitted pair, simulator-reported pair and consistency flag. The two optional feedback switches independently select LLM and fallback zones; historical feedback from older traces is projected from its step-wide source. A mixed step retains validated LLM actions in unaffected zones.
6. Only the first action goes to Sinergym in alternating HSP/CSP order. The vendored environment echoes the command in info["action"]. A confirmed transition and 1e-5 °C tolerance are required to count a matching command. Compare subsequent thermostat observations separately. Neither field measures delivered heat. Power in W times 0.25 h divided by 1000 estimates system kWh assuming interval-average demand. Check against an interval meter before making billing claims.

## Assessment-first control responses

Each interval uses one joint control request for all five zones. E5 can also make separate evidence calls. Set `THERMOLLM_ACTION_IMPACT` to 0 or 1 and `THERMOLLM_PLAN_HORIZON` to a positive integer N including the current interval. All arms use the same response layout at the same settings.

| Impact | Horizon | Required JSON keys in generation order | Current pair for zone z |
|---|---|---|---|
| Off | 1 | `zone_assessments` → `coordination` → `actions` | `actions[z]` |
| On | 1 | `zone_assessments` → `candidates` → `coordination` → `selected` | Match `selected[z]` to a candidate ID in zone z |
| Off | N > 1 | `zone_assessments` → `coordination` → `plan` | `plan[z][0]` of N objects |
| On | N > 1 | `zone_assessments` → `candidates` → `coordination` → `selected` → `future_plan` | Match the selected ID. The N−1 future objects start next interval |

All fields except the single coordination string are maps keyed by `SPACE1-1` through `SPACE5-1`. A brief assessment links current evidence, demand, comfort risk and energy opportunities. Coordination addresses the shared VAV system. Only the current command executes. The controller reassesses after 15 minutes.

Each setpoint object, e.g. `{"heating":12,"cooling":26}`, has separate heating (12–23.25°C) and cooling (23.25–30°C) bounds. Python checks the minimum 0.25°C separation for every pair, including unselected alternatives and future steps. It validates nonblank assessments, exact plan lengths and three distinct feasible current alternatives with unique IDs A/B/C when enabled. Each candidate includes a qualitative thermal response, comfort risk, relative energy, interaction and uncertainty. Empty impact text fails that zone. Candidate evaluations are estimates without simulator rollouts.

For example, with impact on and N=5, if zone 2 selects B and B contains `{"heating":12,"cooling":25}`, Python submits `[12,25]` for that zone and prepends that pair to its four provisional pairs for logging. The model supplies the current pair just once. Later intervals may legitimately hold the same setpoints.

### Reading the logs

- `llm_prompt_io.jsonl` preserves the exact request, ordered schema and raw response including candidate evaluations. In `decisions.jsonl` and completed step records, `coordination` stores the joint summary. `selected` and normalized `plan` contain validated zones when enabled and are null when disabled. Recoverable proposals are retained separately on failures.
- The legacy `justification` log field now holds the zone assessment. Optional next-step feedback labels it `assessment` and includes the proposal, submitted and reported pairs, source, failure reason and flag. Provisional plans and unselected alternatives stay out of feedback. For older replay traces the original explanation populates this field.
- Python compares submitted and simulator-reported commands separately with each zone's pre-action active setpoints. See `zone_decisions[z].submitted_changes` and `accepted_changes` for heating and cooling `delta_C` and direction. Changes within 0.00001°C count as unchanged. Missing readings or a missing simulator report yield null. Explicit conflicting HSP/CSP direction statements only raise flags.
- For matched comparisons use the same revision and settings. Schema field order specifies response order. Evaluate its effect on comfort, energy, fallback rate and token usage in closed-loop runs.

## Common direct KG baseline (E2, E4, E5)

| Always included | Condition-selected details |
|---|---|
| Building orientation and coordinate system, zone role, area, volume, height, centroid and exterior areas | Solar/envelope pathways with detailed surface properties |
| Surface and aperture type/boundary (where present), area, azimuth, tilt and construction links | Construction layer order, material properties and shading geometry |
| Zone adjacency, interface area, directional links and upstream Brick equipment connections | Detailed interzone, internal gains, infiltration, ventilation, HVAC equipment and sizing packets |
| Active weather-site metadata, compact envelope summary | Other pathway-specific facts and signals |

`physical_context.graph` is the union of the baseline RDF triples and selected packet triples, deduplicated by the retriever. `physical_context.baseline_envelope` provides compact summaries keyed by construction node ID. Opaque nominal resistance uses an explicit construction resistance if available, otherwise sums each complete layer's explicit nominal resistance or thickness/conductivity. This static derived quantity excludes inside/outside surface films and is neither a calibrated effective resistance nor a heat-flow estimate. Glazing U-factor and SHGC are included only when directly provided as assembly metadata or by a single simple-glazing system; absent quantities are omitted. The current five-zone KG has detailed glazing layers but no explicit assembly U-factor or SHGC; neither is inferred from glass conductivity or solar transmittance.

The baseline, observations, active site, selected records and additional facts share the existing 80,000-byte retrieval budget; the five-packet cap per zone and scoring rules are unchanged. The larger baseline can reduce how many ranked packets fit. E2/E4/E5 use the same context for a matched observation and timestamp; E1 and E3 do not receive it. Closed-loop trajectories may of course differ. Control instructions explicitly distinguish pathway selection from causality and omission from absence. For auxiliary generation/diagnosis the existing explanations and retrieval behavior are retained.

### Actual generated excerpt (Arizona, June 1, 10:00, step 40)

Excerpt from the E2 dry-run request (other fields omitted):

```json
{
  "graph": {
    "facts": {
      "n_d1a8634e89c6": {"rdfs:label":"FRONT-1","phys:areaM2":73.2,"phys:azimuthDeg":210.0,"phys:boundaryCondition":"Outdoors"},
      "n_b71b68f10a6c": {"rdfs:label":"WALL-1"}
    },
    "relationships": [["n_d1a8634e89c6","phys:hasConstruction","n_b71b68f10a6c"]]
  },
  "baseline_envelope": {
    "n_b71b68f10a6c": {
      "opaque": {"nominal_resistance_m2K_W":2.451246,"method":"sum_of_layer_R_or_thickness_over_conductivity_no_surface_films"}
    }
  },
  "paths": [
    {"zone":"n_e9e0829cbdd2","family":"envelope","anchor":"n_d1a8634e89c6","signals":{"outdoor_minus_zone_C":5.319299999999998}}
  ]
}
```

Matching selected pathway excerpt in `retrieval.jsonl` (other selected paths omitted; the existing compact `selected` index also remains):

```json
{
  "step":40,
  "baseline_context_bytes":47106,
  "context_bytes":79855,
  "max_context_bytes":80000,
  "selected_paths":[
    {"zone":"n_e9e0829cbdd2","family":"envelope","anchor":"n_d1a8634e89c6","priority":5.5319,"signals":{"outdoor_minus_zone_C":5.319299999999998},"reasons":["current outdoor/zone temperature difference"]}
  ]
}
```

The baseline consumes 47,106 bytes including observations and metadata; the final retrieval uses 79,855 bytes with 18 selected packets. This is a deterministic offline example, not a live control result.

## Replay and comparison

```bash
THERMOLLM_EXECUTION_MODE=replay THERMOLLM_TRACE=/path/to/run/transitions.jsonl python -u src/thermollm/controller_revised_history_only.py
python src/thermollm/compare_experiments.py "$THERMOLLM_OUTPUT"
```

Replay calls the live model for each recorded state in chronological order, without EnergyPlus. Use the same PMV source and EPW. Use a contiguous prefix for a short trial. Historical actions and optional feedback come from the source trajectory. Replayed proposals cannot change recorded outcomes. E5 rebuilds evidence from the trace. Replay produces no simulated energy or comfort claim. Repeated replay of identical prompts can assess action variability.

The comparison CSV includes only completed simulations with the expected number of steps. Match run settings and inspect missing data before comparing rows. E2 vs E1 and E4 vs E3 assess added spatial information. E3 vs E1 and E4 vs E2 assess history. E5 vs E4 assesses the whole evidence pipeline, including its additional computation. These comparisons alone cannot isolate RDF encoding from extra physical metadata.

## Audit and recovery

`experiment_log.py` creates a timestamped directory per run under the arm. Config includes source hashes, settings and Git HEAD when available. Request and reply events in llm_prompt_io.jsonl and auxiliary_llm_io.jsonl are flushed separately. decisions.jsonl records the decision before stepping (zone accepted values are null at that point). Completed transition and step logs retain the simulator-reported pairs in each zone record; step source is llm, mixed or fallback. transitions.jsonl records confirmed simulation transitions. observations.csv saves the initial and subsequent states. step_log.csv records decisions and confirmations. KG arms add retrieval.jsonl and E5 persists hypothesis_registry.json. No API keys belong in logs.

performance_metrics.json is atomically replaced after each completed step. Control, hypothesis, diagnosis and aggregate call statistics separate known usage from missing usage. Decision latency covers context preparation through validated selection or fallback, excluding env.step. Call latency measures SDK wall time. P95 uses linear interpolation. Deadline misses exceed 900 seconds. API failure divides failed requests by attempts, invalid output divides invalid replies by successful control calls, and fallback rates use explicit denominators. `fallback_steps`/`fallback_step_pct` count completed steps with any fallback (the legacy `fallback_pct` aliases this rate); `mixed_steps` and `all_fallback_steps` distinguish partial and full fallback. `fallback_zone_count`/`fallback_zone_pct` count individual zone decisions out of five times the completed steps. Each zone also has its own fallback count and percentage; `llm_zone_count`/`llm_zone_pct` count retained LLM decisions. `llm_accepted_pct` is the rate of complete all-LLM commands matching simulator reports, while `llm_accepted_zone_count`/`llm_accepted_zone_pct` count individually matching LLM zone commands, including mixed steps. `llm_proposed_zone_match_pct` divides individually matching LLM commands by retained LLM decisions. Replay records proposals and fallback choices but cannot report simulator acceptance. PMV violation divides occupied samples outside ±0.5 by valid occupied zone samples. Excess PMV-hours sum the excess magnitude times 0.25 h. Peak is sampled demand. Setpoint variation averages absolute differences between adjacent reported commands.

Interrupted runs remain incomplete or running. Inspect the last complete JSONL records if a hard kill interrupts CSV or summary updates. Local persistence cannot protect against filesystem loss or restore EnergyPlus internal state. Restart closed-loop evaluation as a fresh episode. Replay is for inspection only.

## Design references

- [Office-in-the-Loop, section 4.1](https://doi.org/10.1017/dce.2025.10010) informed the separation of observations, spatial context and concise decision explanations.
- [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs) and [GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna) informed schema constraints and model settings.
- [BOPTEST KPI definitions](https://ibpsa.github.io/project1-boptest/docs-userguide/api.html) informed the separation of comfort severity, energy, peak demand and computation. The PMV measures here use the project's definitions.
