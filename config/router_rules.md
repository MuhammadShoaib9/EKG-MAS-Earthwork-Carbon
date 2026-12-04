# Router rules and splitter (M1, M1b uses the same code with the router switched off)


Questions are written to lower case. The rules are tested in the order listed and the first match is used. No scoring is used. If no rule matches, or a rule returns nothing, the question goes to the LLM supervisor with its five specialist agents. The router makes no LLM call.

## Splitter

1. A blank line separates questions.
2. Rule split: a question is split at "and also", unless it contains a joint word (combined, together, simultaneously, side by side).
3. LLM split: used only when two or more stage names (transport, compaction, excavation) appear in a comma list and no joint word or "which stage" is present. The LLM returns a JSON array of 1 to 6 questions. If splitting fails, the question is kept whole.
4. The splitter is active in the configurations with `splitter: rule_llm` in `config/configs/`.

## Rules

| No. | Rule | Trigger | Action |
|---|---|---|---|
| 1 | Road part check | A road part ID (`RP_xxxx_yyyy`) in the question. With a stage and a plain total request, the total of that road part is returned. | Unknown ID or no task of that stage: status `not_found`. Valid: total of that road part. |
| 2 | Premise | Question starts with since, because, given (that), assuming or as | LLM supervisor |
| 3 | Multi-request | "also" | LLM supervisor |
| 4 | Graph validation | "validate" and "graph" | Graph validation tool |
| 5 | Share of total | percentage, percent or share, with a stage word, total / project / whole, and CO2 | Project total (with stage shares) |
| 6 | Per task | per task, by task, task-level or each task, with a stage word | Task-level result of the stage |
| 7 | Group comparison | compare + cut + fill; compare + borrow + internal. The variant "borrow", "internal" and "fuel" together is tested after rule 13 in the code. | Cut vs fill (compaction); internal vs borrow (transport) |
| 8 | Driver | "critical driver", "most critical" or "varied by", with a stage word | Two-sided parameter sweep of the stage |
| 9 | Combined change | combined, simultaneously, together or both, with a stage word and at least two parameter changes with a percentage | Combined sensitivity tool |
| 10 | Definition | "what is", "define" or "explain" with "load factor" | Fixed definition text (with the sensitivity result when the question also asks one) |
| 11 | Cross-stage reduction | "across all three stages" with largest or greatest and reduction | Best reduction across stages (10 %) |
| 12 | Sensitivity | a sensitivity word (see below) with a stage word | Single change, sweep, or favourable sweep |
| 13 | Road part views | side by side, for each roadpart; rank all roadparts, top two, more than half; lowest with hotspot or highest | Road part stage table; road part ranking; lowest vs hotspot |
| 14 | Stage comparison | combined with compaction, excavation and transport; which stage; contributes the most with stage | Stage comparison tool |
| 15 | Hotspot | hotspot, highest, biggest or dominant zone | Hotspot tool (stage from the question, otherwise total) |
| 16 | Stage or project total | a stage word, a project word, or an overall fuel/CO2 request; output type from the wording | Total tool of the stage, or project total |
| - | Fallback | no rule matches | LLM supervisor with five specialists |

## Stage keywords (`_infer_stage`, tested in this order)

1. Project: project, grand total, all stages, overall, whole project, total project. Gives a project total only if no stage word (transport, compaction, excavation, borrow, internal) is present.
2. Transport: transport, haul, hauling, borrow, internal, scraper, tt_, loaded speed, empty speed, empty return, round-trip, round trip, capacity.
3. Compaction: compaction, compact, roller, passes, cut, fill.
4. Excavation: excavation, excavate, exc_, bucket, idle, move, work mode, mode, excavator, cycle.
5. Total: total co2, total fuel, co2 totals.

## Output type words (`_infer_output`)

- side by side, all three stages: road part stage table
- per task, by task, task-level: by task
- fuel split, by mode, idle, or move together with work: by mode (excavation)
- by roadpart, per roadpart, by zone, per zone: by zone
- internal and borrow: internal vs borrow
- cut and fill: cut vs fill
- otherwise: totals

## Sensitivity words (rule 12)

what if, sensitivity, sensitive, impact, increase, decrease, reduce, reduction, change, affect, rise, drop, cut, improve, benefit, avoided, perturbation, varied, fall, rose, raise, lower, decline.

- A question with "rank", or "which" together with sensitive, greatest or critical, gives a sweep. "improved", "saving", "reduction" or "benefit" gives the favourable sweep. "±", "+/-" or "perturbation" gives the two-sided sweep.
- Otherwise the first matching parameter keyword of the stage is used (table below). If none matches, a sweep with the stated percentage is returned.

## Parameter keywords

| Stage | Keyword | Parameter |
|---|---|---|
| Transport | round-trip, round trip, roundtrip, haul distance, distance | RoundTrip_m |
| Transport | loaded speed | SpeedLoaded_mps |
| Transport | empty return speed, empty speed | SpeedEmpty_mps |
| Transport | loaded load factor, loaded lf, load factor | LF_Loaded |
| Transport | empty load factor, empty lf | LF_Empty |
| Transport | fuel rate, fuelrate | FuelRate_Lph |
| Transport | capacity | Capacity_m3 |
| Compaction | passes, pass | Passes_N |
| Compaction | roller speed, speed | Speed_kmh |
| Compaction | load factor | LF |
| Compaction | fuel rate, fuelrate | FuelRate_Lph |
| Compaction | width | Width_m |
| Compaction | thickness | Thickness_mm |
| Excavation | load factor | LF |
| Excavation | fuel rate, fuelrate | FuelRate_Lph |
| Excavation | cycle | Cycle_min |
| Excavation | bucket | Bucket_m3 |

## Direction of a percentage change (`_parse_delta`)

- No percentage in the question: 10 %.
- A percentage with a minus sign is used as written.
- Speed with improve, improved, improving or benefit: increase.
- Load factor with improve, improved, improving, better scheduling, avoided or avoid: increase.
- Increase words: increase, increases, increased, rise, rises, rose, raised, raising, raise, higher.
- Decrease words: cut, cuts, reduced, reduce, reduces, reduction, decrease, decreases, decreased, drops, drop, dropped, lower, lowers, lowered, less, saving, fall, falls, fell, decline.
- Increase words are tested before decrease words. If none is present, the percentage is an increase.
- A change of -100 % or more returns status `invalid_input`.
