# ThermoLLM methodology and implementation record

This is the living design and implementation record for the revised ThermoLLM research framework. Update it whenever a component is implemented or changed. The existing controller remains available for comparison with the revised framework.

## Research objective and roadmap

ThermoLLM is a supervisory multi-zone HVAC controller that uses a frozen LLM and building-specific knowledge to balance occupied-zone thermal comfort (PMV) and energy consumption. The revised research question is whether explicitly connecting building physics to recent operational evidence improves thermal reasoning and control, and whether the same mechanism transfers across buildings.

The agreed sequence is:

| Component | Status | Responsibility |
|---|---|---|
| 1. Static building physics knowledge graph | Implemented and verified on the five-zone building | Provide traceable physical facts and topology for reasoning |
| 1.1. Formal physical ontology validation | Implemented and verified | Validate the project-specific physical ontology using SHACL alongside the standard Brick ontology |
| 2. Context-driven KG retrieval and hypothesis generation | Planned | Extract condition-relevant spatial and equipment paths; generate falsifiable hypotheses |
| 3. Operational evidence extraction and hypothesis verification | Planned | Align applied actions and observed transitions, compute evidence and compare predictions |
| 4. Discrepancy diagnosis, refined inference and hypothesis registry | Planned | Track competing explanations, evidence, uncertainty and revised hypotheses |
| 5. Action-impact assessment and supervisory decision | Planned | Select a feasible control plan based on current evidence; execute first step and repeat |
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
