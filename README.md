# EKG-MAS: IFC-based earthwork knowledge graph and multi-agent LLM framework for carbon calculation

Code, data and raw results for the article "IFC-Based Knowledge Graph-Augmented Multi-Agent LLM Framework" (Automation in Construction, revised submission).

The framework converts an enriched IFC4X3 earthwork model into a Neo4j knowledge graph and answers natural-language questions on the fuel use and CO2 emissions of excavation, transport and compaction. Query splitter, keyword router, LLM supervisor and five specialist agents call deterministic tools that read the graph with Cypher queries.

Release: `v2.0-revision` (tag)

## Repository structure

| Path | Content |
|---|---|
| `data/ifc/` | Evaluation model `Final_Enriched_IFC_Evaluation.ifc` (SHA-256 `98dbd57cf6e55bb1329b090a2c46d02a0b9337f6efedbdd498a0c8ee25b23973`) |
| `data/queries/` | The 62 evaluation queries (`dev_62.json`) |
| `data/ground_truth/` | Reference values of the 62 queries (`gt_dev_62.json`) |
| `enrichment/` | Bonsai scripts 00 to 05 that add the zones, tasks, resources and custom property sets to the IFC model. Script 01 reads the zone quantities from `earthwork_zone_template.csv` in the same folder; set `CSV_PATH` in the script to this file. |
| `ifc_to_graph/` | `ifc_to_neo4j.py`, the conversion of the IFC file to the Neo4j graph |
| `src/ekgmas/` | Agents (`agents/`), settings and shared prompt rules (`core/`), IFC validation checks (`validation/`) |
| `config/` | One YAML file per configuration (`configs/`), `settings.yaml`, prompts, and the descriptions `router_rules.md`, `tool_definitions.md`, `cypher_templates.md` |
| `m0_reference/` | M0, the independent reference computed directly from the IFC file with IfcOpenShell (`M0_Ground_Truth.ipynb`, `m0_new_queries.py`) |
| `evaluation/` | Scoring (`score_runs.py`, `key_fields.py`, `manual_judgements.json`) |
| `results/raw_logs/` | Raw logs of every run (three rounds, 62 queries) for each configuration |
| `results/scores/` | Per-run scores |
| `docs/` | IFC extension table (`IFC_extensions.xlsx`), `trench_adaptations.md` |
| `trench/` | Second project (trench excavation): system copy, queries, references, scoring, raw logs |
| `first_submission/` | Files of the first submission |
| `FREEZE_MANIFEST.json` | File names and checksums of the evaluated version |

## Requirements

- Python 3 with the packages in `requirements.txt` (`pip install -r requirements.txt`)
- A running Neo4j instance
- An OpenAI API key (gpt-4o-2024-08-06 was used)
- Copy `.env.example` to `.env` and fill in `OPENAI_API_KEY`, `NEO4J_URI`, `NEO4J_USER` and `NEO4J_PASS`. The `.env` file is not part of the repository.

## Reproduce

1. **Build the graph.** Start Neo4j and run `python ifc_to_graph/ifc_to_neo4j.py`. The script loads `data/ifc/Final_Enriched_IFC_Evaluation.ifc`, clears the database, writes the graph and checks that the required property values are present as `NominalValue` nodes.
2. **Run a configuration.** For example `python run_experiment.py --config M1 --queries dev_62 --repeats 3`. The raw logs are written to `results/raw_logs/<config>/dev_62/round<k>/`. `run_all.py` runs the configurations in sequence; see the header of the script.
3. **Score.** `python evaluation/score_runs.py --config M1 --queries dev_62` reads the raw logs and the references and writes the per-run scores to `results/scores/`. The scoring can be repeated without running the systems again.
4. **Reference values.** The references of the 62 queries are in `data/ground_truth/gt_dev_62.json`. They were computed by M0, which shares no code with `src/`. `M0_Ground_Truth.ipynb` runs in Google Colab: upload `data/ifc/Final_Enriched_IFC_Evaluation.ifc` when asked.

The language model is not deterministic and no sampling seed was set. A new run can therefore differ slightly from the released logs.

## Configurations

| Config | Description |
|---|---|
| M1 | Full framework: graph, splitter, router, supervisor and specialist agents |
| M1b | M1 with the router switched off |
| M2 | No graph and no router: the agents read the IFC file with generic IfcOpenShell tools |
| M2b | M2 with a data dictionary of the model in the instructions |
| M3 | Graph and tools, no supervisor |
| M4 | Graph and tools, one agent with all tools |
| M5 | Language model only |
| M2_t20, M2b_t20 | Re-run of the queries of M2 and M2b that reached the turn limit, with 20 turns instead of 10 |

Settings of all configurations: gpt-4o-2024-08-06, temperature 0.0, 8,192 output tokens, 10 tool turns, no sampling seed, three rounds in the same query order (186 runs per configuration).

## Trench project

`trench/` contains the system copy, the 22 queries, the references, the scoring script and the raw logs of the second project. `docs/trench_adaptations.md` lists the five adaptations of the agent tools. Only M1 was run on this project. See the README notes in that folder for the run commands.

## Notes on the released files

- The prompts of the supervisor and the M2 agents are released verbatim. They contain the original project name.
- The text returned by router rule 10 (definition of the load factor) was revised for the release. The raw logs of that query contain the original wording.
- The log fields `routed_agents_legacy_inferred` and `functions_called_legacy_inferred` are labels inferred from the output type; they do not record the real handoffs.
- `FREEZE_MANIFEST.json` lists the checksums of the evaluated files. Some files were edited for the release without changing the calculation: comments and docstrings, the text returned by router rule 10, the default path of the IFC file, and the removal of an unused backend. Their checksums differ from the manifest.
- `first_submission/` holds the files of the first submission. They are not used by the current code.

## Citation

`<Full citation, to follow after acceptance>`

## License

See `LICENSE`.
