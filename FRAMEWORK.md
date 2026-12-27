# ThermoLLM methodology and implementation record

## Matched E1–E5 experiments

See [EXPERIMENTS.md](EXPERIMENTS.md) for current launchers, configuration, prompt contracts, metrics and recovery. The E5 launcher now uses the matched experiment runner. Older sections describe the original pipeline and legacy launch settings. Start offline with `THERMOLLM_EXECUTION_MODE=dry_run python src/thermollm/controller_revised.py`.

This is the living design and implementation record for the revised ThermoLLM research framework. Update it whenever a component is implemented or changed. The existing controller remains available for comparison with the revised framework.

### Assessment-first control update (2026-12-28)

The [matched response contract](EXPERIMENTS.md#assessment-first-control-responses) supersedes the earlier action-first output for E1–E5. One control request covers all five zones. Experimental context selection and E5 evidence generation remain unchanged.

- `experiment_prompt.md` states shared physical and comfort constraints. `experiment_control.py::_sections` generates the active instructions and strict schema together, in order. Each response starts with zone assessments. Optional current alternatives precede joint coordination and the decision.
- `experiment_control.py::parse` resolves direct actions, the first step of an N-step plan, or a selected candidate ID. With impact on, N−1 provisional steps follow the selection when N exceeds one. Removing duplicate current fields eliminates a source of conflicting proposals. Python still validates every supplied pair and isolates zone errors.
- `experiment.py` records the joint summary, selected IDs, normalized plans and submitted changes. `experiment_log.py` adds simulator-reported changes on confirmation. Earlier log readers can use `justification` for the assessment. Feedback sends this as `assessment` for enabled zones. Full candidate details remain in the raw response.
- `tests/test_experiments.py` checks the ordered schema and prompt for all 20 arm/configuration combinations, extra horizons, ID-based resolution, isolated invalid fields, feedback and changes relative to the active setpoints. Tests use mock replies and simulator reports. Live control performance requires separate measurement.

### Matched controller reliability update (2026-12-27)

- All matched E1–E5 entry points share `experiment_control.py`, `experiment.py`, `experiment_prompt.md` and `experiment_log.py`. The strict response contract now uses `{"heating":12,"cooling":26}` for selected setpoints, candidate actions and all horizon steps. The field-specific bounds and schema description guide the model; Python checks the actual minimum 0.25°C gap and converts accepted values to the simulator's ordered pair.
- The shared parser validates each zone separately. On a local error, only that zone uses the same deterministic fallback; a whole unreadable reply, incomplete completion or transient call failure falls back for every zone. Shared coordination or unexpected-field issues are logged while salvageable actions remain eligible. Existing fatal API configuration errors still stop the experiment.
- The combined command is validated before the simulator step. Per-zone source, reason, proposal, justification, submitted and simulator-reported pair are stored alongside step-wide status. Feedback is independently filtered per zone by the two existing switches. Metrics distinguish any affected step, mixed steps, all-fallback steps, all zone decisions and counts per zone. Individual LLM acceptance is measured separately from whole-command matching. Historical legacy trace rows remain readable.
- `tests/test_experiments.py` exercises strict schema validation, valid replies, isolated failures (including candidate and plan errors), unreadable replies/timeouts, mixed simulator commands, feedback and metric denominators. These tests use mock completions and simulator reports; a live replay and closed-loop performance evaluation remain necessary. The older standalone controllers and auxiliary hypotheses/diagnosis contracts are unchanged.

### Matched direct KG update (2026-12-27)

The E2, E4 and E5 final control calls now share an identical baseline and selected KG projection for a matched state. `kg_retriever.py` retains topology/geometry and construction links, plus compact known or deterministically derived nominal opaque resistance and explicit glazing U-factor/SHGC when available. The construction summary is separate from the original RDF triples; unknown properties are omitted. Detailed layers, shading and equipment specifications remain ranked. Baseline bytes count toward the existing 80,000-byte retrieval limit, so the number of selected packets may decrease; scoring and five-packet-per-zone cap are unchanged. E5's `RevisedRuntime` uses the same retriever; its hypothesis and diagnostic explanations remain intact. Final control paths omit both numerical priority and selection reasons. The expanded `retrieval.jsonl` records both for audit, preserving the former selected index. E1 and E3 remain unchanged. See [EXPERIMENTS.md](EXPERIMENTS.md#common-direct-kg-baseline-e2-e4-e5) for the fact selection table and generated prompt/audit excerpt.

## Research objective and roadmap

ThermoLLM is a supervisory multi-zone HVAC controller that uses a frozen LLM and building-specific knowledge to balance occupied-zone thermal comfort (PMV) and energy consumption. The revised research question is whether explicitly connecting building physics to recent operational evidence improves thermal reasoning and control, and whether the same mechanism transfers across buildings.

The agreed sequence is:

| Component | Status | Responsibility |
|---|---|---|
| 1. Static building physics knowledge graph | Implemented and verified on the five-zone building | Provide traceable physical facts and topology for reasoning |
| 1.1. Formal physical ontology validation | Implemented and verified | Validate the project-specific physical ontology using SHACL alongside the standard Brick ontology |
| 2. Context-driven KG retrieval | Implemented and unit-tested on the five-zone graph | Extract and rank condition-relevant spatial and equipment paths |
| 2.1. KG-grounded hypothesis generation and initial registry | Implemented; tested with real retrieved context and mock LLM | Generate falsifiable, graph-linked conditional tests and persist them |
| 3. Operational evidence extraction and hypothesis verification | Implemented; tested with aligned illustrative traces | Align actual applied actions and observed transitions, evaluate conditional tests and evidence counts |
| 4. Discrepancy diagnosis and refined inference | Implemented; tested against actual retrieved KG and mock LLM | Explain contrasting evidence, track competing mechanisms and append prospective refined tests |
| 5. Action-impact assessment and supervisory decision | Implemented; mock-tested, opt-in Sinergym bridge | Retrieve applicable evidence, optionally compare three candidate pairs and/or plan five steps, validate and execute current action |
| 6. Evaluation and ablations | Planned | Isolate graph information, retrieval, evidence verification and control effects; test cross-building transfer |

The design currently excludes future weather/occupancy forecasts, offline controller learning, and fitted RC thermal coefficients. Qualitative action-impact assessments will require validation against actual outcomes. No improvement in control performance, causal identifiability, or transfer is claimed from the static graph alone.

## Component 1. Automated building physics knowledge graph

### Purpose

A standard Brick metadata graph describes equipment, telemetry and topology. A control-oriented graph additionally needs to expose the physical mechanisms by which indoor/outdoor disturbances and control actions may affect each zone. This component builds a structured, reusable graph of the physical building and available weather locations. Static graph relationships describe possible influence pathways; they do not establish realized heat flow or imply that one zone has a measured thermal time constant.

### Source data and output

- Primary source: `environment/sinergym-source/sinergym/data/buildings/5ZoneAutoDXVAVnw.epJSON` (EnergyPlus model version 24.1).
- Optional existing Brick equipment/point mapping: `5ZoneAutoDXVAVnw_brick.ttl` in the same directory. This preserves the existing identifiers and Sinergym telemetry references. The physical graph is automatically extracted from epJSON rather than copied from textual zone comments. The converter can run without this mapping; full point coverage then requires a building-specific BMS/observation mapping.
- Weather metadata: all 14 bundled `.epw` headers under `environment/sinergym-source/sinergym/data/weather/`.
- Output: `5ZoneAutoDXVAVnw_physics.ttl` and `5ZoneAutoDXVAVnw_physics_validation.json` in the building directory.
- Graph construction is deterministic in its semantic content. Blank-node serialization identifiers or ordering may differ between tool versions.
- The original epJSON and legacy TTL are preserved. No simulator, prompt, control or action logic was changed by this component.

### Graph representation

RDF/Turtle with the standard Brick namespace for zones, equipment, feeds, points, location and containment. ThermoLLM's explicitly defined extension uses `https://w3id.org/thermollm/physics#` (a local ontology identifier; no claim of hosted/registered ontology or official Brick endorsement). The legacy `urn:sinergym-brick-ext#adjacentTo` remains supported.

Physical quantities use literal values with explicit unit suffixes and/or ontology unit metadata. The extension declares typed classes and object/datatype properties in `kg_ontology.ttl`. Each physical model instance links to the epJSON source identifier and source object name/type, with a SHA-256 of the source model. Additional source parameters on model objects use `phys:input_<field>` with the original field spelling, index and typed value. Recognized, unambiguous references resolve to the corresponding object resource. Raw input fields retain EnergyPlus meaning, including `Autosize` and `Autocalculate` values; these are not numeric capacities.

### What is encoded

| Physical information | Source and representation | Relevance |
|---|---|---|
| Zone geometry | Zone and polygon surfaces; floor area, volume, ceiling height, true-north centroid proxy, vertical bounds | Zone size, perimeter/core context, location and relative geometry |
| Envelope and ground | Detailed surface objects; area, azimuth, tilt, outward normal, vertices, boundary condition, exposure, opaque area, links to ambient/ground boundary and constructions | Potential conductive, solar, wind and ground pathways |
| Apertures | Fenestration objects; parent surface, exact coordinates, gross area, multiplier, type, construction | Window and door heat transfer and solar exposure |
| Shading | Detailed shading surfaces and parent surface references | Potential geometric shading; realized shadow fraction remains unknown |
| Construction layers | Construction and Material/WindowMaterial records, ordered outside-to-inside layer nodes with conductivity, thickness, density, specific heat, optical and radiative properties where supplied | Qualitative thermal mass, storage and envelope resistance hypotheses |
| Interzone thermal interfaces | Reciprocal paired surfaces, one shared interface per pair, two directed views with side-specific surface azimuth/tilt, neighbour-centroid bearing and elevation difference | Direction and area of potential interzone exchange through walls and ceilings |
| Internal gains | People, Lights, ElectricEquipment and other recognized sources; design load, fractions and schedule identity | Candidate occupant, lighting and equipment heat contributions |
| Infiltration and ventilation | Infiltration coefficients, flow method, outdoor-air requirements and zone sizing | Outdoor air disturbance and demand/ventilation constraints |
| HVAC | Existing Brick links plus source object records, airflow node identities, matched inlet/outlet paths, branch membership, supply/demand nodes, VAV terminal and reheat relationships, sizing and controls | Shared AHU dependency, VAV response, reheat, airflow limits and design values |
| Observations and controls | Existing Brick point and timeseries identities including temperatures, humidity, occupancy, setpoints, dampers, weather and aggregate energy | Enable later runtime join and evidence extraction |
| Weather geography | Weather option, station ID, city, country, region where present, coordinates, elevation, UTC offset, EPW filename and header hash | Correct scenario-specific geographic and solar context |
| Climate design conditions | 2009 ASHRAE design conditions from bundled EPW headers: heating 99.6%/99%, cooling 0.4%/1%/2% dry bulb and coincident wet bulb, design months, daily range | Static climate severity and humidity context, independently of current observations |

The converter retains additional model fields for recognized physical/HVAC object families. Source object coverage for a new building depends on the actual EnergyPlus object types; extend the mapping when new HVAC systems or geometry formats appear. It does not simulate solar ray tracing, calculate transient heat balance, infer unknown wall properties, estimate an effective zone thermal mass, or fit RC coefficients.

### Geometry and directional relationships

The converter interprets `GlobalGeometryRules`. For Relative coordinates, apply the zone rotation, zone translation and building rotation in true-north coordinates; World coordinates remain unchanged. Polygon winding determines outward normal. The polygon area and signed triangle-weighted centroid work for planar concave polygons. Azimuth is clockwise from true north; horizontal upward/downward surfaces have no horizontal azimuth rather than a fake cardinal direction. Tilt is the angle between outward normal and upward vertical.

The zone centroid is an explicit proxy (floor-area-weighted XY and mid-height Z), not an exact volumetric centroid for all possible geometries. Shared interface records are canonical pairs based on reciprocal EnergyPlus surface references. Surface-normal azimuth and neighbour-centroid bearing are stored separately because an oblique partition's outward direction may differ from the direction to the neighbour's centre.

Example for SPACE2-1, calculated from the model:

| Relationship | Area (m²) | Outward surface azimuth |
|---|---:|---:|
| Exterior wall RIGHT-1 | 36.48000 (gross) | 120° |
| Window WR-1 (double glazing) | 9.12000 | 120° |
| Opaque portion of RIGHT-1 | 27.36000 | 120° |
| Shared SB21 with SPACE1-1 | 12.55822 | 255° |
| Shared SB23 with SPACE3-1 | 12.38967 | 345.7848° |
| Shared SB25 with SPACE5-1 | 18.96000 | 300° |
| Ceiling C2-1 with PLENUM-1 | 42.73500 | Horizontal, upward |

SPACE2-1 floor area is 42.735 m² and model volume is 103.311355591 m³. An LLM may hypothesize greater morning solar gains at the southeast window, or exchange with a cooler adjacent zone through a shared wall. Neither hypothesis is verified from structure alone. Solar position requires active location and time, and heat transfer magnitude needs current and historical observations. The KG supplies the physical topology for later retrieval.

### Weather metadata and leakage prevention

All weather options are linked to the building as candidate locations. The old epJSON Chicago site is preserved as original model metadata, separated from active weather selection. The actual location at runtime must match the episode's selected EPW filename; it must not default to Chicago.

The builder reads only the eight EPW header lines, never weather observations. It uses static location and ASHRAE climate design fields, not date-specific typical/extreme-period ranges or sequence statistics from the evaluation year. The header hash is provenance only. For Davis-Monthan AFB, Arizona, the header gives 40.8°C cooling design dry bulb and 18.5°C coincident wet bulb at 0.4%; this provides evidence of a hot and comparatively dry design condition. These values are climatological design parameters rather than forecasts or actual weather. No unsupported climate-zone label is generated.

Schedules are represented by name/type and references, not schedule timetable values or external occupancy CSV contents. The original model stores static model design and sizing parameters (including ground-temperature inputs). The retrieval stage should distinguish these from active observed conditions and avoid treating design values as current measurements. Current weather, current occupancy and past time-series values are runtime inputs in later components.

### Existing Brick mapping normalization

The new graph retains the useful original Brick equipment and point identifiers but corrects legacy semantics in the augmented output. Time-series IDs are additionally expressed with Brick `ref:hasTimeseriesId`; known QUDT units are typed; lighting load instances use Lighting_Equipment; the simulated weather station is connected through an extension rather than as a physical part of the original model site; building-wide HVAC energy is assigned to the building instead of the air loop. Legacy flattened zone thermal comments are removed from the new graph because physical facts are now explicit. Existing baseline TTL remains unmodified.

### File responsibilities and commands

| Path | Responsibility |
|---|---|
| `src/thermollm/kg_geometry.py` | Geometry normalization, area, centroid, surface normal, bearing and tilt |
| `src/thermollm/kg_builder.py` | Automated epJSON extraction, physical graph construction, optional Brick mapping, climate headers and source provenance |
| `src/thermollm/kg_ontology.ttl` | Local physical ontology and units |
| `src/thermollm/kg_physics_shapes.ttl` | Versioned project SHACL constraints for physical graph structure, values and relationships |
| `src/thermollm/kg_validator.py` | Coverage and physical consistency checks, mandatory custom physics SHACL in the CLI, optional official Brick SHACL of building data instances |
| `tests/test_kg_component.py` | Geometry, actual-model regression, SHACL conformance, and deliberately corrupted graph checks |
| `requirements-kg.txt` | Reproducible standalone KG dependencies |
| `FRAMEWORK.md` | Living research methodology, code responsibilities, limitations and verification record |

From the repository root, with Python 3.10+:

```bash
python -m pip install -r requirements-kg.txt
D=environment/sinergym-source/sinergym/data
python src/thermollm/kg_builder.py \
  --epjson "$D/buildings/5ZoneAutoDXVAVnw.epJSON" \
  --base-ttl "$D/buildings/5ZoneAutoDXVAVnw_brick.ttl" \
  --weather-dir "$D/weather" \
  --output "$D/buildings/5ZoneAutoDXVAVnw_physics.ttl" \
  --report "$D/buildings/5ZoneAutoDXVAVnw_physics_validation.json"
python -m unittest discover -s tests -p test_kg_component.py -v
python src/thermollm/kg_validator.py "$D/buildings/5ZoneAutoDXVAVnw_physics.ttl"
```

For Brick 1.4 validation, locate the versioned ontology shipped by the pinned brickschema package:

```bash
BRICK=$(python -c 'import importlib.util,pathlib; print(pathlib.Path(importlib.util.find_spec("brickschema").origin).parent / "ontologies/1.4/Brick.ttl")')
python src/thermollm/kg_validator.py "$D/buildings/5ZoneAutoDXVAVnw_physics.ttl" \
  --brick-ontology "$BRICK"
```

To include this result directly in a newly generated validation report, add `--brick-ontology "$BRICK"` to the builder command.

The generated graph has passed source coverage and numerical checks on the actual five-zone model, official Brick 1.4 SHACL validation with RDFS inference and building-data instance focus, and the custom physics SHACL profile described below. The validator initially identified legacy mapping violations, which were corrected in the generated graph. The final result is conformant. The ten regression checks cover geometry, coordinate transforms, whole-model coverage, SPACE2-1 geometry and adjacency, weather separation, serialization, operation without the legacy Brick mapping, custom ontology validation on generated and saved graphs, rejection of corrupted graph data, and malformed numeric literals. In the workspace only the eight weather header lines were materialized from the repository for this test; the full EPWs already in GitHub are the normal builder input. As the implementation exclusively reads those headers, the calculations use the same inputs as the full EPWs. See the validation JSON for graph counts.

### Component 1.1. Formal validation of the physical ontology extension

#### Why two SHACL profiles are required

Brick defines standard building metadata and uses Shapes Constraint Language (SHACL), a W3C standard for validating RDF graphs. Brick's official shapes validate the Brick concepts that they constrain. Project-specific physical classes and properties, such as a directional view of a thermal interface, are outside the standard Brick vocabulary. Consequently, passing the official Brick validation alone does not establish that these additional facts conform to our physical schema.

We define a separate, versioned SHACL profile in `src/thermollm/kg_physics_shapes.ttl`. The ontology file (`kg_ontology.ttl`) declares the vocabulary and meaning of the physical classes/properties; the shapes file declares the machine-checkable requirements for instances of those classes. Keeping both artifacts separate allows the physics schema to evolve without changing Brick or hard-coding its rules into the converter.

#### Validation pipeline

1. The deterministic builder extracts source facts and derived geometric values from the epJSON and static EPW headers, using the optional existing Brick point/equipment mapping.
2. `validate_graph()` checks source object coverage, material references, reciprocal interfaces and physical consistency in Python. Invalid numerical literals are reported rather than causing uncontrolled float-conversion errors.
3. `validate_physics()` loads the custom shape graph, validates its own syntax/structure using Meta-SHACL, and then applies its SHACL Core and SPARQL constraints to the data graph using pySHACL 0.40.2. No inference is required because the converter explicitly assigns the necessary physical and Brick types.
4. If requested, `validate_brick()` applies the official versioned Brick 1.4 shapes using RDFS inference and a focus restricted to building-data instances. This avoids treating imported ontology definitions as physical building entities.
5. The builder writes the validation report and exits with a nonzero status if a required validation fails. It serializes the generated KG only after the requested validation stages pass. The standalone validator can repeat the checks against an already saved TTL file.

This checks the same KG that is later intended for retrieval. The shape definitions are not part of the controller prompt or a source of time-series data.

#### What the custom SHACL profile checks

The profile has 17 targeted node shapes, with reusable helper shapes for finite numeric values, positive quantities, bounded fractions, angles and calendar months. Core constraints specify required properties, cardinality, datatypes, numerical ranges, and valid target classes. SPARQL constraints specify consistency across related graph nodes.

| Validation group | Constraints and examples |
|---|---|
| Source file and model objects | Require the model SHA-256 and source object name/type; link model objects to a typed source file; reject dangling or incorrectly typed model references. |
| Surface geometry | Require positive surface area, numeric coordinates, outward normal components, tilt and the vertex literal. Check unit normal length, azimuth range from 0° inclusive to 360° exclusive, and the presence of azimuth for inclined surfaces. Horizontal surfaces omit azimuth. |
| Envelope and apertures | Check exactly one owning zone and valid construction reference; require a window/door to have exactly one host surface in the same zone; reconcile gross, opaque and aperture areas; check the aperture sum against linked areas and multipliers. Outdoor/ground surfaces reference a physical environmental boundary. |
| Zone geometry and adjacency | Validate optional numeric zone descriptors; require derived area, centroid and elevation bounds for zones with floor surfaces. Check elevation order and that adjacency is reciprocal and backed by a thermal interface. |
| Construction and material | Require a construction to contain layer nodes, one valid material per layer, unique contiguous layer indices starting at one. Check positive thickness/conductivity/density/specific heat/resistance where supplied, fractional optical properties, and required fields for solid Material or NoMass/AirGap records. |
| Thermal interfaces | Require exactly two distinct surfaces and zones, reciprocal paired-surface references, matching shared area, opposing normals and two directional views. |
| Directional adjacency | Verify distinct source and neighbour zones, ownership of the associated surface, consistency with the interface, matching surface angles and the corresponding reverse view. |
| Weather metadata | Validate geographic coordinates, UTC offset, filename and header hash; where climate design metadata is declared, require the associated fields, valid calendar months, nonnegative daily range and physically consistent paired dry/wet bulb values. |
| HVAC airflow references | Require inlet/outlet and air-loop connection links to reference typed AirNode resources; weather options reference typed WeatherLocation resources. |

For example, the shared wall SB21 belonging to SPACE2-1 and its reciprocal wall SB12 belonging to SPACE1-1 must describe the same interface. SHACL requires the two zones and two surfaces to agree with the directional records. If the reverse surface reference is missing, the shape reports an explicit violation even when the graph is still syntactically valid RDF.

Numerical consistency checks allow a small tolerance for Turtle serialization of floating-point quantities (e.g., relative area tolerance of 2e-6 plus an absolute floor of 1e-5 m²). The profile assumes the automated epJSON graph format. Some physical inputs are deliberately optional or conditionally required, because different EnergyPlus material types provide different parameters; it does not manufacture missing thermal mass or airflow capacity.

#### Validation evidence and reproduction

The committed five-zone graph contains 7,306 RDF triples and has passed both SHACL profiles. The shape graph itself passes Meta-SHACL, and the custom data validation produces zero results/violations. The graph rebuilt from the same inputs is byte-identical to the committed TTL in this environment. Ten regression tests pass, including explicit negative cases. The tests copy and corrupt real graph instances (e.g., negative area, invalid azimuth, aperture-area mismatch, missing reverse wall link, self-adjacency, duplicate layer index, invalid material/air-node targets, nonnumeric material density, invalid weather latitude/wet bulb/month, nonfinite centroid and missing source provenance). A failed data instance is expected to be identified by the corresponding constraint. Tests do not modify the original KG.

The JSON report records the graph SHA-256, shape version and SHA-256, number of targeted shapes, Meta-SHACL result, custom SHACL conformance and result count, optional official Brick conformance and ontology SHA-256, source coverage counts and Python errors/warnings. Hashes allow collaborators to identify the exact files used. Full existing graph validation can be reproduced by running:

```bash
D=environment/sinergym-source/sinergym/data
BRICK=$(python -c 'import importlib.util,pathlib; print(pathlib.Path(importlib.util.find_spec("brickschema").origin).parent / "ontologies/1.4/Brick.ttl")')
python src/thermollm/kg_validator.py "$D/buildings/5ZoneAutoDXVAVnw_physics.ttl" \
  --brick-ontology "$BRICK"
python -m unittest discover -s tests -p test_kg_component.py -v
```

The validator always applies the physics SHACL profile. Omitting `--brick-ontology` explicitly skips the official Brick check, and the report records it as not run. To regenerate the complete persisted report with the builder and both profiles, use the builder command above with `--brick-ontology "$BRICK"`. A standalone validator report checks the saved graph; the builder report additionally checks coverage against the source epJSON object records.

#### What this establishes for the paper

The converted graph conforms to the tested Brick 1.4 constraints and the separately defined ThermoLLM physical SHACL profile. The appropriate claim is **a physics-enriched Brick-based knowledge graph with formal schema validation and source consistency checks**. The custom extension is a project ontology, not an official Brick ontology extension approved by Brick maintainers. The graph construction itself is deterministic; LLM assistance during software development is not an LLM-based graph generation method.

Passing SHACL does not demonstrate that the source building model accurately describes a real physical building, prove that every physical feature possible in EnergyPlus is represented, establish thermal causality, determine thermal coefficients, or predict HVAC action outcomes. Computed geometry and source provenance are separate from the validation of physical schema consistency. A future real-building import profile will need to accommodate incomplete metadata without interpreting missing facts as zero. Cross-building and real-building evaluation remain separate research tasks.

### Real-building deployment

The ontology and control pipeline are intended to accept incomplete but traceable metadata from real buildings:

1. Collect BMS point lists and HVAC equipment/duct schematics; use consistent zone and equipment identifiers.
2. Use BIM/IFC, floor plans, as-built drawings or measured geometry to derive surfaces, zone relations and orientations. Confirm the north reference.
3. Use construction drawings, material data sheets, commissioning documentation and building management records to populate available physical properties.
4. Map the facts to the same Brick and physical predicates, documenting the source and whether each property was observed, calculated or supplied. Missing information remains unknown; absent edges must not be interpreted as proof of no physical connection.
5. Link BMS series and actuators to Brick point identities, validate mapping and physical consistency, then select the actual site metadata.

Only automated epJSON conversion has been implemented in Component 1. A real-world import/authoring workflow and cross-building validation remain to be demonstrated; this distinction matters to the paper. The model file is not an inherent requirement of the controller's graph interface, but available building metadata determines which hypotheses can be grounded.

### Research validity

The purpose of the graph is to enable reproducible, queryable physical paths and testing of evidence-supported hypotheses across building layouts. A graph is useful because relationships can be traversed, selectively retrieved, composed and mapped to telemetry. Equivalent flat descriptions can contain the same information; the paper must experimentally distinguish the contribution of information content from graph traversal and evidence verification. Record source gaps and avoid claims that geometry alone proves causal effects or improves energy/comfort.

### References

- EnergyPlus 24.1 Input Output Reference: https://energyplus.net/assets/nrel_custom/pdfs/pdfs_v24.1.0/InputOutputReference.pdf
- EnergyPlus 24.1 Auxiliary Programs (EPW design conditions): https://energyplus.net/assets/nrel_custom/pdfs/pdfs_v24.1.0/AuxiliaryPrograms.pdf
- Brick relationships: https://docs.brickschema.org/brick/relationships
- Extending Brick: https://docs.brickschema.org/extra/extending.html
- Brick custom SHACL shapes: https://docs.brickschema.org/extra/custom-shapes.html
- W3C SHACL recommendation: https://www.w3.org/TR/shacl/

## Component 2. Condition-aware KG retrieval

### Purpose and boundary

The whole validated graph is static and loaded once. At each 15-minute decision, Python retrieves a bounded physical subgraph based on the current conditions, without querying the LLM. This avoids repeatedly dumping every material, model object, schedule and weather option. All controlled zones retain a minimum building-wide physical context, including the unconditioned plenum, joint interfaces and shared HVAC paths. Relevant detailed paths are added using deterministic rules rather than an LLM's unverified choice of neighbors.

This stage is **not** the hypothesis generator or history verifier. It sees the current observation only. The next component will generate hypotheses using this graph context, and operational history will be supplied separately to test them. Nothing here changes graph facts, infers measured thermal mass, fits coefficients, predicts future conditions or selects a control action.

### Implementation files and execution

| File | Responsibility |
|---|---|
| `src/thermollm/kg_retriever.py` | Load validated RDF; discover controlled zones and point mappings; compile global topology and per-zone detailed physical packets once; resolve active site; retrieve current-condition paths; enforce budget; expose API and CLI |
| `src/thermollm/retrieval_rules.py` | Configurable deterministic pathway priorities, approximate solar position, numeric missing-data handling |
| `src/thermollm/kg_context_formatter.py` | Serialize exact source triples as compact JSON facts and links, stable hashed entity IDs, deterministic ordering and URI traceability |
| `tests/test_kg_retrieval.py` | Automated tests for source fidelity, coverage, point joins, active site isolation, condition changes, orientation, deterministic output, no history leakage and budgets |
| `examples/retrieval_step40.json` | Reproducible scalar observations from the supplied 10:00 HVAC snapshot (illustrative Arizona site selection in command below) |

No new dependencies beyond the existing KG stack. The original controller, original Brick TTL and physics TTL are unchanged. Integration will use the existing controller's flat `current_by_ref` mapping when the revised hypothesis pipeline is implemented. It is deliberately not enabled in existing experiments.

### Algorithm

1. Parse the validated physics TTL once; discover zones by `phys:role` and `phys:hasSurface`, with an optional explicit controlled-zone URI list. Build cached per-zone physical pathways by traversing RDF edges, not by matching room names. Match observed scalar telemetry via Brick point type and `ref:hasExternalReference / ref:hasTimeseriesId`; the legacy PMV point uses the PMV identifier because its Brick class is generic.
2. Retain mandatory building-wide geometry (zone volumes, floor areas, centroid and boundary summaries, surfaces and aperture areas), directed thermal interfaces with shared area and neighbor bearing/elevation, and reverse `brick:feeds` / `brick:hasPart` paths to upstream HVAC. The plenum remains present even without telemetry. Point IDs and source timeseries references are provided with the current observations and the full mapping is in the audit.
3. Select exactly the active EPW by filename and include its static geographic/design metadata. Unknown weather filename fails explicitly; omitting a filename leaves site unknown. Other EPWs and the original model site are not sent. NA observations are not substituted with zeros; occupied-zone PMV is masked for explicitly unoccupied zones.
4. Score the physically connected path candidates against the current observations. Compute approximate sun direction from site latitude, longitude, UTC offset and timestamp (naive timestamps are interpreted as EPW local standard time; aware timestamps are converted to that offset). Dot product with the true-north surface normal is a relative, unshaded incidence indicator, not measured facade irradiance or a solar heat gain estimate. No future data, shading simulation, schedule values or weather forecast is read.
5. Rank candidates per zone, prioritize distinct families before repeated families, then select round-robin across controlled zones with deterministic tie breaks. The default limit is five packets per zone, maximum 80,000 UTF-8 bytes for the compact JSON. These parameters are configurable engineering starting points, not tuned values or a model token limit. If the mandatory global context cannot fit, raise a descriptive error rather than silently discarding zones. Reject a whole packet if it would exceed the remaining budget. Graph facts shared across packets are deduplicated.
6. Return a compact prompt plus separate audit. Actual retrieved RDF triples remain available to code. All fact and relationship triples originate in the validated graph; dynamic observations and derived signals are explicitly separate. The audit contains the URI map, reference bindings, per-candidate priority/signals/reasons and disposition (selected, byte limit, zone limit), triple counts, budget and active weather.

### Candidate pathways and relevance

| Family | Source traversal | Current-condition priority rationale |
|---|---|---|
| Solar | Outdoor sun-exposed surface, apertures, construction/layers/materials, linked shading | Direct solar >= 100 W/m² and positive approximate incidence when known; aperture area; night reduces orientation priority |
| Envelope | Outdoor/ground boundary, opaque and glazed construction | Outdoor-zone absolute temperature difference >= 3°C for exterior air boundaries only, ground is not assumed to equal outdoor air temperature |
| Interzone | Directed adjacency, shared interface, both paired boundaries and material layers | Neighbor-zone absolute temperature difference >= 1°C; shared area gives additional relevance, not a heat-flux estimate |
| Internal gains | Zone-linked People/Lights/Equipment design objects and gain fractions | Actual current occupancy, with design loads clearly distinct from measured gains |
| Air exchange | Infiltration coefficients and outdoor-air design details | Current outdoor-zone difference, wind, occupancy |
| HVAC | Zone sizing and equipment connections; upstream terminal, damper, reheat, fan and common AHU/air loop source records, relevant air-node paths | Occupied PMV violation, damper >= 0.9 or actual temperature outside active setpoints by >= 0.5°C; capacity or realized conditioning is not inferred |
| Thermal storage | Largest opaque surface assembly per zone, ordered material layers and thermophysical properties | Always a candidate, increased relevance with outdoor temperature gap; no fitted time constant or quantified inertia |

Weights and thresholds are explicit in `retrieval_rules.py`. They are heuristics for selecting evidence, not predictions or claims that the pathway caused the observed condition. Every zone retains topology even if a particular packet does not fit. A physically possible pathway can be absent from the retrieved subset; omission is not absence from the source graph. The raw EnergyPlus input whitelist includes relevant design and optical fields but not all possible inputs. Additional real-building types, ambiguous sensors and missing model metadata require mapping/validation; cross-building portability has not yet been tested.

### Reproduce the 10:00 example

```bash
D=environment/sinergym-source/sinergym/data
python src/thermollm/kg_retriever.py \
  --kg "$D/buildings/5ZoneAutoDXVAVnw_physics.ttl" \
  --observations-json examples/retrieval_step40.json \
  --weather USA_AZ_Davis-Monthan.AFB.722745_TMY3.epw \
  --timestamp 1991-06-01T10:00:00 \
  --output /tmp/retrieval_context.json --audit /tmp/retrieval_audit.json
python -m unittest discover -s tests -p 'test_kg*.py' -v
```

Python API:

```python
from src.thermollm.kg_retriever import KGContextRetriever
from src.thermollm.retrieval_rules import RetrievalConfig

retriever = KGContextRetriever(graph_path, RetrievalConfig())
# Instantiate once at episode initialization; repeat only retrieve.
result = retriever.retrieve(current_by_ref, active_epw_filename, current_timestamp)
prompt_context = result.prompt_text
audit_record = result.audit
```

The compact JSON contains schema, timestamp, active site ID, controlled zone IDs, observations with point references, deduplicated graph facts/relationships, selected pathways and a statement of interpretation. The audit is for reproducibility and later hypothesis-to-graph alignment, not sent wholesale to the LLM. The example is a standalone retrieval test, not a new EnergyPlus simulation or a demonstration of energy savings.

Observed standalone result: 24 of 54 candidate packets selected, 1,817 of 7,306 source triples retrieved (~24.9%), 79,899 UTF-8 bytes. All five controlled zones and the plenum were retained. The selected packets include 5 interzone, 5 air exchange, 4 envelope, 4 solar, 3 HVAC, 2 thermal storage and 1 internal-gain pathway. All 17 KG tests passed (10 existing construction/validation tests and 7 retrieval tests). The result is a reproducible example, not a general compression guarantee.

### Evaluation and limitations

A later experiment should compare history only, history plus equivalent flat static facts, history plus unranked KG, history plus condition-aware retrieval, and the full hypothesis/evidence framework under matched prompt instructions and model configuration. Assess path relevance and factual grounding as well as control outcomes, token usage and latency. A byte cap alone does not establish token efficiency; the compact prompt may still be large. Threshold sensitivity, exact shading effects, multiple buildings, missing sensor coverage and operational performance remain open. The retrieval priorities should not be represented as evidence of causal identification. Solar approximation uses the [NOAA general solar position calculations](https://gml.noaa.gov/grad/solcalc/solareqns.PDF).

## Component 2.1. KG-grounded hypothesis generation and initial registry

The hypothesis generator projects the ranked retrieval context into a separate copy for its own LLM call. Selected pathways retain their facts, observations, physical signals and selection reasons; only the numerical `priority` field is removed from each selected path. The list is sorted lexicographically by stable zone ID, family and anchor ID. The system prompt instructs the LLM to independently evaluate competing mechanisms and avoid using selection or order as evidence of causal importance. Selection itself is unchanged, so the model still reasons over the retrieved subset. The full ranked context, score-based selection rules, byte and packet limits, audit logs, diagnosis and final control inputs remain unchanged. This applies to every revised controller because they share the hypothesis generator.


### Research rationale and scope

The frozen LLM converts retrieved physical relationships into compact, prospective, falsifiable hypotheses rather than treating the static graph as direct evidence of thermal behavior. The hypothesis generator is distinct from the later evidence verifier and control LLM. It receives **only** the current observation, active site/date/time, retrieved RDF facts/links, selected pathway signals, generation budget and previously registered test definitions for deduplication. It receives neither rolling history, future weather/occupancy, past verification outcomes, fitted coefficients, nor hidden simulator variables. A current hot zone can motivate a hypothesis but cannot validate it. Later components must evaluate independent observed transitions. No setpoints are chosen by this stage.

The dedicated system prompt in `hypothesis_prompt.md` assigns the LLM the role of building-physics/HVAC research analyst, provides the energy/occupied-PMV objective, explains the input representation, explicitly instructs consideration of all eight categories and combined influences, limits the generated length and defines a machine-readable conditional test. One call batches requested zones. The model may return fewer or zero hypotheses when evidence is inadequate; we do not force a quota of low-quality hypotheses.

### Files and responsibilities

| File | Purpose |
|---|---|
| `src/thermollm/hypothesis_prompt.md` | Versioned concise system instructions; mechanism, evidence, conditions, prediction and control relevance contract |
| `src/thermollm/hypothesis_schema.py` | Explicit categories, supported metrics and units, deterministic test validation, graph grounding, semantic test identifiers |
| `src/thermollm/hypothesis_generator.py` | Regime-triggered planning, batch prompt construction, provider-neutral completion interface, OpenAI-compatible adapter, strict response parsing, audit |
| `src/thermollm/hypothesis_registry.py` | Episode-scoped persistent JSON, append-only initial hypotheses, exact-test deduplication, atomic writes and generation event records |
| `tests/test_hypothesis_component.py` | Regression tests against the actual five-zone retrieved graph; mock completion, error and scheduling tests |
| `examples/hypothesis_step40_mock_response.json` | Hand-authored, explicitly mock LLM response using genuine graph IDs and facts from the 10:00 example; not a measured response or a real LLM output |

No new dependency is required by the hypothesis code itself. The graph retrieval still uses Component 1 dependencies. The adapter can reuse the existing controller's OpenAI-compatible Chat Completions client and model configuration; the generic interface accepts another callable. No credentials are committed. Existing controller, baselines, KG, retrieval rules, simulation and action execution are unchanged.

### Eight hypothesis categories

- **Solar:** surface orientation, current radiation/incidence and shading geometry, apertures and optical material characteristics.
- **Envelope:** indoor/outdoor differences and external boundaries/construction; ground temperature is not assumed equal to ambient.
- **Thermal storage:** construction layers and materials as possible storage/lag mechanisms; no inferred numerical effective thermal mass.
- **Interzone:** interface geometry, neighboring temperature differences and potential conductive influence; adjacency is not proof of realized heat transfer.
- **Internal gains:** current occupancy, design lighting/equipment/people loads and competing disturbances.
- **Air exchange:** wind, outdoor temperature and humidity, infiltration and ventilation paths; design rates are not delivered airflow.
- **HVAC:** terminal, reheat, upstream shared equipment and zone sizing; active setpoints and damper observations are not delivered capacity.
- **Weather/location:** site latitude/longitude, elevation, local standard time, season and climate design conditions plus current weather; must accompany another physical category and cite the active site. Geographic knowledge is not a forecast or a substitute for observations.

Combined hypotheses may use up to three categories. All categories are considered by the prompt, not necessarily generated at every step. Each claimed physical category requires a selected pathway with mechanism-specific graph predicates; weather/location requires a genuine site property. This avoids an arbitrary entity reference masquerading as physical grounding. The validator checks citation fidelity and schema, not correctness of the LLM's thermodynamic interpretation.

### Output contract and subsequent verification interface

Each proposed object contains:

| Field | Purpose |
|---|---|
| `zone`, `categories` | Stable controlled-zone ID and up to three mechanisms |
| `mechanism` | Concise conditional physical explanation (maximum 220 characters) |
| `evidence` | 2–8 exact retrieved triples [subject, predicate, object]; copied IDs and literal values, checked against RDF serialization |
| `conditions` | 1–5 machine-readable eligibility guards using mapped metrics, zone/neighbor IDs, statistic, comparison and numeric bound |
| `prediction` | One observable signed change (temperature, PMV, damper or aggregate system energy), positive test tolerance and fixed 1–8 step horizon |
| `confounders` | 1–4 short competing influences, including unresolved disturbances and other zone/plant effects |
| `control_relevance` | How empirical support could help later comfort/energy decisions, not an action recommendation |

Conditions use `start`, `throughout`, or `change`, with ge/le/gt/lt and abs_le/abs_ge comparisons. Start is pre-action t, throughout is all readings from t through endpoint t+h, and change is the signed endpoint minus start. Applied HSP/CSP are actual logged actions over t..t+h-1, not the previous active setpoint or an unapplied proposal; throughout and change refer to this action interval. They are available only for controlled zones. Zone outcomes must refer to the target. System energy is global and carries no zone attribution. A neighbor temperature difference is defined neighbor minus zone and requires an actual graph adjacency and both mappings. Outdoor difference is outdoor minus zone. A hypothesis cannot use change/throughout of its own outcome or its derived temperature gap as an eligibility condition. Missing readings, occupied endpoints for PMV, action alignment, temporal guards and eligible-window selection will be implemented in Component 3. No current step is counted as supporting evidence.

For a prediction of increase, the candidate test is observed endpoint delta >= tolerance; for decrease delta <= negative tolerance; for stable absolute delta <= tolerance. These numbers define an operational test, not a fitted thermal model. A horizon of two steps means 30 minutes. HVAC energy at observation t is the preceding interval and at t+h is the preceding interval ending there; this outcome is an endpoint interval comparison, not an integrated horizon energy forecast. Component 3 must implement this contract and appropriately handle inconclusive and conflicting observations, measurement resolution and confounding.

### Generation strategy and registry persistence

- At the first eligible step generate for all requested controlled zones with selected physical paths, in one batched call. Default maximum two proposals per zone, 15 per call, at most 12 retained per zone per episode. These are configurable design starting points rather than tuned experimental settings. A valid empty response is permitted.
- Each zone has a discrete regime signature derived from current solar bands (100/500 W/m²), outdoor-zone gap bands (-3/+3°C), wind bands (3/7 m/s), occupancy presence, occupied PMV risk, damper bands (0.3/0.9), current thermostat trigger/deadband, illuminated surface IDs and available selected families. This uses current conditions, not inferred delivered HVAC mode or a forecast. At least four steps (one hour) must elapse since the zone's last attempt before a changed signature requests generation again. Unattempted zones are prioritized; failed calls become eligible to retry after four steps. Stable regimes reuse existing definitions. No same-step retry.
- The generator validates the JSON envelope, exact keys, categories, evidence, telemetry mapping, scope, numeric bounds, horizon, condition/prediction compatibility, per-zone and total budgets. It rejects malformed output instead of silently inventing evidence. Valid objects from a partially invalid batch may be stored while failures are recorded. JSON duplicate keys/nonfinite constants are rejected. Missing physical paths are not forced.
- The Python registry creates an ID from the canonical target zone, category set, conditions and prediction; equivalent reordered conditions and reworded explanations deduplicate. It preserves the original evidence and wording. Differently parameterized predicates and competing mechanism sets can still create distinct tests. No attempt is made to infer semantic equivalence of free text.
- Each record stores exact cited RDF triples, stable ID-to-URI mapping, creation step/time, prompt and retrieval context hashes, model metadata, `unverified` status, zero support/contradiction/inconclusive counts, and empty operational evidence IDs. Generation events log requests, rejected/duplicate/accepted IDs, errors, latency, model token usage when available and response hash. Context and full response are not persisted automatically; the caller can log the supplied context and raw model exchange separately for reproducibility.
- Registry scope must uniquely identify the building/episode/run; active site is bound on first attempt, and changing site/scope requires a new registry. Atomic JSON replacement protects against partial writes, assuming one writer per episode. Records are not silently evicted. Registry cap and regime change detection are engineering heuristics; a fuller refresh/retirement policy belongs to later diagnosis/refinement. Evidence counts are never changed by hypothesis generation.

### Reproduce the mock 10:00 example without an API call

Run from repo root:

```python
import json
from pathlib import Path
from src.thermollm.kg_retriever import KGContextRetriever
from src.thermollm.hypothesis_registry import HypothesisRegistry
from src.thermollm.hypothesis_generator import HypothesisGenerator

kg = Path("environment/sinergym-source/sinergym/data/buildings/5ZoneAutoDXVAVnw_physics.ttl")
observations = json.loads(Path("examples/retrieval_step40.json").read_text())
retrieved = KGContextRetriever(kg).retrieve(
    observations, "USA_AZ_Davis-Monthan.AFB.722745_TMY3.epw", "1991-06-01T10:00:00")
mock_response = Path("examples/hypothesis_step40_mock_response.json").read_text()
# Use a fresh, episode-specific path for independent tests.
registry = HypothesisRegistry("/tmp/thermollm-example-hypotheses.json", "five-zone/AZ/example")
generator = HypothesisGenerator(lambda messages: mock_response, registry)
print(generator.run(retrieved, step=40))
print(registry.records())
```

For actual frozen-model calls, replace the mock callable with `chat_completion_adapter(client, model, **model_kwargs)` from `hypothesis_generator.py`, using the controller's configured model/client and provider-compatible limits (e.g., `max_completion_tokens` for reasoning models). The adapter requests JSON mode; malformed/incomplete output is still rejected by local validation. Configure actual generation limits and track input/output token usage in experiments. Instantiate the retriever, generator and registry once per episode.

The mock example predicts that, under strong direct solar persisting through the interval, outdoor air initially warmer than Zone 2, relaxed actual cooling setpoints and approximately unchanged occupancy, Zone 2 may warm by at least 0.2°C over 30 minutes. Its evidence cites the actual retrieved surface orientation, aperture relationship and Arizona site latitude. Shading, actual HVAC cooling and neighbor conduction are explicit competing influences. This is an illustrative test definition, not a confirmed physical effect. No EnergyPlus simulation or inference API was run for this example.

### Research validity and next steps

This component makes test creation and graph grounding inspectable and repeatable; it does not guarantee that the LLM generates useful or physically correct hypotheses. Structural checks do not establish causal importance, actual heat gains, thermal mass or achieved control improvement. We need to evaluate a live frozen model's output validity, coverage, test eligibility, reasoning quality, token/latency cost and independent historical support across buildings and weather conditions. Distinguish the contribution of retrieval, physical-context information, evidence verification and intervention-aware control with matched ablations. Hypothesis verification, diagnostic feedback, revision and closed-loop setpoint control are deliberately deferred.

Run `python -m unittest discover -s tests -v`. The tests use the actual 7,306-triple source graph and mock LLM completions, including all seven physical pathway categories and active site evidence, false citations, invalid metrics/horizons, circular tests, duplicate messages/tests, cooldown/retry, budget, scope and persistence.

## Component 3. Operational evidence extraction and deterministic hypothesis verification

### Purpose and separation of responsibilities

Python quantitatively tests the prospective conditional predictions defined in Component 2.1 against completed observations and **actually applied** HVAC actions. A support or contradiction is evidence about the prediction under its stated conditions, not proof of an individual causal mechanism. No LLM is required for verification. Component 4 interprets results separately; neither the verifier nor the diagnostic LLM writes controls or alters the static graph.

### Input and causal timing

`operational_history.py` implements a rolling buffer of 11 observations by default (current + 10 preceding 15-minute observations). Construct once per episode; call `history.observe(step, retrieved)` using the current pre-action retrieval result. It keeps the stable zone IDs, timestamp, scalar observed weather and system energy, all zone temperatures/humidity/occupancy/PMV/dampers/active setpoints, and a separate map of applied setpoints. Missing numeric data is null, not zero. For each action that the simulator or BMS confirms actually applied, call `history.record_applied(step, {zone_id:[HSP,CSP], ...})`. Never pass provisional plan values or assume that the active setpoint equals the selected action. Include actual fallback actions if they were applied. Missing action logs stay unknown. A step-t action applies to t→t+1, whereas current setpoints generally describe the preceding action. Time increments must match 15-minute step indices if both timestamps exist; observations/action entries cannot be rewritten. Frames of a later episode/site must not be mixed.

For a prediction created at step t with horizon h, first eligible evaluation occurs at step t+h. The required observation sequence is the inclusive interval t..t+h; for applied setpoints it is t..t+h-1. At decision step t+h, the current action has not been applied and is excluded even if a historical caller has already populated it. Historical windows before hypothesis creation are not retroactively counted. Windows outside retained input history are not reconstructed; the verifier should be called at every decision.

| Field/operation | Exact meaning |
|---|---|
| start | Observation at the pre-action beginning of the test |
| throughout | All readings over the test interval (actual applied setpoints exclude endpoint action) |
| change | Endpoint minus initial reading; for actual applied actions, last minus first applied pair component |
| outdoor_minus_zone | Outdoor temperature minus target-zone temperature |
| neighbor_minus_zone | Neighbor temperature minus target-zone temperature |
| HVAC energy outcome | Endpoint preceding-interval kWh minus initial preceding-interval kWh; not zone energy or total horizon energy |
| PMV | Defined for a zone only when occupancy is known and positive |
| prediction | One endpoint response, e.g. increase ≥ tolerance over two steps |

### Verification algorithm and outcome classification

`hypothesis_verifier.py` evaluates each condition using the specified statistic, comparison and threshold, storing actual samples, result and units. It then compares the observed signed endpoint change against the hypothesis. A small floating-point comparison tolerance handles representation artifacts, not sensor accuracy. Each evaluation gets a deterministic ID from hypothesis and window indices.

| Outcome | Rule | Registry effect |
|---|---|---|
| supported | Guards all satisfied; directional response reaches its expected threshold, or stable lies within tolerance | Increment support |
| contradicted | Guards all satisfied; opposite directional response reaches threshold, or a stable prediction exceeds its tolerance | Increment contradiction |
| inconclusive | Guards all satisfied, but directional change is between positive/negative thresholds | Increment inconclusive |
| ineligible | Complete required data but at least one eligibility guard fails | Increment ineligible only |
| missing_data | Missing required frames/guard data/outcome or PMV at unoccupied/unknown endpoints | Increment missing only |

Missing-data takes priority over a failed guard when both occur. No causal certainty is inferred. After an eligible evaluated window, the next eligible window must begin at or after the previous one's end, avoiding double-counting the same action transitions. They can share an endpoint; non-overlap does not establish statistical independence. Missed/ineligible windows do not consume the non-overlap interval. Idempotent per-hypothesis progress and evidence IDs prevent counting the same window twice. The registry labels initial evidence as provisional; by default three same-direction non-overlapping windows without opposing evidence are labeled supported/contradicted, both directions produce mixed_evidence, and inconclusive-only evidence is inconclusive. These are operational labels, not statistical confidence or causal confirmation; keep thresholds constant within an episode and sensitivity-test them.

### Registry and descriptive dynamics

`hypothesis_registry.py` now stores `operational_frames` (one compact snapshot per step), `verification_events` (exact condition samples, outcome endpoints/delta, disposition and reason), `verification_progress` and per-hypothesis counters. Earlier Component 2.1 JSON registries migrate additively; existing hypothesis identity and original content are unchanged. Persistence remains atomic, assumes one writer per episode, and does not silently erase evidence. History buffer is bounded but the disk-based episode audit grows with operation; full atomic JSON rewrites and long-running archive/compaction cost must be evaluated before deployment. Use actual episode/run scope and point mappings.

Python also provides `summarize_window`: per-zone temperatures, occupancy, dampers, actual HSP/CSP, target/neighbor humidity and PMV, system/weather observations, signed temperature gaps, start/end/delta, min/max, largest observed adjacent-step change and missing counts. System energy over the window sums only preceding-interval readings at t+1..t+h if all are known. These are purely descriptive values to help identify rapid transitions, lag and potentially competing conditions; they do not attribute a heat flux.

## Component 4. Evidence-guided LLM thermodynamic diagnosis and refined inference

### Role, input and output

`diagnosis_prompt.md` is a dedicated system prompt. The LLM acts as a building-physics researcher and HVAC supervisory-control diagnostician, with the future control objective of minimizing energy while maintaining occupied-zone PMV. It receives compact JSON (not an unstructured dump), with:

- The original hypothesis, exact KG citations, Python eligibility checks, observed response, status and aggregate counts.
- Up to three recent completed test windows per case, including contrasting evidence where available.
- Current rolling observations and corresponding historical frames of the cited tests, with actual action sequence aligned separately; no forecasts, future observations, proposed actions, fitted parameters, hidden simulator state or executed control recommendations.
- Deterministic window-dynamics summary for every cited test, including observed transient changes, weather, occupancy, individual and shared-system context, signed interzone gaps, actions and aggregate energy.
- An expanded target-zone KG retrieval. The optional **focus_zones** and per-call config on `KGContextRetriever.retrieve` preserve the mandatory building-wide topology and all controlled-zone observations while allocating detailed packet budget to diagnostic target zones. This exposes alternative mechanisms beyond the original hypothesis and explicitly reports pathway coverage. Prior original exact citations remain available if not part of the new slice. Normal Component 2 retrieval behavior/default prompt is unchanged.

The prompt instructs the LLM to cross-check predicted versus observed response, consider all eight categories and interacting influences (solo and interzone solar, envelope, materials, lag, gains, air exchange, shared HVAC/reheat and location/weather), rank plausible explanations by the supplied evidence, and preserve Python verdicts. Distinguish observed outcomes from physical metadata, competing interpretations and unknowns. Example: a cool adjacent zone and a shared wall make heat transfer a plausible explanation, not a measurement of interzone heat flow. Residual HVAC cooling and shading could also explain it. No invented thermal coefficients, delivered capacity, future inputs or causal claims. The original hypothesis object contract is appended to the dedicated prompt so the optional new test uses exactly the same schema.

| Diagnostic output | Purpose |
|---|---|
| hypothesis_id and evidence_ids | Trace all supplied verification windows, no cherry-picking |
| findings | 1–4 ranked explanations with category, assessment (consistent_with_data / competing_explanation / unresolved), exact KG triples and exact observations referenced by evidence ID, step, mapped metric, zone/neighbor and numeric value |
| refined_inference | Concise conditional synthesis, maximum 320 characters |
| uncertainty | Remaining competing explanations or needed discriminating evidence, maximum 220 characters |
| control_relevance | Conditional implication for future action reasoning, maximum 200 characters; no setpoint command |
| refinement | Null or one distinct prospective hypothesis object for the same zone, validated against Component 2.1 schema |

`hypothesis_diagnosis.py` applies deterministic checks to the output: requested IDs, all supplied evidence IDs, actual graph triples in expanded retrieval or original evidence, physical predicate for resolved findings, observed point mapping and exact time-window/value citations (tiny numerical representation tolerance), no endpoint applied action, null only for unresolved missing observation. It rejects invented citations or malformed outputs. This proves citation fidelity, not the semantic truth of the LLM's explanation. Invalid optional refinements are dropped with a recorded reason; valid diagnostic notes are retained separately. No original hypothesis, verification event, count or status is rewritten by the diagnostic LLM.

### Scheduling, evidence lineage and handoff

A new contradiction is eligible for immediate diagnosis. Mixed supporting/contradicting evidence is highest priority; repeated supporting/inconclusive evidence becomes eligible at two non-overlapping windows by default. At most three hypotheses per call, up to three windows each, and a per-hypothesis cooldown of four steps; previously diagnosed evidence is not repeatedly processed. All are configurable initial defaults. The diagnostic graph budget is 100,000 bytes, packet cap 20 per focused zone, total model input budget 200,000 bytes (not token counts). Lower-priority cases are deferred if budget insufficient; a single over-budget case logs a failure and retries only after cooldown. Malformed/API failures are logged with no new hypothesis; an invalid refined test does not discard a valid diagnostic note. Use provider-supported output-token configuration for live models. Evaluate prompt efficiency in future experiments.

The registry stores separate `diagnoses` and `diagnosis_events`, exact citations, source IDs, prompt/response hashes, latency/token usage when available and the new test disposition. A novel valid refined test is added with parent_hypothesis_id, source_diagnosis_id, creation step/time and **unverified** status, zero evidence counts. If the identical test already exists it is linked, not duplicated; capacity does not silently evict old tests. A refined test can be independently verified only on subsequent completed transitions, never the evidence that motivated its creation. The parent is retained for comparative support/contradiction. `registry.diagnostic_insights(zone, limit)` provides a compact read-only handoff including conditional inference, uncertainty, control relevance, source evidence, parent counts and refinement/test status. Component 5 will decide how to select and use applicable insights, not implemented here.

### Files and reproducibility

| File | Responsibility |
|---|---|
| `src/thermollm/operational_history.py` | Causal rolling observation/action alignment, metric abstraction and descriptive dynamics |
| `src/thermollm/hypothesis_verifier.py` | Deterministic prospective verification, window disposition, de-duplication and status labeling |
| `src/thermollm/diagnosis_prompt.md` | Concise evidence-grounded thermodynamic diagnostic prompt |
| `src/thermollm/hypothesis_diagnosis.py` | Diagnostic scheduling, focus KG query, structured evidence context, LLM response validation and refinement |
| `src/thermollm/hypothesis_registry.py` (updated) | Atomic operational ledger, counts, diagnostic/refinement lineage and bounded insight handoff |
| `src/thermollm/kg_retriever.py` (updated) | Optional focused retrieval and per-call budget for diagnostic alternative pathways |
| `tests/test_hypothesis_verification_diagnosis.py` | Actual five-zone graph with illustrative traces and mocked diagnostic LLM; alignment, classification, repeatability, no overlap/future leakage, citations, budget, lineage |
| `examples/verification_diagnosis_demo.py` | Reproducible 10:00–10:30 mock demonstration |

Run from repository root:

```bash
python -m examples.verification_diagnosis_demo
python -m unittest discover -s tests -v
```

Illustrative demonstration starts from the supplied real snapshot at step 40 (Zone 2 temperature 29.9998°C, strong solar, Arizona location), with hypothetical subsequent readings of 29.6°C and 29.3°C and explicitly mocked actual [12,30] setpoints. The original +0.2°C prediction under strong solar and relaxed cooling is **contradicted** by an observed -0.6998°C change in this constructed sequence. A mock diagnostic cites the actual shared interface and colder core neighbor, considers alternative explanations and appends an unverified refined conditional test restricting initial neighbor temperature gap. This validates mechanics only, not empirical building behavior, live model quality or controller performance. Existing simulator/controller/baselines remain unchanged.

Integration order for later caller, at pre-action t:
```python
# Each object created once per episode; registry path is episode-specific.
retrieved = retriever.retrieve(current_by_ref, active_epw_filename, current_timestamp)
history.observe(step, retrieved)
verification = verifier.run(history, step)
generation = generator.run(retrieved, step)
diagnosis = diagnostician.run(retrieved, history, step)
# Component 5 reads appropriate insights and selects validated actions (future work).
insights = registry.diagnostic_insights(zone_id, limit=3)
# After simulator/BMS confirms action actually applied:
history.record_applied(step, actual_applied_by_zone)
```

The live LLM diagnostic callable can use the same existing `chat_completion_adapter(client, model, **model_kwargs)` as Component 2.1. There is no new training, forecaster, calibrated thermal model or API credential requirement in the deterministic verification. No actual LLM call was made in tests; manually crafted mock responses show what the validated output contract accepts. A scientific evaluation must quantify eligible-window coverage, prospective prediction accuracy, hypothesis refinement improvements, citation/physical relevance, confounding, token cost, cross-building generalization and ultimately control outcomes. Non-overlap is not statistical independence; diagnostic consistency is not causal identification. Performance gains remain unproven.

## Component 5. Evidence-grounded qualitative action-impact assessment and control

### Research design and scope

The final supervisory LLM receives current building observations, the physical KG, rolling operational evidence and condition-relevant hypotheses/diagnoses. It optionally generates and evaluates three distinct continuous candidate [HSP,CSP] pairs per zone, then selects coordinated current actions in the **same control LLM call**. Candidate generation is dynamic and state-specific: no fixed mild/moderate/strong categories, predetermined action grid, or mandatory relax/maintain choice. The selected action is an exact evaluated pair. Candidate effects are qualitative, conditional assessments, not counterfactual simulations, calibrated predictions, measured energy savings or an MPC optimizer. No forecast, fitted thermal model, new training or additional predictive agent is introduced.

The two independent switches are deliberately orthogonal to isolate their value:

| Impact assessment | Five-step planning | Required output |
|---|---|---|
| Off | Off | Direct current pair per zone |
| On | Off (default revised) | Three distinct candidate assessments per zone; selected current pair |
| Off | On | Direct current pair plus provisional four subsequent pairs |
| On | On | Three candidate assessments, selected current pair plus provisional four subsequent pairs |

The incoming observation/graph/evidence payload and common role/goal/constraints are identical for a matched state and registry; only mode-specific instructions and output fields change. In closed-loop experiments trajectories and learned operational evidence can differ because actions differ. Do not claim identical evidence across divergent trajectories. Fixed-state comparisons can isolate prompt effects; run all four closed-loop arms with identical simulator, model, seeds, budgets, fallback and other configurations. Default revised mode is impact on, five-step off. The latter is an experimental option, not a performance claim.

### Input selection and relevance

`control_context.py` builds one structured JSON payload from the actual Component 2 retrieval, current plus last ten observed frames with actual accepted actions, and selected registry records. All controlled zones, global weather/system energy and building topology remain present. The custom PMV metadata is explicitly supplied (air temperature equals mean radiant temperature, RH 40%, air speed 0.15 m/s, met 1.1, clothing 0.5 clo in June–September otherwise 1.0); for the EnergyPlus PMV source this custom assumption block is null. PMV is defined only for occupied zones and positive PMV is warm. Action bounds and deadband accompany the input. All observations are pre-action, prior energy is preceding-interval kWh.

For each zone:

1. Retrieve up to three hypotheses, ranked by failed current guards, matching current guards, number of supported/contradicted windows, recency and stable ID. Check start and throughout guards against the current reading as a **partial relevance check**, not confirmation that future conditions will hold. Action-dependent and change guards are unknown future. Missing values are unknown. Retain contrary and inconclusive evidence, not only successes; include up to two recent eligible windows, prioritizing a contrasting result if available, with exact test conditions and observed endpoint response.
2. Retrieve up to two recent relevant diagnostics according to parent/refinement relevance. Supply ranked findings with KG and operational citations, refined inference, uncertainty, control relevance, parent support/contradiction counts, refinement status and relevant verification windows. Unverified refinements are clearly marked, never treated as learned facts.
3. Retrieve up to three completed observed one-step transitions from the episode archive where the target's actual action and both temperature observations exist. Rank on a deterministic pre-action distance using normalized temperature, outdoor-zone gap, direct solar, humidity, wind, occupancy, damper, PMV, active setpoints and neighboring temperature gaps. The fixed scales and missing-data penalties are explicit in code; default maximum distance 1.5, with preference for different actual target action pairs among eligible matches. These are relevance heuristics, not a learned similarity model or effect estimator. Each transition includes start/end zone and weather observations, neighboring temperatures, **entire recorded joint action**, observed target-temperature change and whole-system kWh at the endpoint. A missing action is not substituted. Different simultaneous actions and disturbances prevent causal comparison. No fabricated support when transitions are unavailable.
4. Build allowed per-zone references to supplied KG entity IDs, hypothesis, diagnosis, verification and transition IDs. The validator checks reference existence, not the semantic validity of a claimed interpretation. Input/response budgets are byte/character engineering caps, not tokenizer limits. A budget failure triggers logged fallback rather than silent removal of zones from the context.

The registry uses only the current episode and observations at or before the current decision; no use of future steps or previously unexecuted provisional plans. Historical similarity search is linear in the episode archive; larger buildings and long-running systems need benchmarking/indexing and eventual archive compaction. Window support/contradiction and diagnostics remain provisional observational evidence.

### Dedicated control prompt and contracts

`control_prompt.md` supplies a common concise role (constraint-aware building thermal engineer and supervisory HVAC controller), energy/occupied-PMV objective, temporal/physical context descriptions and control principles. It explicitly asks to reason about transient behavior, solar/weather, construction, inertia, adjacency, internal gains, infiltration, dampers, shared equipment, previous actions and conflicting evidence. Do not infer delivered heat from setpoint/damper, interpret aggregate energy as zone energy, or invent forecasts, numeric action outcomes or causal certainty. Prioritize timely recovery for occupied discomfort and otherwise stable low-demand actions. Consider conditional delayed consequences over 15–60 minutes while selecting a 15-minute action. Realized response must be verified with the next observations.

`control_decision.py` appends only the necessary mode-specific instructions and validates strict JSON. Common fields: `actions` (all controlled stable zone IDs mapped to one current pair), `justification` (concise summary plus allowed evidence_refs), and `coordination` (short joint-system rationale).

With impact on, require `candidate_assessments` (exactly three distinct feasible A/B/C pairs per zone, each with qualitative thermal_response, comfort_risk, relative_energy, cross_zone_effect, evidence_refs and uncertainty) and `selected_candidate` (exactly one ID per zone). The model proposes pairs itself, taking into account relevance, conditions and the other zones' intended actions; Python checks distinctness, IDs, feasible bounds and exact equality of the chosen pair to the assessed alternative. No independently simulated candidate outcomes or guarantees of joint optimality.

With five-step on, require `five_step_plan` (exactly five pairs per zone); index zero must equal the selected current pair. Remaining four pairs are provisional and are **never** applied without a new decision. With planning off, no plan field or extra future actions are permitted. With impact off, no candidate fields are permitted. All four modes require the same action bounds and strict output schema. The experiment may use continuous numeric pairs (no rounding to a fixed action grid). Default HSP range [12,23.25], CSP [23.25,30], strict HSP<CSP and configurable minimum deadband 0.25°C for revised arms. Setting THERMOLLM_MIN_DEADBAND=0 matches the legacy strict inequality convention. Do not change this between ablation arms. The parser refuses nonfinite values, booleans, duplicate JSON keys/pairs, missing/extra zones, invalid evidence refs, invalid bounds, inconsistent selection, invalid future plan or unexpected output fields. No silent clipping, no second control call or re-request on failure.

### Runtime integration with the existing controller

`revised_runtime.py` connects all Components 1–5 to the existing `src/thermollm/controller.py` simulation loop when explicitly enabled. The default legacy script remains unchanged in its control method, five-step output contract, and baseline run naming. The existing EnergyPlus/Sinergym dependencies are still required for an actual run. The new opt-in bridge uses the actual active EPW path obtained after env.reset(), exact KG zone labels mapped to actual controller order, and a fresh run-scoped registry. It fails setup if the site/zone mapping is not compatible. The currently integrated executable still has the original five-zone environment ID, zone names, action order, and runperiod; cross-building executable adaptation/evaluation is not claimed. The generic retrieval, hypothesis, evidence and decision modules are zone-ID based.

At pre-action t: retrieve KG, observe current, verify completed windows, run hypothesis generation/diagnosis only when due, retrieve applicable context, request **one** control completion (both impact and final selection in that call), validate, execute first pair. Separate earlier generation/diagnosis calls can occur when due; this is not a claim that the entire framework has only one call at every step. A control API error, context-budget/validation error or incomplete response triggers existing rule-based PMV-aware fallback (with the same revised action constraints), without re-request. If API disabled the deterministic fallback runs and no auxiliary API calls occur. Record the actual Sinergym-reported action vector only when a completed nontruncated transition increments the timestep; the underlying environment's `info["action"]` reports its accepted command, not independently metered delivered thermal energy. No-transition truncated calls are not counted as completed revised control steps. Actual logged fallback actions are eligible operational evidence. At final successful transition the endpoint is verified without generating a new action. Time/alignment errors are explicit; no fabricated action or history values.

The runtime writes the episode hypothesis_registry.json, retains exact control prompts/raw responses/structured assessments in existing llm_prompt_io.jsonl, and writes auxiliary_llm_io.jsonl with exact hypothesis/diagnostic prompts, raw output, errors, usage metadata and latency, independently of the control-call log. The performance JSON contains revised flags, registry and log paths, separate auxiliary usage and all known input/output token counts and configured-rate costs. The legacy operational summary still measures **control calls only**; use revised_framework for end-to-end overhead, treating unknown costs as unknown. Same model/client and configured model settings for all calls. Raw logs can contain building telemetry and should be stored appropriately. Default output-token limit is the existing AGENT_MAX_TOKENS setting, not a guarantee of a complete response; especially benchmark 15-zone impact output.

### Run commands

From repository root with the original Sinergym/EnergyPlus environment, model credentials and dependencies configured (existing source defaults select the five-zone Arizona test):

```bash
# Revised main method: explicit impact, current action only
THERMOLLM_REVISED=1 THERMOLLM_ACTION_IMPACT=1 THERMOLLM_FIVE_STEP_PLAN=0 python src/thermollm/controller.py
# Direct action ablation (same context, no candidate field)
THERMOLLM_REVISED=1 THERMOLLM_ACTION_IMPACT=0 THERMOLLM_FIVE_STEP_PLAN=0 python src/thermollm/controller.py
# Explicit impact and five-step planning
THERMOLLM_REVISED=1 THERMOLLM_ACTION_IMPACT=1 THERMOLLM_FIVE_STEP_PLAN=1 python src/thermollm/controller.py
# Direct action with five-step planning
THERMOLLM_REVISED=1 THERMOLLM_ACTION_IMPACT=0 THERMOLLM_FIVE_STEP_PLAN=1 python src/thermollm/controller.py
# No API smoke run; exercises bridge and deterministic fallback
THERMOLLM_REVISED=1 USE_LLM_API=0 MLFLOW_ENABLED=0 DEBUG_PRINT=0 python src/thermollm/controller.py
# Legacy default
python src/thermollm/controller.py
```

Optional env overrides: THERMOLLM_PHYSICS_KG (validated building TTL), THERMOLLM_MIN_DEADBAND, THERMOLLM_CONTROL_CONTEXT_BYTES. These are global for revised arms. Standard original model/credentials settings still apply. Keep all constants, seeds and episode lengths fixed for comparison.

### Files and tests

| File | Responsibility |
|---|---|
| `src/thermollm/control_prompt.md` | Shared evidence-grounded control role, goal and physical/temporal reasoning instructions |
| `src/thermollm/control_context.py` | Current guard checks, bounded hypothesis/diagnosis retrieval, similar actual transitions, common context and reference IDs |
| `src/thermollm/control_decision.py` | Independent flags, mode-specific prompts, strict JSON validation and current/provisional plan contract |
| `src/thermollm/revised_runtime.py` | End-to-end orchestration, zone mapping, actual action alignment and auxiliary model logging |
| `src/thermollm/controller.py` (updated) | Opt-in execution path retaining original control, fallback, monitoring and reporting |
| `tests/test_control_component.py` | Four switches, identical context, strict candidate/plan/reference/deadband checks, completed transitions, runtime mapping and auxiliary log |
| `examples/control_step40_demo.py` | Mock example on actual graph and supplied 10AM snapshot, with both independent switches |

```bash
python -m examples.control_step40_demo
python -m examples.control_step40_demo --direct --five-step
python -m unittest discover -s tests -v
```

The demonstration compiles the actual 7,306-triple graph and uses the supplied 10:00 observation, e.g. Zone 2 is occupied with PMV +1.376. It validates manually constructed mock candidate assessments and action pairs. The example is not an LLM-generated optimal action or an executed EnergyPlus result. No full simulator/live model call was performed in the test environment; the executable integration is syntax-checked, the bridge is tested with real KG plus illustrative traces and mocked API responses. Before experimental claims, run the simulator smoke test in the existing EnergyPlus environment, check time/active-setpoint mapping, verify actual model output validity, evaluate action ranking usefulness and performance, cost, latency and cross-building portability. No forecast, fitted model or causal counterfactual guarantee is added. The implemented research method still needs controlled ablations and statistical evaluation.


## Component 6: Final-controller context ablations

### Purpose and experiment design

The three revised ThermoLLM variants isolate the marginal value of direct KG and raw recent operational history at the **final control LLM**. They retain the same upstream KG retrieval, hypothesis generation, registry, Python verification, LLM thermodynamic diagnosis and refined inference. All variants receive current observed state, active setpoints, weather, comfort/occupancy and control constraints. They share the same action bounds, fallback, model configuration, and independent future action-impact and five-step planning switches.

| Final LLM context | Revised (full) | Revised without direct KG | Revised without direct KG or history (insights only) |
|---|---|---|---|
| Current observations and action constraints | Yes | Yes | Yes |
| Retrieved physical KG and explicit graph evidence | Yes | No | No |
| Rolling operational frames and actual comparable transitions | Yes | Yes | No |
| Conditional hypotheses and applicability checks | Yes | Yes | Yes |
| Diagnostic findings and refined inference | Yes | Yes | Yes |
| Verification evidence | Detailed | Detailed, without direct graph citations | Summarized outcomes only |

These are **final-input ablations**, not removal of KG/history from the entire research pipeline. The reduced variants intentionally retain derived physical/operational knowledge, including quantitative findings when relevant. The insights-only variant is not an observation-free or history-free system: current measurements remain essential for safe feedback control and upstream learning still consumes completed operational history. No future measurements are introduced.

### Run each separate version

From the repository root in the existing configured Sinergym environment:

```bash
python src/thermollm/controller_revised.py
python src/thermollm/controller_revised_no_direct_kg.py
python src/thermollm/controller_revised_insights_only.py
# Example: disable impact assessment and five-step planning independently
THERMOLLM_ACTION_IMPACT=0 THERMOLLM_FIVE_STEP_PLAN=0 python src/thermollm/controller_revised_insights_only.py
```

Each entry point explicitly enables revised execution and sets its own context variant. Alternatively use the shared controller with THERMOLLM_REVISED=1 and THERMOLLM_CONTROL_CONTEXT=full, no_direct_kg or insights_only. The legacy default remains unchanged. The variant is recorded in revised run names, step/prompt logs and reports. The two independent decision switches permit four settings within each variant (12 combined configurations); keep both switches identical across the three arms when evaluating context alone.

### Implementation

| File | Responsibility |
|---|---|
| `src/thermollm/controller_revised.py` | Full revised controller entry point |
| `src/thermollm/controller_revised_no_direct_kg.py` | No direct graph entry point |
| `src/thermollm/controller_revised_insights_only.py` | No direct graph or raw history entry point |
| `src/thermollm/control_context_variants.py` | Deterministic context projection, nested evidence filtering and permitted reference reconstruction |
| `src/thermollm/control_context.py` | Variant-aware context construction before byte-budget checks; skip comparable transition selection in insights-only |
| `src/thermollm/control_decision.py` | Select final-control prompt by variant and retain common validation/decision switches |
| `src/thermollm/control_prompt.md` | Existing full context prompt |
| `src/thermollm/control_prompt_no_direct_kg.md` | Reason using current observations, operational transitions and derived insights; do not assume access to geometry or graph facts beyond the supplied insights |
| `src/thermollm/control_prompt_insights_only.md` | Use current observations and conditional hypotheses, summarized verification and diagnostics; acknowledge unsupported recent trends and action effects |
| `src/thermollm/controller.py` | Common runtime, environment selection and experiment provenance |
| `tests/test_control_context_variants.py` | Context isolation, current-value preservation, nested leakage, reference validation, prompt switches and entry points |

The reduced projections preserve zone identifiers for actuation but remove graph facts, paths, site graph IDs and sensor graph bindings. They also strip supporting graph citations from hypothesis/refinement tests and diagnostic findings. In no-direct-KG, raw observed histories and comparable transitions remain, but explicit graph-selected neighbour lists are omitted. In insights-only, raw rolling frames, comparable transitions, per-window time-series samples and observation citations are omitted. Verification summaries retain status, tested metric/direction, observed aggregate change, horizon and guard outcome. Derived claims are not newly verified merely because they are present in the context; confidence, applicability and competing explanations remain important. The projection does not mutate the registry.

### Evaluation and limitations

Compare matched model settings, initial conditions, weather, occupancy, baseline action constraints, flags, history length and episode duration. Record occupied PMV violations, HVAC energy, action validity, fallback rates, tokens, latency and variability. Closed-loop treatments will naturally produce different histories and actions; a separate same-state replay comparison can isolate prompt effects. The current design tests whether explicit direct information adds value beyond the evidence-grounded inference layer, not whether the graph improves total performance relative to a graph-free controller. For the latter, a separately matched upstream KG-free or alternative representation baseline is necessary.

Run `python -m unittest discover -s tests -v` for regression tests. The context tests use the actual graph and an illustrative completed transition trace, with mocked model outputs. They test input contracts, not operational superiority. Full EnergyPlus and live LLM testing remains necessary.

## Change log

### Component 1
- Added automated static physics KG builder, geometry operations, ontology, validator and regression checks.
- Generated the new five-zone graph and validation report with 14 climate options.
- Added installation and reproducibility instructions and linked this document from README.
- No new LLM prompts or runtime control behavior are implemented in this commit. Next: agree on retrieval rules and hypothesis-generation schema, then integrate them with the new graph.

### Component 1.1
- Added `kg_physics_shapes.ttl` with 17 targeted node shapes and reusable helper constraints to validate the physical ontology.
- Integrated mandatory custom Meta-SHACL and data validation into the builder and standalone validator, while retaining optional official Brick 1.4 validation.
- Expanded `test_kg_component.py` with positive and corrupted-data validation cases; made malformed numeric data produce a readable validation error.
- Updated `requirements-kg.txt` to identify pySHACL as required for the custom profile and brickschema as the source of the optional official ontology.
- Regenerated the validation report with both conformance results and artifact hashes; confirmed the five-zone graph itself is unchanged.
- Next component: condition-aware graph retrieval, based on the validated static graph. No runtime LLM or control changes were made.

### Component 2
- Implemented deterministic, cached condition-aware retrieval and compact provenance-linked JSON.
- Added a reproducible 10:00 snapshot, standalone CLI/API and regression tests.
- Documented the retrieval features, default thresholds, budget, audit output, real-building prerequisites and research limitations.
- Next: discuss and implement KG-grounded hypothesis generation and the initial hypothesis registry. No LLM, memory, history verification, control or simulator code was changed.

### Component 2.1
- Added the eight-category hypothesis prompt, deterministic output contract, frozen-model adapter, condition-triggered generator and episode-specific persistent registry.
- Added the graph-grounded 10:00 mock example and regression tests.
- Kept the prior controller, KG and retrieval unchanged. No live LLM experiment, verification, diagnosis or action selection was implemented.
- Next: align rolling operational transitions and evaluate eligible hypothesis tests (Component 3).

### Components 3 and 4
- Added causal history/action alignment, deterministic conditional hypothesis verification, non-overlapping prospective tests and auditable evidence ledger.
- Added dedicated evidence-grounded diagnostic prompt, focused KG enrichment, descriptive dynamics, citation checks, diagnosis scheduling and version-linked refined hypotheses.
- Added mock example and automated regression tests, with original controller and KG source unchanged.
- Next: discuss Component 5 (future action-impact assessment and supervisory decision).

### Component 5
- Added condition-relevant operational evidence retrieval, dedicated control prompt, independent impact and five-step switches, and strict action/plan validation.
- Connected the revised framework to the original five-zone Sinergym executable via explicit opt-in runtime, with original fallback and separate auxiliary call logging.
- Added actual-graph mock control example and all-mode regression tests.
- Next: run full simulator smoke tests, matched ablations and cross-building evaluation (Component 6).

### Component 6: Context ablation implementation
- Added three separate executable controllers and variant-specific final-control prompts.
- Added deterministic context reduction, evidence/reference checks and run provenance.
- Added six regression tests for context isolation and independent decision switches.
- Next: matched simulator experiments, live model smoke tests and cross-building evaluation.

### Prompt and occupancy corrections for revised controllers

- `controller.py` restores actual zone occupancy counts from the pre-action observation after the legacy adapter. Missing, negative or nonfinite counts yield unknown occupancy and PMV. Zero masks PMV. The original controller retains binary occupancy. Use the same revision across all three arms because this change affects verification guards and transition matching.
- `hypothesis_prompt.md` specifies generation instructions. `diagnosis_prompt.md` retains required evidence IDs. The new `hypothesis_contract.md` defines the shared fields for new tests and optional refinements. Both Python builders use `hypothesis_contract()` in `hypothesis_generator.py`, which adds the predicate lists from `hypothesis_schema.py`. Keep the contract file alongside the prompts when deploying. Diagnosis no longer depends on a specific phrase in the generation prompt.
- All three control prompts prioritize current measurements when insights conflict. In explicit impact mode `control_decision.py` asks for insufficient evidence when cross-zone interactions lack support. This is a prompt instruction, not an additional validation rule.
- Before comparing runs, inspect occupancy counts, accepted hypotheses, diagnostic citations and fallback rates on Katana. Earlier test results predate these edits.

### Hypothesis prompt ranking presentation
- Removed numerical retrieval priorities only from the hypothesis LLM projection and ordered pathways by zone, family and anchor. Retained the original retrieval results and audit. Updated the hypothesis prompt and regression tests; corrected the escaped quotation in the action-impact prompt without changing its intended text.

### Final-control evidence glossary and independent judgment

- Updated `control_prompt.md`, `control_prompt_no_direct_kg.md` and `control_prompt_insights_only.md` with identical registry status semantics matching `hypothesis_verifier.py`: unverified, inconclusive, provisionally_supported, supported, provisionally_contradicted, contradicted and mixed_evidence. The default repetition threshold is three eligible supporting or contradicting windows with no opposite votes; any support and contradiction coexistence is mixed evidence. Missing/ineligible events do not vote. The prompts distinguish aggregate statuses from individual window outcomes and explain min_change, condition checks, and the observational limitations of the evidence.
- Each prompt explains H_ hypothesis IDs, E_ verification event IDs, D_ diagnosis IDs, parent/refinement links, findings, refined inference, uncertainty and control relevance. T_ comparable transition IDs are described only in the full and no-direct-KG variants; direct graph references are described only in the full variant. New refined tests require their own prospective evidence.
- The controller must independently assess available observations and physical principles, using only the directly available KG/history for its variant. Registry evidence and diagnostic interpretations are optional aids; the controller may disregard an inapplicable insight and return empty evidence references. Ranking, repeated support and diagnostic language do not establish causal importance or mandate an action. This is an instruction-level change, not a guarantee of unbiased behavior.
- No changes to context retrieval/projection, verification thresholds, diagnosis, runtime, action-impact mode, five-step planning, fallback or output schema. Regression tests assert the glossary and independent judgment instructions are included for all three prompt variants and both mode switches. Live performance remains to be evaluated.
