# m5_system.py : M5 = LLM only, with an extract of the IFC in the prompt.
#
# One agent, NO tools. The prompt holds the raw property values of every IFC entity that has
# property sets (all of them, no filtering) and the assignment / containment relations.
# No geometry, no computed carbon values. The LLM has to find the values and do all the
# arithmetic itself. The equations are given as text (the same equations the tools use in
# the other configurations). Same shared rules, settings and logging as the other configs.

import asyncio
import collections
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import ifcopenshell
from agents import Agent, Runner, RunConfig, ModelSettings, set_tracing_disabled
from agents.exceptions import MaxTurnsExceeded

from ekgmas.core.shared_rules import SHARED_RULES, MISSING_DATA_RULE
from ekgmas.agents.m1_system import _LOG, _reset_log, _extract_run_info, _TimingHooks

set_tracing_disabled(True)
_LOOP: List[Any] = [None]

EQUATIONS = """EQUATIONS (use exactly these; units as stored in the model)
Transport, per task: trips N = ceil(V_loose / C); one-way distance D = D_roundtrip / 2;
  t_loaded = (D / v_loaded) / 3600; t_empty = (D / v_empty) / 3600 (hours; speeds in m/s);
  fuel F = N * r * (LF_loaded * t_loaded + LF_empty * t_empty), r = fuel rate in L/h.
Compaction, per task: productivity P = (width_m * speed_kmh * thickness_mm) / passes  (m3/h);
  time T = treated_volume / P; fuel F = r * LF * T.
Excavation, per task: bucket passes = cut_volume_bank / bucket_capacity; work hours = passes * cycle_min / 60;
  total hours = work hours / (ModeTime_Work_pct / 100);
  fuel F = sum over modes (Idle, Move, Work) of r * (ModePower_mode_pct / 100) * LF * total hours * (ModeTime_mode_pct / 100).
CO2 (kg) = fuel (L) * diesel emission factor (kgCO2/L). Project total = transport + compaction + excavation.
Percent change = 100 * (new - base) / base."""


def _val(p: Any) -> Any:
    if hasattr(p, "NominalValue") and p.NominalValue is not None:
        v = p.NominalValue
        return v.wrappedValue if hasattr(v, "wrappedValue") else v
    return None


def build_extract(ifc_path: str) -> str:
    """Raw property values of every entity that has property sets + relations. No geometry."""
    f = ifcopenshell.open(ifc_path)
    ents: "collections.OrderedDict" = collections.OrderedDict()
    for r in f.by_type("IfcRelDefinesByProperties"):
        pd = r.RelatingPropertyDefinition
        if not hasattr(pd, "HasProperties"):
            continue
        for o in r.RelatedObjects:
            d = ents.setdefault((o.is_a(), str(o.Name)), collections.OrderedDict())
            d.setdefault(pd.Name, []).extend((q.Name, _val(q)) for q in pd.HasProperties if hasattr(q, "NominalValue"))
    lines = ["IFC MODEL EXTRACT (entity type, name, then property sets with values)"]
    for (t, n), ps in ents.items():
        lines.append(f"{t} {n}")
        for pn, props in ps.items():
            lines.append("  " + pn + ": " + "; ".join(f"{a}={b}" for a, b in props))
    lines.append("")
    lines.append("RELATIONS")
    for rel_type, head_attr, label in [
        ("IfcRelAssignsToProcess", "RelatingProcess", "task is assigned to"),
        ("IfcRelAssignsToResource", "RelatingResource", "resource is used by task"),
        ("IfcRelAggregates", "RelatingObject", "contains"),
        ("IfcRelContainedInSpatialStructure", "RelatingStructure", "contains"),
    ]:
        for rel in f.by_type(rel_type):
            head = getattr(rel, head_attr, None)
            members = getattr(rel, "RelatedObjects", None) or getattr(rel, "RelatedElements", None) or []
            if head is None:
                continue
            for m in members:
                if rel_type == "IfcRelAssignsToProcess":
                    lines.append(f"{m.Name} -> {head.Name}   [{m.is_a()} assigned to process {head.Name}]")
                elif rel_type == "IfcRelAssignsToResource":
                    lines.append(f"{head.Name} -> {m.Name}   [resource {head.Name} used by {m.Name}]")
                else:
                    lines.append(f"{head.Name} ({head.is_a()}) {label} {m.Name} ({m.is_a()})")
    return "\n".join(lines)


def build_system(openai_key: str, ifc_path: str, model: str = "gpt-4o", temperature: Optional[float] = None,
                 max_tokens: Optional[int] = None, max_turns: Optional[int] = None):
    if not openai_key or not str(openai_key).strip():
        raise ValueError("Empty OpenAI API key.")
    os.environ["OPENAI_API_KEY"] = str(openai_key).strip()
    if not Path(ifc_path).exists():
        raise FileNotFoundError(f"IFC file not found: {ifc_path}")

    extract = build_extract(ifc_path)
    instructions = (
        "You answer earthwork carbon questions from the IFC model extract below. There are no tools: find the values "
        "in the extract and do all calculations yourself, step by step, using the equations given. "
        "Do not assume values that are not in the extract; if a value is missing, say so."
        + SHARED_RULES.replace("use only tool results", "use only the model extract")
        + MISSING_DATA_RULE
        + "\n\n" + EQUATIONS + "\n\n" + extract
    )
    agent = Agent(name="EarthworkAgent", model=model, instructions=instructions)

    _ms = {}
    if temperature is not None:
        _ms["temperature"] = temperature
    if max_tokens is not None:
        _ms["max_tokens"] = max_tokens
    run_config = RunConfig(model=model, model_settings=ModelSettings(**_ms)) if _ms else RunConfig(model=model)
    run_kwargs = {"max_turns": max_turns} if max_turns is not None else {}
    run_settings = {"model": model, "temperature": temperature, "max_tokens": max_tokens,
                    "max_turns": max_turns if max_turns is not None else "library default",
                    "splitter": "off", "router": False, "architecture": "no_tools",
                    "data": "ifc_extract_in_prompt", "extract_chars": len(extract)}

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
                result = await Runner.run(agent, part, run_config=run_config, hooks=hk, **run_kwargs)
            except MaxTurnsExceeded:
                _LOG["max_turns_reached"] = True
                raise
            info = _extract_run_info(result, hk)
            _LOG["llm_runs"].append(info)
            texts.append(str(result.final_output or ""))
            structs.append(_parse_json(result.final_output))
            traces.append({"routed_agents": ["EarthworkAgent"], "functions_called": [],
                           "notes": ["LLM only, IFC extract in the prompt, no tools."]})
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

    ask.agent = agent
    ask.extract = extract
    return ask
