# m2_system.py : M2 / M2b backend (no graph).
#
# The IFC file is opened directly with IfcOpenShell. The agents get GENERIC IFC tools
# (inventory, entity list, property search, property sets, entity table, relations, units)
# and the three formula calculators. The calculators contain the equations but do not read
# the IFC: the agent has to find the values and pass them in. No carbon-specific Pset or
# property name is coded anywhere in this file.
#
# M2  : no extra guidance.
# M2b : the same, plus a data dictionary (config/prompts/data_dictionary.md) in the instructions.
#
# Same structure as M1 (supervisor + 5 specialists), same shared rules, same settings,
# same logging. No router, no splitter, no data-check layer.

import json
import math
import re
import asyncio
import functools
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import ifcopenshell
from agents import Agent, Runner, RunConfig, ModelSettings, function_tool, set_tracing_disabled
from agents.exceptions import MaxTurnsExceeded

from ekgmas.core.shared_rules import SHARED_RULES, MISSING_DATA_RULE
from ekgmas.agents.m1_system import _LOG, _reset_log, _extract_run_info, _TimingHooks  # shared run log

set_tracing_disabled(True)

FALLBACK_EF = 2.6
_LOOP: List[Any] = [None]


def _tool_logged(fn):
    """Record every tool call in the shared per-query log."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        t0 = time.perf_counter()
        try:
            return fn(*args, **kwargs)
        finally:
            _LOG["calls"].append({
                "name": fn.__name__,
                "args": [repr(a)[:80] for a in args],
                "kwargs": {k: repr(v)[:80] for k, v in kwargs.items()},
                "seconds": round(time.perf_counter() - t0, 4),
                "depth": 0,
            })
    return wrapper


def build_system(
    openai_key: str,
    ifc_path: str,
    model: str = "gpt-4o",
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    max_turns: Optional[int] = None,
    data_dictionary: str = "",
):
    if not openai_key or not str(openai_key).strip():
        raise ValueError("Empty OpenAI API key.")
    import os
    os.environ["OPENAI_API_KEY"] = str(openai_key).strip()
    if not Path(ifc_path).exists():
        raise FileNotFoundError(f"IFC file not found: {ifc_path}")

    ifc_model = ifcopenshell.open(ifc_path)

    # ------------------------------------------------------------------
    # Generic IFC indexing (no carbon-specific names)
    # ------------------------------------------------------------------
    def _name(e: Any) -> str:
        return str(getattr(e, "Name", "") or "")

    def _etype(e: Any) -> str:
        try:
            return e.is_a()
        except Exception:
            return type(e).__name__

    def _eid(e: Any) -> int:
        try:
            return int(e.id())
        except Exception:
            return -1

    def _unwrap(v: Any) -> Any:
        if v is None:
            return None
        return v.wrappedValue if hasattr(v, "wrappedValue") else v

    def _norm(x: Any) -> str:
        return re.sub(r"\s+", " ", str(x or "")).strip()

    def _terms(query: str) -> List[str]:
        query = str(query or "").replace("_", " ")
        return [t for t in re.split(r"[^A-Za-z0-9.+-]+", query) if t]

    def _matches(text: str, terms: List[str]) -> bool:
        low = text.lower()
        return all(t.lower() in low for t in terms if t)

    entities: List[Dict[str, Any]] = []
    for ent in ifc_model:
        try:
            entities.append({"id": _eid(ent), "type": _etype(ent), "name": _name(ent)})
        except Exception:
            pass

    relations: List[Dict[str, Any]] = []
    adjacency: Dict[int, List[Dict[str, Any]]] = {}
    for rel_type in ["IfcRelAssignsToProcess", "IfcRelAssignsToResource", "IfcRelAggregates",
                     "IfcRelContainedInSpatialStructure"]:
        for rel in ifc_model.by_type(rel_type):
            row = {"relation_id": _eid(rel), "relation_type": rel_type}
            members = (getattr(rel, "RelatedObjects", None) or getattr(rel, "RelatedElements", None) or [])
            row["related"] = [{"id": _eid(o), "type": _etype(o), "name": _name(o)} for o in members]
            for attr in ["RelatingProcess", "RelatingResource", "RelatingObject", "RelatingStructure"]:
                if hasattr(rel, attr):
                    o = getattr(rel, attr, None)
                    row["relating"] = {"id": _eid(o), "type": _etype(o), "name": _name(o)} if o is not None else None
            relations.append(row)
            rel_head = row.get("relating")
            if rel_head:
                for m in row["related"]:
                    adjacency.setdefault(rel_head["id"], []).append({"relation": rel_type, "direction": "relates_to", **m})
                    adjacency.setdefault(m["id"], []).append({"relation": rel_type, "direction": "related_from", **rel_head})

    properties: List[Dict[str, Any]] = []
    props_by_entity: Dict[int, List[Dict[str, Any]]] = {}
    for rel in ifc_model.by_type("IfcRelDefinesByProperties"):
        pdef = getattr(rel, "RelatingPropertyDefinition", None)
        if pdef is None or not hasattr(pdef, "HasProperties"):
            continue
        for obj in getattr(rel, "RelatedObjects", None) or []:
            for prop in pdef.HasProperties or []:
                val = None
                if hasattr(prop, "NominalValue"):
                    val = _unwrap(prop.NominalValue)
                elif hasattr(prop, "EnumerationValues"):
                    val = [_unwrap(v) for v in (prop.EnumerationValues or [])]
                row = {"entity_id": _eid(obj), "entity_type": _etype(obj), "entity_name": _name(obj),
                       "pset_name": _name(pdef), "property_name": _name(prop), "value": val}
                properties.append(row)
                props_by_entity.setdefault(row["entity_id"], []).append(row)

    def _page(items: List[Any], limit: int, offset: int, cap: int) -> Dict[str, Any]:
        limit = max(1, min(int(limit or 50), cap))
        offset = max(0, int(offset or 0))
        sub = items[offset: offset + limit]
        return {"total_count": len(items), "offset": offset, "count_returned": len(sub),
                "has_more": offset + len(sub) < len(items), "items": sub}

    # ------------------------------------------------------------------
    # Generic IFC tools
    # ------------------------------------------------------------------
    @function_tool(strict_mode=False)
    @_tool_logged
    def ifc_inventory_summary() -> str:
        """Counts of IFC entities by type, plus property and relation record counts."""
        counts: Dict[str, int] = {}
        for r in entities:
            counts[r["type"]] = counts.get(r["type"], 0) + 1
        return json.dumps({"entity_count": len(entities), "property_record_count": len(properties),
                           "relation_record_count": len(relations),
                           "entity_type_counts": dict(sorted(counts.items()))}, ensure_ascii=False)

    @function_tool(strict_mode=False)
    @_tool_logged
    def list_ifc_entities(ifc_type: str = "", name_contains: str = "", limit: int = 50, offset: int = 0) -> str:
        """List IFC entities by type and/or name text. Paged: use offset for the next page; total_count is the full count."""
        rows = [r for r in entities
                if (not ifc_type or ifc_type.lower() in r["type"].lower())
                and (not name_contains or name_contains.lower() in r["name"].lower())]
        return json.dumps(_page(rows, limit, offset, 200), ensure_ascii=False)

    @function_tool(strict_mode=False)
    @_tool_logged
    def search_ifc_properties(query: str, limit: int = 50, offset: int = 0) -> str:
        """Search all property records by free-text terms (entity, property set, property name, value). Paged."""
        terms = _terms(query)
        hits = []
        for r in properties:
            text = " ".join(_norm(r.get(k)) for k in ["entity_type", "entity_name", "pset_name", "property_name", "value"])
            if _matches(text, terms):
                hits.append(r)
        return json.dumps(_page(hits, limit, offset, 200), ensure_ascii=False)

    @function_tool(strict_mode=False)
    @_tool_logged
    def get_ifc_entity_properties(entity_id: int = -1, entity_name_contains: str = "", limit: int = 200, offset: int = 0) -> str:
        """All property records of one entity id, or of entities whose name contains the text. Paged."""
        if entity_id == -1 and not entity_name_contains:
            return json.dumps({"error": "give entity_id or entity_name_contains"})
        rows = [r for r in properties
                if (entity_id == -1 or int(r["entity_id"]) == int(entity_id))
                and (not entity_name_contains or entity_name_contains.lower() in r["entity_name"].lower())]
        return json.dumps(_page(rows, limit, offset, 500), ensure_ascii=False)

    @function_tool(strict_mode=False)
    @_tool_logged
    def list_property_sets(entity_id: int) -> str:
        """Property set names of one entity, with the property names in each."""
        out: Dict[str, List[str]] = {}
        for r in props_by_entity.get(int(entity_id), []):
            out.setdefault(r["pset_name"], []).append(r["property_name"])
        return json.dumps({"entity_id": entity_id, "property_sets": out}, ensure_ascii=False)

    @function_tool(strict_mode=False)
    @_tool_logged
    def get_entity_table(ifc_type: str, pset_name: str = "", limit: int = 50, offset: int = 0) -> str:
        """One row per entity of an IFC type, with its property values as columns (pset_name limits the columns to one property set). Paged."""
        rows = []
        for ent in entities:
            if ifc_type.lower() not in ent["type"].lower():
                continue
            row: Dict[str, Any] = {"id": ent["id"], "name": ent["name"]}
            for r in props_by_entity.get(ent["id"], []):
                if pset_name and pset_name.lower() not in r["pset_name"].lower():
                    continue
                row[f"{r['pset_name']}.{r['property_name']}"] = r["value"]
            rows.append(row)
        return json.dumps(_page(rows, limit, offset, 100), ensure_ascii=False)

    @function_tool(strict_mode=False)
    @_tool_logged
    def get_related(entity_id: int) -> str:
        """Entities linked to one entity by assignment, aggregation or containment relations."""
        return json.dumps({"entity_id": entity_id, "related": adjacency.get(int(entity_id), [])}, ensure_ascii=False)

    @function_tool(strict_mode=False)
    @_tool_logged
    def search_ifc_relations(query: str, limit: int = 50, offset: int = 0) -> str:
        """Search relation records by free-text terms. Paged."""
        terms = _terms(query)
        hits = [r for r in relations if _matches(json.dumps(r, ensure_ascii=False, default=str), terms)]
        return json.dumps(_page(hits, limit, offset, 150), ensure_ascii=False, default=str)

    @function_tool(strict_mode=False)
    @_tool_logged
    def get_project_units() -> str:
        """Units defined in the IFC project (SI units)."""
        out = []
        for u in ifc_model.by_type("IfcSIUnit"):
            out.append({"unit_type": u.UnitType, "prefix": u.Prefix, "name": u.Name})
        return json.dumps({"units": out}, ensure_ascii=False)

    # ------------------------------------------------------------------
    # Formula calculators (equations only; they do not read the IFC)
    # ------------------------------------------------------------------
    def _load_rows(rows_json: str) -> List[Dict[str, Any]]:
        try:
            data = json.loads(rows_json)
            if isinstance(data, dict) and "rows" in data:
                data = data["rows"]
            return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []
        except Exception:
            return []

    def _f(x: Any, default: float = 0.0) -> float:
        try:
            return default if x is None or x == "" else float(x)
        except Exception:
            return default

    def _pick(r: Dict[str, Any], *keys: str) -> Any:
        for k in keys:
            if r.get(k) not in (None, ""):
                return r.get(k)
        return None

    @function_tool(strict_mode=False)
    @_tool_logged
    def calculate_transport_formula(rows_json: str, emission_factor_kgCO2_per_L: float = FALLBACK_EF) -> str:
        """Transport fuel/CO2 from rows you supply (JSON list; per row: volume_loose_m3, round_trip_m, capacity_m3, fuel_rate_L_per_h, load_factor_loaded, load_factor_empty, speed_loaded_mps, speed_empty_mps). Does not read the IFC."""
        out, total = [], 0.0
        ef = _f(emission_factor_kgCO2_per_L, FALLBACK_EF)
        for r in _load_rows(rows_json):
            vol = _f(_pick(r, "volume_loose_m3", "VolLoose_m3"))
            rt = _f(_pick(r, "round_trip_m", "RoundTrip_m"))
            cap = _f(_pick(r, "capacity_m3", "Capacity_m3"))
            fr = _f(_pick(r, "fuel_rate_L_per_h", "fuel_consumption_rate_L_per_h", "FuelRate_Lph"))
            lfl = _f(_pick(r, "load_factor_loaded", "LF_Loaded"))
            lfe = _f(_pick(r, "load_factor_empty", "LF_Empty"))
            sl = _f(_pick(r, "speed_loaded_mps", "SpeedLoaded_mps"))
            se = _f(_pick(r, "speed_empty_mps", "SpeedEmpty_mps"))
            trips = int(math.ceil(vol / cap)) if vol > 0 and cap > 0 else 0
            ow = rt / 2.0
            tl = (ow / sl) / 3600 if sl else 0
            te = (ow / se) / 3600 if se else 0
            fuel = trips * fr * (lfl * tl + lfe * te)
            total += fuel
            rr = dict(r)
            rr.update({"Trips": trips, "Fuel_L": round(fuel, 2), "CO2_kg": round(fuel * ef, 2)})
            out.append(rr)
        return json.dumps({"type": "formula_transport_result", "total_fuel_L": round(total, 2),
                           "total_CO2_kg": round(total * ef, 2), "rows": out}, ensure_ascii=False)

    @function_tool(strict_mode=False)
    @_tool_logged
    def calculate_compaction_formula(rows_json: str, emission_factor_kgCO2_per_L: float = FALLBACK_EF) -> str:
        """Compaction fuel/CO2 from rows you supply (JSON list; per row: treated_volume_m3, passes, load_factor, width_m, speed_kmh, thickness_mm, fuel_rate_L_per_h). Does not read the IFC."""
        out, total = [], 0.0
        ef = _f(emission_factor_kgCO2_per_L, FALLBACK_EF)
        for r in _load_rows(rows_json):
            vol = _f(_pick(r, "treated_volume_m3", "TreatedVolume_m3"))
            passes = _f(_pick(r, "passes", "Passes_N"))
            lf = _f(_pick(r, "load_factor", "LF"))
            width = _f(_pick(r, "width_m", "Width_m"))
            speed = _f(_pick(r, "speed_kmh", "Speed_kmh"))
            th = _f(_pick(r, "thickness_mm", "Thickness_mm"))
            fr = _f(_pick(r, "fuel_rate_L_per_h", "fuel_consumption_rate_L_per_h", "FuelRate_Lph"))
            pr = (width * speed * th) / passes if passes else 0
            hours = vol / pr if pr else 0
            fuel = fr * lf * hours
            total += fuel
            rr = dict(r)
            rr.update({"Productivity_m3ph": round(pr, 2), "Time_h": round(hours, 4),
                       "Fuel_L": round(fuel, 2), "CO2_kg": round(fuel * ef, 2)})
            out.append(rr)
        return json.dumps({"type": "formula_compaction_result", "total_fuel_L": round(total, 2),
                           "total_CO2_kg": round(total * ef, 2), "rows": out}, ensure_ascii=False)

    @function_tool(strict_mode=False)
    @_tool_logged
    def calculate_excavation_formula(rows_json: str, emission_factor_kgCO2_per_L: float = FALLBACK_EF) -> str:
        """Excavation fuel/CO2 from rows you supply (JSON list; per row: cut_volume_bank_m3, load_factor, bucket_capacity_m3, cycle_time_min, fuel_rate_L_per_h, time_idle_pct, time_move_pct, time_work_pct, power_idle_pct, power_move_pct, power_work_pct). Does not read the IFC."""
        out, total = [], 0.0
        ef = _f(emission_factor_kgCO2_per_L, FALLBACK_EF)
        for r in _load_rows(rows_json):
            cut = _f(_pick(r, "cut_volume_bank_m3", "Cut_Bank_m3"))
            lf = _f(_pick(r, "load_factor", "LF"))
            bucket = _f(_pick(r, "bucket_capacity_m3", "Bucket_m3"))
            cycle = _f(_pick(r, "cycle_time_min", "Cycle_min"))
            fr = _f(_pick(r, "fuel_rate_L_per_h", "fuel_consumption_rate_L_per_h", "FuelRate_Lph"))
            ti, tm, tw = (_f(_pick(r, "time_idle_pct", "TimeIdle_pct")), _f(_pick(r, "time_move_pct", "TimeMove_pct")),
                          _f(_pick(r, "time_work_pct", "TimeWork_pct")))
            pi, pm, pw = (_f(_pick(r, "power_idle_pct", "PowerIdle_pct")), _f(_pick(r, "power_move_pct", "PowerMove_pct")),
                          _f(_pick(r, "power_work_pct", "PowerWork_pct")))
            passes = cut / bucket if bucket else 0
            work_h = passes * cycle / 60.0
            total_h = work_h / (tw / 100.0) if tw else 0
            f_idle = fr * (pi / 100.0) * lf * total_h * (ti / 100.0)
            f_move = fr * (pm / 100.0) * lf * total_h * (tm / 100.0)
            f_work = fr * (pw / 100.0) * lf * total_h * (tw / 100.0)
            fuel = f_idle + f_move + f_work
            total += fuel
            rr = dict(r)
            rr.update({"Fuel_L": round(fuel, 2), "CO2_kg": round(fuel * ef, 2), "Fuel_Idle_L": round(f_idle, 2),
                       "Fuel_Move_L": round(f_move, 2), "Fuel_Work_L": round(f_work, 2)})
            out.append(rr)
        return json.dumps({"type": "formula_excavation_result", "total_fuel_L": round(total, 2),
                           "total_CO2_kg": round(total * ef, 2), "rows": out}, ensure_ascii=False)

    @function_tool(strict_mode=False)
    @_tool_logged
    def combine_stage_totals(stage_totals_json: str) -> str:
        """Combine stage totals (JSON list with stage, total_CO2_kg or CO2_kg, total_fuel_L or Fuel_L) into a project total and shares."""
        rows = _load_rows(stage_totals_json)
        tot_co2 = sum(_f(_pick(r, "CO2_kg", "total_CO2_kg")) for r in rows)
        tot_fuel = sum(_f(_pick(r, "Fuel_L", "total_fuel_L")) for r in rows)
        out = []
        for r in rows:
            co2, fuel = _f(_pick(r, "CO2_kg", "total_CO2_kg")), _f(_pick(r, "Fuel_L", "total_fuel_L"))
            out.append({"stage": r.get("stage", ""), "Fuel_L": round(fuel, 2), "CO2_kg": round(co2, 2),
                        "share_pct": round(100 * co2 / tot_co2, 1) if tot_co2 else 0.0})
        return json.dumps({"type": "project_total", "total_CO2_kg": round(tot_co2, 2),
                           "total_fuel_L": round(tot_fuel, 2), "stages": out}, ensure_ascii=False)

    @function_tool(strict_mode=False)
    @_tool_logged
    def table_ops(rows_json: str, operation: str, group_by: str = "", value_field: str = "", n: int = 5) -> str:
        """Simple table operations on a JSON list of rows. operation: sum (total of value_field) | group_sum (sum of value_field per group_by) | sort_desc | sort_asc (by value_field) | top (first n after sort_desc)."""
        rows = _load_rows(rows_json)
        op = (operation or "").lower()
        if op == "sum":
            return json.dumps({"sum": round(sum(_f(r.get(value_field)) for r in rows), 4), "rows_used": len(rows)})
        if op == "group_sum":
            acc: Dict[str, float] = {}
            for r in rows:
                acc[str(r.get(group_by))] = acc.get(str(r.get(group_by)), 0.0) + _f(r.get(value_field))
            return json.dumps({"groups": {k: round(v, 4) for k, v in acc.items()}})
        if op in {"sort_desc", "sort_asc", "top"}:
            srt = sorted(rows, key=lambda r: _f(r.get(value_field)), reverse=(op != "sort_asc"))
            return json.dumps({"rows": srt[:int(n)] if op == "top" else srt}, ensure_ascii=False)
        return json.dumps({"error": "unknown operation"})

    generic_tools = [
        ifc_inventory_summary, list_ifc_entities, search_ifc_properties, get_ifc_entity_properties,
        list_property_sets, get_entity_table, get_related, search_ifc_relations, get_project_units,
        calculate_transport_formula, calculate_compaction_formula, calculate_excavation_formula,
        combine_stage_totals, table_ops,
    ]

    common = (
        "You are part of a no-graph IFC baseline for earthwork carbon assessment. The knowledge graph is not "
        "available. Use only the IFC tools to find the values you need; do not assume property names or hidden "
        "constants. If a value cannot be found, report it as missing. Use the formula tools for fuel and CO2 only "
        "after you have found the input values in the IFC; they do no data retrieval. For a what-if question, find the "
        "baseline values, change the stated value in the rows, and recalculate. Do the calculation with the formula "
        "tools, not in your head. Many tool results are paged: check total_count and use offset to read all rows."
        + SHARED_RULES + MISSING_DATA_RULE
    )
    if data_dictionary.strip():
        common += "\n\nDATA DICTIONARY (how this IFC model stores its data):\n" + data_dictionary.strip() + "\n"

    def _agent(name: str, focus: str) -> Agent:
        return Agent(name=name, model=model, instructions=common + "\n" + focus, tools=generic_tools)

    transport_agent = _agent("TransportAgent", "Focus: transport (hauling) questions.")
    compaction_agent = _agent("CompactionAgent", "Focus: compaction questions.")
    excavation_agent = _agent("ExcavationAgent", "Focus: excavation questions.")
    analyst_agent = _agent("AnalystAgent", "Focus: totals, rankings, comparisons, hotspots and road part analysis.")
    sensitivity_agent = _agent("SensitivityAgent", "Focus: sensitivity and what-if questions.")
    supervisor = Agent(
        name="EarthworkSupervisor", model=model,
        instructions="Project Shahzad supervisor (no-graph version). Route to the specialist agents. Never invent CO2 numbers."
                     + SHARED_RULES + MISSING_DATA_RULE,
        handoffs=[transport_agent, compaction_agent, excavation_agent, analyst_agent, sensitivity_agent],
    )

    _ms = {}
    if temperature is not None:
        _ms["temperature"] = temperature
    if max_tokens is not None:
        _ms["max_tokens"] = max_tokens
    run_config = RunConfig(model=model, model_settings=ModelSettings(**_ms)) if _ms else RunConfig(model=model)
    run_kwargs = {"max_turns": max_turns} if max_turns is not None else {}
    run_settings = {"model": model, "temperature": temperature, "max_tokens": max_tokens,
                    "max_turns": max_turns if max_turns is not None else "library default",
                    "splitter": "off", "router": False, "architecture": "supervisor",
                    "data": "ifc_file", "data_dictionary": bool(data_dictionary.strip())}

    def _parse_json(text: str) -> Any:
        try:
            return json.loads(str(text))
        except Exception:
            return {}

    async def _ask_async(prompt: str, return_trace: bool = False) -> Any:
        _reset_log(run_settings)
        parts = [p.strip() for p in re.split(r"\n\s*\n", (prompt or "").strip()) if p.strip()]
        texts, structs, traces = [], [], []
        for part in parts:
            _LOG["parts"].append({"text": part[:120], "path": "llm_supervisor"})
            try:
                hk = _TimingHooks()
                result = await Runner.run(supervisor, part, run_config=run_config, hooks=hk, **run_kwargs)
            except MaxTurnsExceeded:
                _LOG["max_turns_reached"] = True
                raise
            info = _extract_run_info(result, hk)
            _LOG["llm_runs"].append(info)
            texts.append(str(result.final_output or ""))
            structs.append(_parse_json(result.final_output))
            traces.append({"routed_agents": [info["final_agent"]] if info["final_agent"] else [],
                           "functions_called": [t["name"] for t in info["tool_calls"]],
                           "notes": ["LLM supervisor path (no router in this configuration)."]})
        final = "\n\n".join(texts)
        if not return_trace:
            return final
        return {"answer": final, "structured_output": structs[0] if len(structs) == 1 else structs,
                "trace": traces[0] if len(traces) == 1 else {"subtraces": traces}, "log": dict(_LOG)}

    def ask(prompt: str, return_trace: bool = False) -> Any:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            if _LOOP[0] is None or _LOOP[0].is_closed():
                _LOOP[0] = asyncio.new_event_loop()
            return _LOOP[0].run_until_complete(_ask_async(prompt, return_trace=return_trace))
        import nest_asyncio
        nest_asyncio.apply()
        return asyncio.get_event_loop().run_until_complete(_ask_async(prompt, return_trace=return_trace))

    ask.tools = generic_tools            # for offline tests
    ask.supervisor = supervisor
    return ask
