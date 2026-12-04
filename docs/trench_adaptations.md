# Adaptations for the trench project

The trench project (36 trench zones, excavation and transport only, one excavator and two dump trucks) was run with a separate copy of the system, which is released in the folder `trench/`. The main system in `src/` and the evaluation of the road corridor were not changed for it.

## Unchanged

- The IFC schema and the property sets.
- The IFC-to-graph conversion (`ifc_to_graph/ifc_to_neo4j.py`).
- The agents, the router structure, the splitter, the tool set, the scope and output rules, and the model settings (gpt-4o-2024-08-06, temperature 0.0).

## Five adaptations of the agent tools

The labels and the structure of the trench model differ from those of the road corridor. Five small changes were made in the trench copy.

| No. | Road corridor model | Trench model | Adaptation |
|---|---|---|---|
| 1 | Transport tasks are named `TT_INTERNAL_...` and `TT_BORROW_...` | Transport tasks are named `TT_S4-301`, without a type word | The transport query accepts any task name with the prefix `TT_` |
| 2 | The task type (Internal or Borrow) comes from the task name | No such word in the name | The task type is labelled Transport |
| 3 | All three stages have tasks | The model has no compaction task | A stage without a task is reported as not present in the model (status `not_found` for the stage tool), not as zero. Project totals count it as zero. |
| 4 | One hauler is assigned to each transport task | Two identical dump trucks (`HAULER_01`, `HAULER_02`) are assigned to every transport task | The trips of a task are calculated once from its loose volume and the truck capacity and are shared by the two trucks. Without this change the trips would be counted twice (762 instead of 381). |
| 5 | A zone is a road part and "cut" refers to the soil cut that is compacted | A zone is a trench and "cut" refers to the excavation | The words "trench" and "cut" are read as road part and excavation |

## Reference and scoring

- The reference values are computed independently from the trench IFC file (`m0_reference/m0_trench.py` in the folder `trench/`).
- The 22 trench queries, their references and the scoring script are in the folder `trench/`. The scoring rules are those of the main evaluation.
