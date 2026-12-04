


## Tools (13)

| Tool | Arguments | Returns |
|---|---|---|
| calculate_transport_co2 | output = totals, by_zone, by_task, internal_vs_borrow; road_part (optional) | Fuel and CO2 of the transport stage |
| calculate_compaction_co2 | output = totals, by_zone, by_task, cut_vs_fill; road_part (optional) | Fuel and CO2 of the compaction stage |
| calculate_excavation_co2 | output = totals, by_zone, by_task, by_mode; road_part (optional) | Fuel and CO2 of the excavation stage |
| get_project_total_co2 | none | Fuel, CO2 and share of each stage, project total |
| compare_stages | none | Stages ranked by CO2, dominant stage, ratio of transport to compaction plus excavation |
| identify_hotspot | stage = total, transport, compaction, excavation | Road part with the highest CO2 and all road parts ranked |
| rank_roadparts | none | All road parts ranked by total CO2 with shares, top two, share of the top two |
| run_sensitivity | stage, param, delta_pct | Change of CO2 and fuel for one parameter change |
| run_sensitivity_sweep | stage, delta_pct = 10, mode = increase, decrease, both | All parameters of the stage ranked by CO2 impact |
| run_favourable_sweep | stage, magnitude_pct = 10 | Parameters ranked by CO2 saving, each changed in its favourable direction |
| run_combined_sensitivity | stage, param_1, delta_pct_1, param_2, delta_pct_2 | Combined change of CO2 and fuel |
| best_reduction_across_stages | magnitude_pct = 10 | Parameter and stage with the largest CO2 reduction |
| validate_graph_readiness | none | Counts of required property values in the graph |

Sensitivity parameters: transport RoundTrip_m, SpeedLoaded_mps, SpeedEmpty_mps, LF_Loaded, LF_Empty, FuelRate_Lph, Capacity_m3; compaction Passes_N, Speed_kmh, LF, FuelRate_Lph, Width_m, Thickness_mm; excavation LF, FuelRate_Lph, Cycle_min, Bucket_m3.

Favourable direction: decrease for FuelRate_Lph, LF, LF_Loaded, LF_Empty, RoundTrip_m, Passes_N, Cycle_min; increase for SpeedLoaded_mps, SpeedEmpty_mps, Speed_kmh, Capacity_m3, Width_m, Thickness_mm, Bucket_m3. Ties are broken in a fixed order (FuelRate_Lph, RoundTrip_m, Passes_N, LF, LF_Loaded, LF_Empty, SpeedLoaded_mps, SpeedEmpty_mps, Speed_kmh, Capacity_m3, Width_m, Thickness_mm, Cycle_min, Bucket_m3).

## Agents

| Agent | Tools |
|---|---|
| EarthworkSupervisor (M1, M1b) | validate_graph_readiness; hands off to the five specialists |
| TransportAgent | calculate_transport_co2 |
| CompactionAgent | calculate_compaction_co2 |
| ExcavationAgent | calculate_excavation_co2 |
| AnalystAgent | get_project_total_co2, compare_stages, identify_hotspot, rank_roadparts |
| SensitivityAgent | run_sensitivity, run_sensitivity_sweep, run_favourable_sweep, run_combined_sensitivity, best_reduction_across_stages |

- M3 (no supervisor): AnalystAgent is the entry agent with its four tools plus validate_graph_readiness and hands off to Transport, Compaction, Excavation and Sensitivity agents.
- M4 (single agent): one agent (EarthworkAgent) with all 13 tools.
- Every agent prompt ends with the shared scope and output rules in `src/ekgmas/core/shared_rules.py`.

## Calculations

Emission factor: `DieselEF_kgCO2_per_L` from the project property set (2.6 kg CO2 per litre in the model). The value 2.6 is used only if the graph has none. CO2 = fuel × emission factor.

- Transport: trips = ceil(loose volume / capacity) for an active task; one-way distance = round trip / 2; fuel per trip = fuel rate × (loaded load factor × one-way distance / loaded speed + empty load factor × one-way distance / empty speed), speeds in m/s and time in hours; fuel = trips × fuel per trip.
- Compaction: productivity = width × speed × thickness / passes (m3/h, speed in km/h, thickness in mm); time = treated volume / productivity; fuel = fuel rate × load factor × time. Only active tasks are used.
- Excavation: bucket passes = cut bank volume / bucket capacity; work time = passes × cycle time / 60; total operating time = work time / (work share of time); the time of each mode (idle, move, work) follows from its share; fuel of a mode = fuel rate × (mode power share) × load factor × time of the mode; fuel = sum of the three modes.
