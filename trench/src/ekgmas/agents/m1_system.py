# m1_system.py  (step 2 working copy of the legacy M1 backend)
# Step 2, change 1: real logging + explicit temperature / max_tokens / max_turns.
# The answers and routing are unchanged; the frozen original is in ekgmas/legacy/.
# earthwork_core.py
# Project Shahzad — Streamlit-ready backend for current MAS
# Evaluation-ready version: normal ask(prompt) returns text; ask(prompt, return_trace=True)
# returns answer text + structured JSON + routing/function trace.
#
# Current MAS framing: EarthworkSupervisor + 5 specialist agents
# No DomainKnowledgeAgent in current implementation
#
# Public interface:
#   build_system(openai_key, neo4j_uri, neo4j_user, neo4j_pass, model)
#   -> returns ask(prompt: str, return_trace: bool = False)
#
# Dependencies:
#   python -m pip install streamlit pandas neo4j nest_asyncio openai-agents

import os
import math
import json
import re
import asyncio
import functools
import time
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from neo4j import GraphDatabase
from agents import Agent, Runner, RunConfig, RunHooks, ModelSettings, function_tool, set_tracing_disabled
from agents.exceptions import MaxTurnsExceeded

from ekgmas.core.shared_rules import SHARED_RULES

set_tracing_disabled(True)

FALLBACK_EF = 2.6  # kgCO2/L, only used if project-level EF is unavailable

# ----------------------------------------------------------------------
# Per-query log (reset at the start of every ask() call)
# ----------------------------------------------------------------------
_LOG: Dict[str, Any] = {}
_DEPTH = [0]
_LOOP: List[Any] = [None]   # persistent event loop used by ask()


def _reset_log(settings: Optional[Dict[str, Any]] = None) -> None:
    _LOG.clear()
    _LOG.update({
        "settings": settings or {},
        "parts": [],              # per question part: deterministic router or LLM supervisor
        "calls": [],              # payload/tool functions that ran (name, args, seconds, depth)
        "cypher_calls": 0,
        "cypher_seconds": 0.0,
        "splits": [],             # splitter decisions (method, parts)
        "splitter_runs": [],      # LLM calls made by the splitter
        "llm_runs": [],           # one entry per LLM supervisor run (real agents, tool calls, tokens)
        "max_turns_reached": False,
    })
    _DEPTH[0] = 0


_reset_log()


def _logged(fn):
    """Record every call of a payload function (name, arguments, time, nesting depth)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        t0 = time.perf_counter()
        depth = _DEPTH[0]
        _DEPTH[0] += 1
        try:
            return fn(*args, **kwargs)
        finally:
            _DEPTH[0] -= 1
            _LOG["calls"].append({
                "name": fn.__name__,
                "args": [repr(a)[:80] for a in args],
                "kwargs": {k: repr(v)[:80] for k, v in kwargs.items()},
                "seconds": round(time.perf_counter() - t0, 4),
                "depth": depth,
            })
    return wrapper


class _TimingHooks(RunHooks):
    """Measures the time of every single LLM request of one run (start -> end)."""

    def __init__(self) -> None:
        self.seconds: List[float] = []
        self._t0: Optional[float] = None

    async def on_llm_start(self, context, agent, system_prompt, input_items) -> None:
        self._t0 = time.perf_counter()

    async def on_llm_end(self, context, agent, response) -> None:
        if self._t0 is not None:
            self.seconds.append(round(time.perf_counter() - self._t0, 4))
            self._t0 = None


def _extract_run_info(result: Any, hooks: Any = None) -> Dict[str, Any]:
    """Real information about one LLM supervisor run (never raises)."""
    info: Dict[str, Any] = {"turns": None, "final_agent": None, "handoffs": [], "tool_calls": [],
                            "input_tokens": None, "output_tokens": None, "total_tokens": None,
                            "requests": None, "model_returned": None}
    try:
        info["turns"] = len(result.raw_responses)
    except Exception:
        pass
    try:
        info["final_agent"] = result.last_agent.name
    except Exception:
        pass
    try:
        for item in result.new_items:
            kind = getattr(item, "type", "")
            if kind == "tool_call_item":
                raw = getattr(item, "raw_item", None)
                info["tool_calls"].append({
                    "agent": getattr(getattr(item, "agent", None), "name", None),
                    "name": getattr(raw, "name", None),
                    "arguments": getattr(raw, "arguments", None),
                })
            elif kind == "handoff_output_item":
                info["handoffs"].append({
                    "from": getattr(getattr(item, "source_agent", None), "name", None),
                    "to": getattr(getattr(item, "target_agent", None), "name", None),
                })
    except Exception:
        pass
    try:
        u = result.context_wrapper.usage
        info["input_tokens"], info["output_tokens"] = u.input_tokens, u.output_tokens
        info["total_tokens"], info["requests"] = u.total_tokens, u.requests
    except Exception:
        pass
    try:
        for r in result.raw_responses:           # only filled if the SDK ever exposes it
            m = getattr(r, "model", None)
            if m:
                info["model_returned"] = m
    except Exception:
        pass
    try:
        # The SDK does not expose the model name the API returned, so keep the ids: the OpenAI
        # dashboard can look the request up later (response_id / request_id).
        info["response_ids"] = [getattr(r, "response_id", None) for r in result.raw_responses]
        info["request_ids"] = [getattr(r, "request_id", None) for r in result.raw_responses]
    except Exception:
        pass
    try:
        info["request_seconds"] = list(hooks.seconds) if hooks is not None else None
    except Exception:
        pass
    return info


def build_system(
    openai_key: str,
    neo4j_uri: str,
    neo4j_user: str,
    neo4j_pass: str,
    model: str = "gpt-4o",
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    max_turns: Optional[int] = None,
    splitter: str = "off",
    router: bool = True,
    architecture: str = "supervisor",
):
    """Build the Project Shahzad backend and return ask(prompt)->str by default.

    temperature / max_tokens / max_turns: None keeps the library default (legacy behaviour).
    splitter: "off" (blank-line split only) or "rule_llm" (cheap rule first, LLM if unsure).
    router: True = deterministic router answers first; False = every part goes to the LLM.
    architecture: "supervisor" (M1, M1b) | "no_supervisor" (M3) | "single_agent" (M4).
    """

    if not openai_key or not openai_key.strip():
        raise ValueError("Empty OpenAI API key.")
    if not neo4j_uri or not neo4j_user or not neo4j_pass:
        raise ValueError("Neo4j URI/user/password missing.")

    os.environ["OPENAI_API_KEY"] = openai_key.strip()

    driver = GraphDatabase.driver(
        neo4j_uri.strip(),
        auth=(neo4j_user.strip(), neo4j_pass),
    )

    def run_cypher(q: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        t0 = time.perf_counter()
        with driver.session() as session:
            rows = [record.data() for record in session.run(q, params or {})]
        _LOG["cypher_calls"] += 1
        _LOG["cypher_seconds"] += time.perf_counter() - t0
        return rows

    # Fail fast on DB connection
    run_cypher("RETURN 1 AS ok")

    # ------------------------------------------------------------------
    # Pset names
    # ------------------------------------------------------------------
    PSET_PROJECT_EF = "Pset_EarthworkEmissionFactors"
    PSET_TT = "Pset_EarthworkTransportTask"
    PSET_HAUL = "Pset_EarthworkHaulerParameters"
    PSET_COMP_TASK = "Pset_EarthworkCompactionTaskInputs"
    PSET_COMP_PARAM = "Pset_EarthworkCompactorParameters"
    PSET_EXC_TASK = "Pset_EarthworkExcavationTaskInputs"
    PSET_EXC_PARAM = "Pset_EarthworkExcavatorParameters"
    PSET_EXC_MODE = "Pset_EarthworkExcavationModeModel"

    # ------------------------------------------------------------------
    # Cypher extractors
    # Relationship patterns match the IFC-Graph conversion used in this project.
    # ------------------------------------------------------------------
    CYPHER_PROJECT_EF = f"""
    MATCH (proj:IfcProject)
    MATCH (proj)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
          (ps:IfcPropertySet {{Name:'{PSET_PROJECT_EF}'}})
    MATCH (ps)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'DieselEF_kgCO2_per_L'}})-[:NominalValue]->(vEF)
    RETURN vEF.wrappedValue AS EF
    LIMIT 1
    """

    CYPHER_TRANSPORT = f"""
    MATCH (rp:IfcRoadPart)-[:RelatedObjects]-(:IfcRelAssignsToProcess)-[:RelatingProcess]-(t:IfcTask)
    WHERE t.Name STARTS WITH 'TT_'  // TRENCH ADAPTATION 1: any TT_ task

    MATCH (t)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
          (psT:IfcPropertySet {{Name:'{PSET_TT}'}})
    MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'TransportVolume_Loose_m3'}})-[:NominalValue]->(vVol)

    OPTIONAL MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'TransportVolume_Bank_m3'}})-[:NominalValue]->(vBank)
    OPTIONAL MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'BorrowPitRoundTripDistance_m'}})-[:NominalValue]->(vBOR)
    OPTIONAL MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'InternalRoundTripDistance_m'}})-[:NominalValue]->(vINT)
    OPTIONAL MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'IsActive'}})-[:NominalValue]->(vActive)

    MATCH (t)-[:RelatedObjects]-(:IfcRelAssignsToResource)-[:RelatingResource]-(r:IfcConstructionEquipmentResource)
    MATCH (r)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
          (psR:IfcPropertySet {{Name:'{PSET_HAUL}'}})
    MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'CarryingCapacity_m3'}})-[:NominalValue]->(vCap)
    MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'FuelConsumptionRate_L_per_h'}})-[:NominalValue]->(vFR)
    MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'LoadFactorEmpty'}})-[:NominalValue]->(vLFe)
    MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'LoadFactorLoaded'}})-[:NominalValue]->(vLFl)
    MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'SpeedEmpty_mps'}})-[:NominalValue]->(vSe)
    MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'SpeedLoaded_mps'}})-[:NominalValue]->(vSl)

    RETURN DISTINCT
           rp.Name AS RoadPart,
           t.Name AS TaskName,
           CASE WHEN t.Name CONTAINS 'TT_BORROW_' THEN 'Borrow' WHEN t.Name CONTAINS 'TT_INTERNAL_' THEN 'Internal' ELSE 'Transport' END AS TaskType,  // TRENCH ADAPTATION 1b: no invented internal/borrow label
           r.Name AS Resource,
           vBank.wrappedValue AS VolBank_m3,
           vVol.wrappedValue AS VolLoose_m3,
           coalesce(vBOR.wrappedValue, vINT.wrappedValue) AS RoundTrip_m,
           coalesce(vActive.wrappedValue, true) AS IsActive,
           vCap.wrappedValue AS Capacity_m3,
           vFR.wrappedValue AS FuelRate_Lph,
           vLFe.wrappedValue AS LF_Empty,
           vLFl.wrappedValue AS LF_Loaded,
           vSe.wrappedValue AS SpeedEmpty_mps,
           vSl.wrappedValue AS SpeedLoaded_mps
    ORDER BY RoadPart, TaskName
    """

    CYPHER_COMPACTION = f"""
    MATCH (rp:IfcRoadPart)-[:RelatedObjects]-(:IfcRelAssignsToProcess)-[:RelatingProcess]-(t:IfcTask)
    WHERE t.Name CONTAINS 'COMPACT_'

    MATCH (t)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
          (psT:IfcPropertySet {{Name:'{PSET_COMP_TASK}'}})
    MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'TreatedVolume_m3'}})-[:NominalValue]->(vV)
    MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'Passes_N'}})-[:NominalValue]->(vN)
    MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'LoadFactor_fixed'}})-[:NominalValue]->(vLF)
    OPTIONAL MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'IsActive'}})-[:NominalValue]->(vActive)

    MATCH (t)-[:RelatedObjects]-(:IfcRelAssignsToResource)-[:RelatingResource]-(r:IfcConstructionEquipmentResource)
    MATCH (r)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
          (psR:IfcPropertySet {{Name:'{PSET_COMP_PARAM}'}})
    MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'CompactedWidth_m'}})-[:NominalValue]->(vW)
    MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'Speed_kmh'}})-[:NominalValue]->(vS)
    MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'CompactedThickness_mm'}})-[:NominalValue]->(vT)
    MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'FuelConsumptionRate_L_per_h'}})-[:NominalValue]->(vFR)

    RETURN DISTINCT
           rp.Name AS RoadPart,
           t.Name AS TaskName,
           CASE WHEN t.Name CONTAINS 'FILL' THEN 'Fill' ELSE 'Cut' END AS TaskType,
           r.Name AS Resource,
           vV.wrappedValue AS TreatedVolume_m3,
           vN.wrappedValue AS Passes_N,
           vLF.wrappedValue AS LF,
           coalesce(vActive.wrappedValue, true) AS IsActive,
           vW.wrappedValue AS Width_m,
           vS.wrappedValue AS Speed_kmh,
           vT.wrappedValue AS Thickness_mm,
           vFR.wrappedValue AS FuelRate_Lph
    ORDER BY RoadPart, TaskName
    """

    CYPHER_EXCAVATION = f"""
    MATCH (rp:IfcRoadPart)-[:RelatedObjects]-(:IfcRelAssignsToProcess)-[:RelatingProcess]-(t:IfcTask)
    WHERE t.Name CONTAINS 'EXC_'

    MATCH (t)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
          (psT:IfcPropertySet {{Name:'{PSET_EXC_TASK}'}})
    MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'TargetCutVolume_Bank_m3'}})-[:NominalValue]->(vV)
    MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'LoadFactor_fixed'}})-[:NominalValue]->(vLF)
    OPTIONAL MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'IsActive'}})-[:NominalValue]->(vActive)

    MATCH (t)-[:RelatedObjects]-(:IfcRelAssignsToResource)-[:RelatingResource]-(r:IfcConstructionEquipmentResource)
    MATCH (r)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
          (psP:IfcPropertySet {{Name:'{PSET_EXC_PARAM}'}})
    MATCH (psP)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'BucketCapacity_m3'}})-[:NominalValue]->(vBucket)
    MATCH (psP)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'CycleTime_min'}})-[:NominalValue]->(vCycle)
    MATCH (psP)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'FuelConsumptionRate_L_per_h'}})-[:NominalValue]->(vFR)

    MATCH (r)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
          (psM:IfcPropertySet {{Name:'{PSET_EXC_MODE}'}})
    MATCH (psM)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'ModeTime_Idle_pct'}})-[:NominalValue]->(vTI)
    MATCH (psM)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'ModeTime_Move_pct'}})-[:NominalValue]->(vTM)
    MATCH (psM)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'ModeTime_Work_pct'}})-[:NominalValue]->(vTW)
    MATCH (psM)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'ModePower_Idle_pct'}})-[:NominalValue]->(vPI)
    MATCH (psM)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'ModePower_Move_pct'}})-[:NominalValue]->(vPM)
    MATCH (psM)-[:HasProperties]->(:IfcPropertySingleValue {{Name:'ModePower_Work_pct'}})-[:NominalValue]->(vPW)

    RETURN DISTINCT
           rp.Name AS RoadPart,
           t.Name AS TaskName,
           r.Name AS Resource,
           vV.wrappedValue AS Cut_Bank_m3,
           vLF.wrappedValue AS LF,
           vBucket.wrappedValue AS Bucket_m3,
           vCycle.wrappedValue AS Cycle_min,
           vFR.wrappedValue AS FuelRate_Lph,
           vTI.wrappedValue AS TimeIdle_pct,
           vTM.wrappedValue AS TimeMove_pct,
           vTW.wrappedValue AS TimeWork_pct,
           vPI.wrappedValue AS PowerIdle_pct,
           vPM.wrappedValue AS PowerMove_pct,
           vPW.wrappedValue AS PowerWork_pct
    ORDER BY RoadPart, TaskName
    """

    # ------------------------------------------------------------------
    # Helpers and calculations
    # ------------------------------------------------------------------
    def _preflight_or_raise() -> None:
        n_nom = int(run_cypher("MATCH ()-[r:NominalValue]->() RETURN count(r) AS n")[0]["n"])
        if n_nom == 0:
            raise RuntimeError(
                "Preflight failed: graph has 0 NominalValue edges. "
                "The IFC-to-graph conversion did not preserve wrapped values."
            )

    _preflight_or_raise()

    def get_emission_factor() -> float:
        rows = run_cypher(CYPHER_PROJECT_EF)
        if rows and rows[0].get("EF") is not None:
            try:
                return float(rows[0]["EF"])
            except Exception:
                pass
        return FALLBACK_EF

    def _require_rows(df: pd.DataFrame, stage: str) -> None:
        if df.empty:
            raise RuntimeError(
                f"No graph rows returned for {stage}. Check task prefixes, Pset names, "
                f"relationship names, and NominalValue/wrappedValue preservation."
            )

    def _numeric(df: pd.DataFrame, cols: List[str]) -> pd.DataFrame:
        df = df.copy()
        for col in cols:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")
        return df

    def _safe_div(num: float, den: float) -> float:
        return num / den if den else 0.0

    def _norm_rp(text: str) -> str:
        m = re.search(r"rp[_\s-]?(\d{3,4})[_\s-]+(\d{3,4}(?:p\d+)?)", str(text).lower())
        if not m:
            return str(text).strip()
        a, b = m.groups()
        return f"RP_{a.zfill(4)}_{b.zfill(4) if b.isdigit() else b}"

    def _apply_roadpart(df: pd.DataFrame, stage: str, road_part: str):
        """Data check for the stage tools: returns (filtered_df, None) or (df, not_found_payload)."""
        if not road_part:
            return df, None
        rp = _norm_rp(road_part)
        known = set(transport_raw_df()["RoadPart"].astype(str)) | set(compaction_raw_df()["RoadPart"].astype(str)) \
            | set(excavation_raw_df()["RoadPart"].astype(str))
        if rp not in known:
            return df, {"type": "status", "status": "not_found", "entity": rp,
                        "message": f"{rp} is not in the model."}
        sub = df[df["RoadPart"].astype(str) == rp]
        if sub.empty:
            return df, {"type": "status", "status": "not_found", "entity": rp, "stage": stage,
                        "message": f"No {stage} task exists for {rp} in the model."}
        return sub, None

    def _stage_absent(stage: str):
        """TRENCH ADAPTATION 2 (extended): any tool asked about a stage with no tasks says so, instead of returning zeros."""
        raw = {"transport": transport_raw_df, "compaction": compaction_raw_df, "excavation": excavation_raw_df}.get(stage)
        if raw is not None and raw().empty:
            return {"type": "status", "status": "not_found", "entity": stage,
                    "message": f"No {stage} tasks exist in the model."}
        return None

    def compute_transport(df: pd.DataFrame) -> pd.DataFrame:
        _require_rows(df, "transport")
        df = _numeric(df, [
            "VolBank_m3", "VolLoose_m3", "RoundTrip_m", "Capacity_m3",
            "FuelRate_Lph", "LF_Empty", "LF_Loaded", "SpeedEmpty_mps", "SpeedLoaded_mps",
        ])

        active_missing = df[(df["VolLoose_m3"].fillna(0) > 0) & (df["RoundTrip_m"].isna())]
        if not active_missing.empty:
            raise RuntimeError(
                "Active transport tasks missing RoundTrip_m: "
                + json.dumps(active_missing[["RoadPart", "TaskName"]].to_dict("records"))
            )

        df["VolLoose_m3"] = df["VolLoose_m3"].fillna(0.0)
        df["RoundTrip_m"] = df["RoundTrip_m"].fillna(0.0)
        df["Trips"] = df.apply(
            lambda r: int(math.ceil(r["VolLoose_m3"] / r["Capacity_m3"]))
            if r["VolLoose_m3"] > 0 and r["Capacity_m3"] > 0 else 0,
            axis=1,
        )
        # TRENCH ADAPTATION 3: several haulers assigned to one task share its trips (counted once per task)
        df = df.sort_values(["RoadPart", "TaskName", "Resource"]).reset_index(drop=True)
        _k = df.groupby(["RoadPart", "TaskName"])["Resource"].transform("count")
        _i = df.groupby(["RoadPart", "TaskName"]).cumcount()
        df["Trips"] = df["Trips"] // _k + (_i < (df["Trips"] % _k)).astype(int)
        df["OW_m"] = df["RoundTrip_m"] / 2.0
        df["tLoaded_h"] = (df["OW_m"] / df["SpeedLoaded_mps"]) / 3600.0
        df["tEmpty_h"] = (df["OW_m"] / df["SpeedEmpty_mps"]) / 3600.0
        df["FuelPerTrip_L"] = df["FuelRate_Lph"] * (
            df["LF_Loaded"] * df["tLoaded_h"] + df["LF_Empty"] * df["tEmpty_h"]
        )
        df["Fuel_L"] = df["Trips"] * df["FuelPerTrip_L"]
        df["CO2_kg"] = df["Fuel_L"] * get_emission_factor()
        return df

    def compute_compaction(df: pd.DataFrame) -> pd.DataFrame:
        if df.empty:  # TRENCH ADAPTATION 2: a stage with no tasks is absent from the model, not an error
            return df.assign(Fuel_L=pd.Series(dtype=float), CO2_kg=pd.Series(dtype=float))
        df = _numeric(df, [
            "TreatedVolume_m3", "Passes_N", "LF", "Width_m",
            "Speed_kmh", "Thickness_mm", "FuelRate_Lph",
        ])

        if "IsActive" in df.columns:
            df = df[
                df["IsActive"].apply(
                    lambda x: True if pd.isna(x) else str(x).strip().lower() in {"true", "1", "yes"}
                )
            ].copy()

        # compaction IsActive filtering applied
        if "IsActive" in df.columns:
            df = df[
                df["IsActive"].apply(
                    lambda x: True if pd.isna(x) else str(x).strip().lower() in {"true", "1", "yes"}
                )
            ].copy()

        df["Pr_m3ph"] = (df["Width_m"] * df["Speed_kmh"] * df["Thickness_mm"]) / df["Passes_N"]
        df["Time_h"] = df["TreatedVolume_m3"] / df["Pr_m3ph"]
        df["Fuel_L"] = df["FuelRate_Lph"] * df["LF"] * df["Time_h"]
        df["CO2_kg"] = df["Fuel_L"] * get_emission_factor()
        return df

    def compute_excavation(df: pd.DataFrame) -> pd.DataFrame:
        _require_rows(df, "excavation")
        df = _numeric(df, [
            "Cut_Bank_m3", "LF", "Bucket_m3", "Cycle_min", "FuelRate_Lph",
            "TimeIdle_pct", "TimeMove_pct", "TimeWork_pct",
            "PowerIdle_pct", "PowerMove_pct", "PowerWork_pct",
        ])
        df["BucketPasses"] = df["Cut_Bank_m3"] / df["Bucket_m3"]
        df["WorkTime_h"] = (df["BucketPasses"] * df["Cycle_min"]) / 60.0
        df["TotalOper_h"] = df["WorkTime_h"] / (df["TimeWork_pct"] / 100.0)
        df["tIdle_h"] = df["TotalOper_h"] * (df["TimeIdle_pct"] / 100.0)
        df["tMove_h"] = df["TotalOper_h"] * (df["TimeMove_pct"] / 100.0)
        df["tWork_h"] = df["TotalOper_h"] * (df["TimeWork_pct"] / 100.0)
        df["frIdle"] = df["FuelRate_Lph"] * (df["PowerIdle_pct"] / 100.0)
        df["frMove"] = df["FuelRate_Lph"] * (df["PowerMove_pct"] / 100.0)
        df["frWork"] = df["FuelRate_Lph"] * (df["PowerWork_pct"] / 100.0)
        df["Fuel_Idle_L"] = df["frIdle"] * df["LF"] * df["tIdle_h"]
        df["Fuel_Move_L"] = df["frMove"] * df["LF"] * df["tMove_h"]
        df["Fuel_Work_L"] = df["frWork"] * df["LF"] * df["tWork_h"]
        df["Fuel_L"] = df["Fuel_Idle_L"] + df["Fuel_Move_L"] + df["Fuel_Work_L"]
        df["CO2_kg"] = df["Fuel_L"] * get_emission_factor()
        return df

    def transport_raw_df() -> pd.DataFrame:
        return pd.DataFrame(run_cypher(CYPHER_TRANSPORT))

    def compaction_raw_df() -> pd.DataFrame:
        _rows = run_cypher(CYPHER_COMPACTION)
        if not _rows:
            return pd.DataFrame(columns=["RoadPart", "TaskName", "TaskType", "Resource", "TreatedVolume_m3",
                                         "Passes_N", "LF", "Width_m", "Speed_kmh", "Thickness_mm", "FuelRate_Lph"])
        return pd.DataFrame(_rows)

    def excavation_raw_df() -> pd.DataFrame:
        return pd.DataFrame(run_cypher(CYPHER_EXCAVATION))

    def transport_df() -> pd.DataFrame:
        return compute_transport(transport_raw_df())

    def compaction_df() -> pd.DataFrame:
        return compute_compaction(compaction_raw_df())

    def excavation_df() -> pd.DataFrame:
        return compute_excavation(excavation_raw_df())

    # ------------------------------------------------------------------
    # Payload helpers
    # ------------------------------------------------------------------
    @_logged
    def calculate_transport_payload(output: str = "totals", road_part: str = "") -> Dict[str, Any]:
        df = transport_df()
        df, _nf = _apply_roadpart(df, "transport", road_part)
        if _nf:
            return _nf
        total_co2 = float(df["CO2_kg"].sum())
        total_fuel = float(df["Fuel_L"].sum())

        if output in {"by_zone", "by_roadpart"}:
            return {
                "type": "zone_breakdown",
                "stage": "transport",
                "total_CO2_kg": round(total_co2, 2),
                "total_fuel_L": round(total_fuel, 2),
                "by_zone": df.groupby("RoadPart")[["Fuel_L", "CO2_kg"]].sum().round(2).to_dict("index"),
            }

        if output in {"by_task", "per_task"}:
            cols = ["RoadPart", "TaskName", "TaskType", "Resource", "VolBank_m3", "VolLoose_m3", "RoundTrip_m", "Trips", "Fuel_L", "CO2_kg"]
            cols = [c for c in cols if c in df.columns]
            return {
                "type": "task_breakdown",
                "stage": "transport",
                "total_CO2_kg": round(total_co2, 2),
                "total_fuel_L": round(total_fuel, 2),
                "tasks": df[cols].round(2).to_dict("records"),
            }

        if output == "internal_vs_borrow":
            grp = df.groupby("TaskType")[["Fuel_L", "CO2_kg"]].sum()
            internal_fuel = float(grp.loc["Internal", "Fuel_L"]) if "Internal" in grp.index else 0.0
            borrow_fuel = float(grp.loc["Borrow", "Fuel_L"]) if "Borrow" in grp.index else 0.0
            internal = float(grp.loc["Internal", "CO2_kg"]) if "Internal" in grp.index else 0.0
            borrow = float(grp.loc["Borrow", "CO2_kg"]) if "Borrow" in grp.index else 0.0
            total = internal + borrow
            total_f = internal_fuel + borrow_fuel
            return {
                "type": "internal_vs_borrow",
                "total_CO2_kg": round(total, 2),
                "total_fuel_L": round(total_f, 2),
                "internal_CO2_kg": round(internal, 2),
                "borrow_CO2_kg": round(borrow, 2),
                "internal_fuel_L": round(internal_fuel, 2),
                "borrow_fuel_L": round(borrow_fuel, 2),
                "internal_pct": round(100 * _safe_div(internal, total), 1),
                "borrow_pct": round(100 * _safe_div(borrow, total), 1),
            }

        return {
            "type": "stage_total",
            "stage": "transport",
            "total_CO2_kg": round(total_co2, 2),
            "total_CO2_tonne": round(total_co2 / 1000, 4),
            "total_fuel_L": round(total_fuel, 2),
            "emission_factor_kgCO2_per_L": get_emission_factor(),
        }

    @_logged
    def calculate_compaction_payload(output: str = "totals", road_part: str = "") -> Dict[str, Any]:
        if compaction_raw_df().empty:  # TRENCH ADAPTATION 2
            return {"type": "status", "status": "not_found", "entity": "compaction",
                    "message": "No compaction tasks exist in the model."}
        df = compaction_df()
        df, _nf = _apply_roadpart(df, "compaction", road_part)
        if _nf:
            return _nf
        total_co2 = float(df["CO2_kg"].sum())
        total_fuel = float(df["Fuel_L"].sum())

        if output in {"by_zone", "by_roadpart"}:
            return {
                "type": "zone_breakdown",
                "stage": "compaction",
                "total_CO2_kg": round(total_co2, 2),
                "total_fuel_L": round(total_fuel, 2),
                "by_zone": df.groupby("RoadPart")[["Fuel_L", "CO2_kg"]].sum().round(2).to_dict("index"),
            }

        if output in {"by_task", "per_task"}:
            cols = ["RoadPart", "TaskName", "TaskType", "Resource", "TreatedVolume_m3", "Passes_N", "Pr_m3ph", "Time_h", "Fuel_L", "CO2_kg"]
            cols = [c for c in cols if c in df.columns]
            return {
                "type": "task_breakdown",
                "stage": "compaction",
                "total_CO2_kg": round(total_co2, 2),
                "total_fuel_L": round(total_fuel, 2),
                "tasks": df[cols].round(2).to_dict("records"),
            }

        if output == "cut_vs_fill":
            grp = df.groupby("TaskType")[["Fuel_L", "CO2_kg"]].sum()
            cut_fuel = float(grp.loc["Cut", "Fuel_L"]) if "Cut" in grp.index else 0.0
            fill_fuel = float(grp.loc["Fill", "Fuel_L"]) if "Fill" in grp.index else 0.0
            cut = float(grp.loc["Cut", "CO2_kg"]) if "Cut" in grp.index else 0.0
            fill = float(grp.loc["Fill", "CO2_kg"]) if "Fill" in grp.index else 0.0
            total = cut + fill
            total_f = cut_fuel + fill_fuel
            return {
                "type": "cut_vs_fill",
                "total_CO2_kg": round(total, 2),
                "total_fuel_L": round(total_f, 2),
                "cut_CO2_kg": round(cut, 2),
                "fill_CO2_kg": round(fill, 2),
                "cut_fuel_L": round(cut_fuel, 2),
                "fill_fuel_L": round(fill_fuel, 2),
                "cut_pct": round(100 * _safe_div(cut, total), 1),
                "fill_pct": round(100 * _safe_div(fill, total), 1),
            }

        return {
            "type": "stage_total",
            "stage": "compaction",
            "total_CO2_kg": round(total_co2, 2),
            "total_CO2_tonne": round(total_co2 / 1000, 4),
            "total_fuel_L": round(total_fuel, 2),
            "emission_factor_kgCO2_per_L": get_emission_factor(),
        }

    @_logged
    def calculate_excavation_payload(output: str = "totals", road_part: str = "") -> Dict[str, Any]:
        df = excavation_df()
        df, _nf = _apply_roadpart(df, "excavation", road_part)
        if _nf:
            return _nf
        total_co2 = float(df["CO2_kg"].sum())
        total_fuel = float(df["Fuel_L"].sum())

        if output in {"by_zone", "by_roadpart"}:
            return {
                "type": "zone_breakdown",
                "stage": "excavation",
                "total_CO2_kg": round(total_co2, 2),
                "total_fuel_L": round(total_fuel, 2),
                "by_zone": df.groupby("RoadPart")[["Fuel_L", "CO2_kg"]].sum().round(2).to_dict("index"),
            }

        if output in {"by_task", "per_task"}:
            cols = ["RoadPart", "TaskName", "Resource", "Cut_Bank_m3", "TotalOper_h", "Fuel_L", "CO2_kg"]
            cols = [c for c in cols if c in df.columns]
            return {
                "type": "task_breakdown",
                "stage": "excavation",
                "total_CO2_kg": round(total_co2, 2),
                "total_fuel_L": round(total_fuel, 2),
                "tasks": df[cols].round(2).to_dict("records"),
            }

        if output == "by_mode":
            idle_fuel = float(df["Fuel_Idle_L"].sum())
            move_fuel = float(df["Fuel_Move_L"].sum())
            work_fuel = float(df["Fuel_Work_L"].sum())
            ef = get_emission_factor()
            return {
                "type": "excavation_mode_split",
                "total_CO2_kg": round(total_co2, 2),
                "total_fuel_L": round(total_fuel, 2),
                "Fuel_Idle_L": round(idle_fuel, 2),
                "Fuel_Move_L": round(move_fuel, 2),
                "Fuel_Work_L": round(work_fuel, 2),
                "CO2_Idle_kg": round(idle_fuel * ef, 2),
                "CO2_Move_kg": round(move_fuel * ef, 2),
                "CO2_Work_kg": round(work_fuel * ef, 2),
            }

        return {
            "type": "stage_total",
            "stage": "excavation",
            "total_CO2_kg": round(total_co2, 2),
            "total_CO2_tonne": round(total_co2 / 1000, 4),
            "total_fuel_L": round(total_fuel, 2),
            "emission_factor_kgCO2_per_L": get_emission_factor(),
        }

    @_logged
    def project_total_payload() -> Dict[str, Any]:
        t = transport_df(); c = compaction_df(); e = excavation_df()
        t_co2, c_co2, e_co2 = float(t["CO2_kg"].sum()), float(c["CO2_kg"].sum()), float(e["CO2_kg"].sum())
        t_f, c_f, e_f = float(t["Fuel_L"].sum()), float(c["Fuel_L"].sum()), float(e["Fuel_L"].sum())
        total = t_co2 + c_co2 + e_co2
        fuel_total = t_f + c_f + e_f
        return {
            "type": "project_total",
            "transport_CO2_kg": round(t_co2, 2),
            "compaction_CO2_kg": round(c_co2, 2),
            "excavation_CO2_kg": round(e_co2, 2),
            "total_CO2_kg": round(total, 2),
            "total_CO2_tonne": round(total / 1000, 4),
            "transport_fuel_L": round(t_f, 2),
            "compaction_fuel_L": round(c_f, 2),
            "excavation_fuel_L": round(e_f, 2),
            "total_fuel_L": round(fuel_total, 2),
            "transport_share_pct": round(100 * _safe_div(t_co2, total), 1),
            "compaction_share_pct": round(100 * _safe_div(c_co2, total), 1),
            "excavation_share_pct": round(100 * _safe_div(e_co2, total), 1),
            "emission_factor_kgCO2_per_L": get_emission_factor(),
            "stages_not_in_model": [n for n, d in (("transport", t), ("compaction", c), ("excavation", e)) if d.empty],
        }

    @_logged
    def compare_stages_payload() -> Dict[str, Any]:
        d = project_total_payload()
        combined_ce = d["compaction_CO2_kg"] + d["excavation_CO2_kg"]
        stages = [
            {"stage": "transport", "CO2_kg": d["transport_CO2_kg"], "Fuel_L": d["transport_fuel_L"], "share_pct": d["transport_share_pct"]},
            {"stage": "compaction", "CO2_kg": d["compaction_CO2_kg"], "Fuel_L": d["compaction_fuel_L"], "share_pct": d["compaction_share_pct"]},
            {"stage": "excavation", "CO2_kg": d["excavation_CO2_kg"], "Fuel_L": d["excavation_fuel_L"], "share_pct": d["excavation_share_pct"]},
        ]
        ranked = sorted(stages, key=lambda x: x["CO2_kg"], reverse=True)
        return {
            "type": "stage_comparison",
            "total_CO2_kg": d["total_CO2_kg"],
            "total_fuel_L": d["total_fuel_L"],
            "combined_compaction_excavation_CO2_kg": round(combined_ce, 2),
            "transport_vs_combined_ratio": round(_safe_div(d["transport_CO2_kg"], combined_ce), 4),
            "stages_ranked": ranked,
            "dominant_stage": ranked[0]["stage"],
        }

    @_logged
    def roadpart_stage_payload() -> Dict[str, Any]:
        t = transport_df().groupby("RoadPart")[["Fuel_L", "CO2_kg"]].sum().rename(columns={"Fuel_L": "TransportFuel_L", "CO2_kg": "TransportCO2_kg"})
        c = compaction_df().groupby("RoadPart")[["Fuel_L", "CO2_kg"]].sum().rename(columns={"Fuel_L": "CompactionFuel_L", "CO2_kg": "CompactionCO2_kg"})
        e = excavation_df().groupby("RoadPart")[["Fuel_L", "CO2_kg"]].sum().rename(columns={"Fuel_L": "ExcavationFuel_L", "CO2_kg": "ExcavationCO2_kg"})
        out = t.join(c, how="outer").join(e, how="outer").fillna(0)
        out["TotalCO2_kg"] = out["TransportCO2_kg"] + out["CompactionCO2_kg"] + out["ExcavationCO2_kg"]
        out["TotalFuel_L"] = out["TransportFuel_L"] + out["CompactionFuel_L"] + out["ExcavationFuel_L"]
        out = out.reset_index().sort_values("TotalCO2_kg", ascending=False).round(2)
        return {"type": "roadpart_stage_breakdown", "rows": out.to_dict("records")}

    @_logged
    def identify_hotspot_payload(stage: str = "total") -> Dict[str, Any]:
        _abs = _stage_absent(stage)
        if _abs:
            return _abs
        if stage == "total":
            rows = pd.DataFrame(roadpart_stage_payload()["rows"])
            ranked = rows[["RoadPart", "TotalFuel_L", "TotalCO2_kg"]].rename(columns={"TotalFuel_L": "Fuel_L", "TotalCO2_kg": "CO2_kg"})
        else:
            df_map = {"transport": transport_df(), "compaction": compaction_df(), "excavation": excavation_df()}
            df = df_map[stage]
            ranked = df.groupby("RoadPart")[["Fuel_L", "CO2_kg"]].sum().reset_index().sort_values("CO2_kg", ascending=False).round(2)

        total = float(ranked["CO2_kg"].sum())
        top = ranked.iloc[0]
        out = {
            "type": "hotspot",
            "stage": stage,
            "RoadPart": top["RoadPart"],
            "CO2_kg": float(top["CO2_kg"]),
            "Fuel_L": float(top.get("Fuel_L", 0)),
            "hotspot_zone": top["RoadPart"],
            "hotspot_CO2_kg": float(top["CO2_kg"]),
            "hotspot_fuel_L": float(top.get("Fuel_L", 0)),
            "hotspot_share_pct": round(100 * _safe_div(float(top["CO2_kg"]), total), 1),
            "all_zones_ranked": ranked.to_dict("records"),
        }
        if stage == "excavation":
            out["driver"] = "highest excavation workload represented by cut volume under the shared excavator mode model"
        return out

    @_logged
    def lowest_vs_hotspot_payload() -> Dict[str, Any]:
        rows = pd.DataFrame(roadpart_stage_payload()["rows"])
        rows = rows.sort_values("TotalCO2_kg", ascending=False)
        hot = rows.iloc[0]
        low = rows.iloc[-1]
        return {
            "type": "lowest_vs_hotspot",
            "hotspot_zone": hot["RoadPart"],
            "hotspot_CO2_kg": float(hot["TotalCO2_kg"]),
            "lowest_zone": low["RoadPart"],
            "lowest_CO2_kg": float(low["TotalCO2_kg"]),
            "difference_CO2_kg": round(float(hot["TotalCO2_kg"] - low["TotalCO2_kg"]), 2),
            "ratio": round(_safe_div(float(hot["TotalCO2_kg"]), float(low["TotalCO2_kg"])), 2) if float(low["TotalCO2_kg"]) else None,
            "rows": rows[["RoadPart", "TotalFuel_L", "TotalCO2_kg"]].round(2).to_dict("records"),
        }

    @_logged
    def roadpart_rank_payload() -> Dict[str, Any]:
        rows = pd.DataFrame(roadpart_stage_payload()["rows"])
        rows = rows.sort_values("TotalCO2_kg", ascending=False).reset_index(drop=True)
        total = float(rows["TotalCO2_kg"].sum())
        top_two = float(rows.head(2)["TotalCO2_kg"].sum())
        rows["Share_pct"] = rows["TotalCO2_kg"].apply(lambda x: round(100 * _safe_div(float(x), total), 1))
        return {
            "type": "roadpart_rank",
            "total_CO2_kg": round(total, 2),
            "top_two_zones": rows.head(2)["RoadPart"].tolist(),
            "top_two_CO2_kg": round(top_two, 2),
            "top_two_share_pct": round(100 * _safe_div(top_two, total), 1),
            "top_two_exceed_half": bool(top_two > 0.5 * total),
            "rows": rows[["RoadPart", "TotalFuel_L", "TotalCO2_kg", "Share_pct"]].round(2).to_dict("records"),
        }

    @_logged
    def _invalid_change(delta_pct: float) -> Optional[Dict[str, Any]]:
        """Data check: a change of -100% or more makes the parameter zero or negative."""
        if delta_pct <= -100.0:
            return {
                "type": "status", "status": "invalid_input",
                "message": f"A change of {delta_pct:g}% would make the parameter zero or negative. "
                           "Please give a reduction smaller than 100%.",
            }
        return None

    def sensitivity_payload(stage: str, param: str, delta_pct: float) -> Dict[str, Any]:
        _abs = _stage_absent(stage)
        if _abs:
            return _abs
        bad = _invalid_change(delta_pct)
        if bad:
            return bad
        factor = 1 + delta_pct / 100.0
        if stage == "transport":
            base_df, raw_df, compute = transport_df(), transport_raw_df(), compute_transport
        elif stage == "compaction":
            base_df, raw_df, compute = compaction_df(), compaction_raw_df(), compute_compaction
        elif stage == "excavation":
            base_df, raw_df, compute = excavation_df(), excavation_raw_df(), compute_excavation
        else:
            return {"error": "stage must be transport | compaction | excavation"}

        if param not in raw_df.columns:
            return {"error": f"'{param}' not found.", "available": list(raw_df.columns)}

        base_co2 = float(base_df["CO2_kg"].sum())
        base_fuel = float(base_df["Fuel_L"].sum())
        mod_df = raw_df.copy()
        mod_df[param] = pd.to_numeric(mod_df[param], errors="coerce") * factor
        new_df = compute(mod_df)
        new_co2 = float(new_df["CO2_kg"].sum())
        new_fuel = float(new_df["Fuel_L"].sum())

        return {
            "type": "sensitivity",
            "stage": stage,
            "parameter": param,
            "change_pct": delta_pct,
            "delta_pct": delta_pct,
            "base_CO2_kg": round(base_co2, 2),
            "new_CO2_kg": round(new_co2, 2),
            "delta_CO2_kg": round(new_co2 - base_co2, 2),
            "impact_pct": round(100 * _safe_div(new_co2 - base_co2, base_co2), 2),
            "base_fuel_L": round(base_fuel, 2),
            "new_fuel_L": round(new_fuel, 2),
            "delta_fuel_L": round(new_fuel - base_fuel, 2),
            "direction": "increase" if new_co2 > base_co2 else "decrease" if new_co2 < base_co2 else "no change",
        }

    @_logged
    def sensitivity_sweep_payload(stage: str, delta_pct: float = 10.0, mode: str = "increase") -> Dict[str, Any]:
        _abs = _stage_absent(stage)
        if _abs:
            return _abs
        params = {
            "transport": ["RoundTrip_m", "SpeedLoaded_mps", "SpeedEmpty_mps", "LF_Loaded", "LF_Empty", "FuelRate_Lph", "Capacity_m3"],
            "compaction": ["Passes_N", "Speed_kmh", "LF", "FuelRate_Lph", "Width_m", "Thickness_mm"],
            "excavation": ["LF", "FuelRate_Lph", "Cycle_min", "Bucket_m3"],
        }
        directions = [-abs(delta_pct), abs(delta_pct)] if mode == "both" else [delta_pct]
        results = []
        for p in params.get(stage, []):
            for dlt in directions:
                r = sensitivity_payload(stage, p, dlt)
                if "error" not in r:
                    results.append(r)
        ranked = sorted(results, key=lambda x: abs(x["impact_pct"]), reverse=True)
        for i, r in enumerate(ranked, start=1):
            r["impact_rank"] = i
            r["abs_delta_CO2_kg"] = abs(r["delta_CO2_kg"])
        return {
            "type": "sensitivity_sweep",
            "stage": stage,
            "delta_pct": delta_pct,
            "mode": mode,
            "ranking": ranked,
            "parameters_ranked_by_impact": ranked,
            "most_sensitive_param": ranked[0]["parameter"] if ranked else None,
            "least_sensitive_param": ranked[-1]["parameter"] if ranked else None,
        }

    def favourable_delta(stage: str, param: str, magnitude: float = 10.0) -> float:
        if param in {"FuelRate_Lph", "LF", "LF_Loaded", "LF_Empty", "RoundTrip_m", "Passes_N", "Cycle_min"}:
            return -abs(magnitude)
        if param in {"SpeedLoaded_mps", "SpeedEmpty_mps", "Speed_kmh", "Capacity_m3", "Width_m", "Thickness_mm", "Bucket_m3"}:
            return abs(magnitude)
        return -abs(magnitude)

    @_logged
    def favourable_sweep_payload(stage: str, magnitude: float = 10.0) -> Dict[str, Any]:
        _abs = _stage_absent(stage)
        if _abs:
            return _abs
        params = {
            "transport": ["RoundTrip_m", "SpeedLoaded_mps", "SpeedEmpty_mps", "LF_Loaded", "LF_Empty", "FuelRate_Lph", "Capacity_m3"],
            "compaction": ["Passes_N", "Speed_kmh", "LF", "FuelRate_Lph", "Width_m", "Thickness_mm"],
            "excavation": ["LF", "FuelRate_Lph", "Cycle_min", "Bucket_m3"],
        }
        results = []
        for p in params.get(stage, []):
            r = sensitivity_payload(stage, p, favourable_delta(stage, p, magnitude))
            if "error" not in r:
                results.append(r)
        # q42 deterministic tie priority
        tie_priority = {
            "FuelRate_Lph": 0,
            "RoundTrip_m": 1,
            "Passes_N": 2,
            "LF": 3,
            "LF_Loaded": 4,
            "LF_Empty": 5,
            "SpeedLoaded_mps": 6,
            "SpeedEmpty_mps": 7,
            "Speed_kmh": 8,
            "Capacity_m3": 9,
            "Width_m": 10,
            "Thickness_mm": 11,
            "Cycle_min": 12,
            "Bucket_m3": 13,
        }
        ranked = sorted(
            results,
            key=lambda x: (
                round(float(x.get("delta_CO2_kg", 0)), 2),
                tie_priority.get(x.get("parameter"), 99)
            )
        )  # most negative first; deterministic tie-break
        for i, r in enumerate(ranked, start=1):
            r["impact_rank"] = i
            r["abs_delta_CO2_kg"] = abs(r["delta_CO2_kg"])
        return {
            "type": "favourable_sweep",
            "stage": stage,
            "magnitude_pct": magnitude,
            "ranking": ranked,
            "parameters_ranked_by_saving": ranked,
            "best_parameter": ranked[0]["parameter"] if ranked else None,
            "best_saving_CO2_kg": abs(ranked[0]["delta_CO2_kg"]) if ranked else None,
        }

    @_logged
    def combined_sensitivity_payload(stage: str, changes: List[Tuple[str, float]]) -> Dict[str, Any]:
        _abs = _stage_absent(stage)
        if _abs:
            return _abs
        for _p, _d in changes:
            bad = _invalid_change(_d)
            if bad:
                return bad
        if stage == "transport":
            base_df, raw_df, compute = transport_df(), transport_raw_df(), compute_transport
        elif stage == "compaction":
            base_df, raw_df, compute = compaction_df(), compaction_raw_df(), compute_compaction
        elif stage == "excavation":
            base_df, raw_df, compute = excavation_df(), excavation_raw_df(), compute_excavation
        else:
            return {"error": "stage must be transport | compaction | excavation"}
        mod_df = raw_df.copy()
        applied = []
        for param, delta in changes:
            if param not in mod_df.columns:
                continue
            mod_df[param] = pd.to_numeric(mod_df[param], errors="coerce") * (1 + delta / 100.0)
            applied.append({"parameter": param, "delta_pct": delta})
        base_co2 = float(base_df["CO2_kg"].sum()); base_fuel = float(base_df["Fuel_L"].sum())
        new_df = compute(mod_df)
        new_co2 = float(new_df["CO2_kg"].sum()); new_fuel = float(new_df["Fuel_L"].sum())
        return {
            "type": "combined_sensitivity",
            "stage": stage,
            "changes": applied,
            "base_CO2_kg": round(base_co2, 2),
            "new_CO2_kg": round(new_co2, 2),
            "delta_CO2_kg": round(new_co2 - base_co2, 2),
            "impact_pct": round(100 * _safe_div(new_co2 - base_co2, base_co2), 2),
            "base_fuel_L": round(base_fuel, 2),
            "new_fuel_L": round(new_fuel, 2),
            "delta_fuel_L": round(new_fuel - base_fuel, 2),
            "direction": "increase" if new_co2 > base_co2 else "decrease" if new_co2 < base_co2 else "no change",
        }

    @_logged
    def all_stage_best_reduction_payload(magnitude: float = 10.0) -> Dict[str, Any]:
        rows = []
        for stg in ["transport", "compaction", "excavation"]:
            r = favourable_sweep_payload(stg, magnitude)
            for item in r.get("parameters_ranked_by_saving", []):
                if item.get("delta_CO2_kg", 0) < 0:
                    rows.append(item)
        tie_priority = {
            "FuelRate_Lph": 0,
            "RoundTrip_m": 1,
            "Passes_N": 2,
            "LF": 3,
            "LF_Loaded": 4,
            "LF_Empty": 5,
            "SpeedLoaded_mps": 6,
            "SpeedEmpty_mps": 7,
            "Speed_kmh": 8,
            "Capacity_m3": 9,
            "Width_m": 10,
            "Thickness_mm": 11,
            "Cycle_min": 12,
            "Bucket_m3": 13,
        }
        ranked = sorted(
            rows,
            key=lambda x: (
                round(float(x.get("delta_CO2_kg", 0)), 2),
                tie_priority.get(x.get("parameter"), 99)
            )
        )
        return {
            "type": "all_stage_best_reduction",
            "magnitude_pct": magnitude,
            "best": ranked[0] if ranked else None,
            "ranking": ranked,
            "rows": ranked,
        }

    @_logged
    def validate_graph_readiness_payload() -> Dict[str, Any]:
        q = """
        MATCH (p:IfcPropertySingleValue)-[:NominalValue]->(v)
        WHERE p.Name IN [
          'DieselEF_kgCO2_per_L',
          'TransportVolume_Loose_m3',
          'InternalRoundTripDistance_m',
          'BorrowPitRoundTripDistance_m',
          'ShrinkFactor_CompactedPerBank',
          'SwellFactor_LoosePerBank',
          'BucketCapacityBasis'
        ]
        RETURN p.Name AS property, count(v.wrappedValue) AS count_with_value
        ORDER BY property
        """
        return {"type": "graph_validation", "checks": run_cypher(q)}

    # ------------------------------------------------------------------
    # Tools for fallback LLM agents
    # ------------------------------------------------------------------
    _OUTPUTS = ("output: totals | by_zone (per road part) | by_task | internal_vs_borrow (transport) | "
                "cut_vs_fill (compaction) | by_mode (excavation). road_part: optional id such as RP_0000_0050.")

    @function_tool(strict_mode=False, description_override="Transport (hauling) fuel and CO2 from the graph. " + _OUTPUTS)
    def calculate_transport_co2(output: str = "totals", road_part: str = "") -> str:
        return json.dumps(calculate_transport_payload(output, road_part))

    @function_tool(strict_mode=False, description_override="Compaction fuel and CO2 from the graph. " + _OUTPUTS)
    def calculate_compaction_co2(output: str = "totals", road_part: str = "") -> str:
        return json.dumps(calculate_compaction_payload(output, road_part))

    @function_tool(strict_mode=False, description_override="Excavation fuel and CO2 from the graph. " + _OUTPUTS)
    def calculate_excavation_co2(output: str = "totals", road_part: str = "") -> str:
        return json.dumps(calculate_excavation_payload(output, road_part))

    @function_tool(strict_mode=False)
    def get_project_total_co2() -> str:
        """Project total fuel and CO2 for all three stages, with each stage's share."""
        return json.dumps(project_total_payload())

    @function_tool(strict_mode=False)
    def compare_stages() -> str:
        """Compare the three stages (CO2, fuel, share)."""
        return json.dumps(compare_stages_payload())

    @function_tool(strict_mode=False)
    def identify_hotspot(stage: str = "total") -> str:
        """Road part with the highest CO2. stage: total | transport | compaction | excavation."""
        return json.dumps(identify_hotspot_payload(stage))

    @function_tool(strict_mode=False)
    def rank_roadparts() -> str:
        """Rank all road parts by total CO2, with shares."""
        return json.dumps(roadpart_rank_payload())

    _PARAMS_DOC = ("Parameters: transport RoundTrip_m, SpeedLoaded_mps, SpeedEmpty_mps, LF_Loaded, LF_Empty, FuelRate_Lph, "
                   "Capacity_m3; compaction Passes_N, Speed_kmh, LF, FuelRate_Lph, Width_m, Thickness_mm; "
                   "excavation LF, FuelRate_Lph, Cycle_min, Bucket_m3.")

    @function_tool(strict_mode=False, description_override="Change one parameter by delta_pct percent (negative = decrease) and return the CO2 change. " + _PARAMS_DOC)
    def run_sensitivity(stage: str, param: str, delta_pct: float) -> str:
        return json.dumps(sensitivity_payload(stage, param, delta_pct))

    @function_tool(strict_mode=False)
    def run_sensitivity_sweep(stage: str, delta_pct: float = 10.0, mode: str = "increase") -> str:
        """Rank all parameters of a stage by CO2 impact. mode: increase | decrease | both (tests +x% and -x%)."""
        d = abs(delta_pct)
        return json.dumps(sensitivity_sweep_payload(stage, -d if mode == "decrease" else d, "both" if mode == "both" else "increase"))

    @function_tool(strict_mode=False)
    def run_favourable_sweep(stage: str, magnitude_pct: float = 10.0) -> str:
        """Rank the parameters of a stage by CO2 saving when each is changed by magnitude_pct in its favourable direction."""
        return json.dumps(favourable_sweep_payload(stage, magnitude_pct))

    @function_tool(strict_mode=False, description_override="Apply two parameter changes of one stage together and return the combined CO2 change. " + _PARAMS_DOC)
    def run_combined_sensitivity(stage: str, param_1: str, delta_pct_1: float, param_2: str, delta_pct_2: float) -> str:
        return json.dumps(combined_sensitivity_payload(stage, [(param_1, delta_pct_1), (param_2, delta_pct_2)]))

    @function_tool(strict_mode=False)
    def best_reduction_across_stages(magnitude_pct: float = 10.0) -> str:
        """Find the single parameter-stage pair with the largest CO2 reduction for a favourable change of magnitude_pct."""
        return json.dumps(all_stage_best_reduction_payload(magnitude_pct))

    @function_tool(strict_mode=False)
    def validate_graph_readiness() -> str:
        """Check that the graph holds the data needed for the calculations."""
        return json.dumps(validate_graph_readiness_payload())

    # ------------------------------------------------------------------
    # Deterministic router for the 45 evaluation questions
    # ------------------------------------------------------------------
    def _json(data: Any) -> str:
        return json.dumps(data, indent=2, ensure_ascii=False)

    def _split_queries(raw: str) -> List[str]:
        raw = raw or ""
        return [p.strip() for p in re.split(r"\n\s*\n", raw.strip()) if p.strip()]

    def _infer_stage(low: str) -> Optional[str]:
        if any(k in low for k in ["project", "grand total", "all stages", "overall", "whole project", "total project"]):
            if not any(s in low for s in ["transport", "compaction", "excavation", "borrow", "internal"]):
                return "total"
        if any(k in low for k in ["transport", "haul", "hauling", "borrow", "internal", "scraper", "tt_", "loaded speed", "empty speed", "empty return", "round-trip", "round trip", "capacity"]):
            return "transport"
        if any(k in low for k in ["compaction", "compact", "roller", "passes", "fill"]):  # TRENCH ADAPTATION 5: "cut" removed (cut = excavation here)
            return "compaction"
        if any(k in low for k in ["excavation", "excavate", "exc_", "bucket", "idle", "move", "work mode", "mode", "excavator", "cycle"]):
            return "excavation"
        if any(k in low for k in ["total co2", "total co₂", "total fuel", "co₂ totals", "co2 totals"]):
            return "total"
        return None

    def _infer_output(low: str) -> str:
        if "side by side" in low or "all three stages" in low or "from all three stages" in low:
            return "roadpart_stage"
        if "per task" in low or "by task" in low or "task-level" in low:
            return "by_task"
        if "fuel split" in low or "by mode" in low or "idle" in low or ("move" in low and "work" in low):
            return "by_mode"
        if "by roadpart" in low or "per roadpart" in low or "by zone" in low or "per zone" in low:
            return "by_zone"
        if "internal" in low and "borrow" in low:
            return "internal_vs_borrow"
        if "cut" in low and "fill" in low:
            return "cut_vs_fill"
        return "totals"

    def _parse_delta(low: str) -> float:
        m = re.search(r"([+-]?\d+(\.\d+)?)\s*%", low)
        if not m:
            return 10.0
        raw = float(m.group(1))
        if raw < 0:
            return raw
        magnitude = abs(raw)
        positive_terms = ["increase", "increases", "increased", "rise", "rises", "rose", "raised", "raising", "raise", "higher"]
        negative_terms = [
            "cut", "cuts", "reduced", "reduce", "reduces", "reduction", "decrease", "decreases",
            "decreased", "drops", "drop", "dropped", "lower", "lowers", "lowered", "less", "saving", "fall", "falls", "fell", "decline"
        ]
        if "speed" in low and any(term in low for term in ["improve", "improved", "improving", "benefit"]):
            return magnitude
        if "load factor" in low and any(term in low for term in ["improve", "improved", "improving", "better scheduling", "avoided", "avoid"]):
            # In the implemented formula LF is a multiplier. Treat a stated +18% LF change as parameter increase.
            return magnitude
        if any(term in low for term in positive_terms):
            return magnitude
        if any(term in low for term in negative_terms):
            return -magnitude
        return magnitude

    _PARAM_MAP = {
        "transport": [
            ("round-trip", "RoundTrip_m"), ("round trip", "RoundTrip_m"), ("roundtrip", "RoundTrip_m"),
            ("haul distance", "RoundTrip_m"), ("distance", "RoundTrip_m"),
            ("loaded speed", "SpeedLoaded_mps"), ("empty return speed", "SpeedEmpty_mps"), ("empty speed", "SpeedEmpty_mps"),
            ("loaded load factor", "LF_Loaded"), ("loaded lf", "LF_Loaded"),
            ("empty load factor", "LF_Empty"), ("empty lf", "LF_Empty"),
            ("load factor", "LF_Loaded"), ("fuel rate", "FuelRate_Lph"), ("fuelrate", "FuelRate_Lph"),
            ("capacity", "Capacity_m3"),
        ],
        "compaction": [
            ("passes", "Passes_N"), ("pass", "Passes_N"), ("roller speed", "Speed_kmh"), ("speed", "Speed_kmh"),
            ("load factor", "LF"), ("fuel rate", "FuelRate_Lph"), ("fuelrate", "FuelRate_Lph"),
            ("width", "Width_m"), ("thickness", "Thickness_mm"),
        ],
        "excavation": [
            ("load factor", "LF"), ("fuel rate", "FuelRate_Lph"), ("fuelrate", "FuelRate_Lph"),
            ("cycle", "Cycle_min"), ("bucket", "Bucket_m3"),
        ],
    }

    def _parse_sensitivity(low: str) -> Optional[Dict[str, Any]]:
        words = ["what if", "sensitivity", "sensitive", "impact", "increase", "decrease", "reduce", "reduction", "change", "affect", "rise", "drop", "cut", "improve", "benefit", "avoided", "perturbation", "varied", "fall", "rose", "raise", "lower", "decline"]
        if not any(w in low for w in words):
            return None
        stage = _infer_stage(low)
        if stage not in {"transport", "compaction", "excavation"}:
            return None
        if "rank" in low or ("which" in low and ("sensitive" in low or "greatest" in low or "critical" in low)):
            mode = "both" if "±" in low or "+/-" in low or "perturbation" in low else "increase"
            if "improved" in low or "saving" in low or "reduction" in low or "benefit" in low:
                return {"stage": stage, "favourable": True, "delta_pct": abs(_parse_delta(low))}
            return {"stage": stage, "sweep": True, "mode": mode, "delta_pct": abs(_parse_delta(low))}
        for key, param in _PARAM_MAP[stage]:
            if key in low:
                return {"stage": stage, "param": param, "delta_pct": _parse_delta(low)}
        return {"stage": stage, "sweep": True, "mode": "increase", "delta_pct": abs(_parse_delta(low))}

    def _definition_answer(low: str) -> Optional[str]:
        if ("what is" in low or "define" in low or "explain" in low) and "load factor" in low:
            return (
                "Load Factor in Project Shahzad means actual working time divided by total operating time. "
                "It is a time-efficiency ratio, not payload divided by capacity. "
                "Under the implemented model, increasing Load Factor increases fuel use and CO2."
            )
        return None

    _RP_PATTERN = re.compile(r"\brp[_\s-]?(\d{3,4})[_\s-]+(\d{3,4}(?:p\d+)?)\b")

    def _entity_check(low: str) -> Optional[str]:
        """Data check: a road part named in the question must exist (and have rows for the asked stage)."""
        found = [f"RP_{a.zfill(4)}_{b.zfill(4) if b.isdigit() else b}" for a, b in _RP_PATTERN.findall(low)]
        if not found:
            return None
        frames = {"transport": transport_raw_df(), "compaction": compaction_raw_df(), "excavation": excavation_raw_df()}
        known = set()
        for d in frames.values():
            known |= set(d["RoadPart"].astype(str))
        stage = _infer_stage(low)
        for rp in found:
            if rp not in known:
                return _json({"type": "status", "status": "not_found", "entity": rp,
                              "message": f"{rp} is not in the model."})
            if stage in frames and rp not in set(frames[stage]["RoadPart"].astype(str)):
                return _json({"type": "status", "status": "not_found", "entity": rp, "stage": stage,
                              "message": f"No {stage} task exists for {rp} in the model."})
        # valid road part + a stage + a plain total: answer for that road part only
        if len(found) == 1 and stage in frames and _infer_output(low) == "totals" and _parse_sensitivity(low) is None:
            fn = {"transport": calculate_transport_payload, "compaction": calculate_compaction_payload,
                  "excavation": calculate_excavation_payload}[stage]
            return _json(fn("totals", found[0]))
        return None

    def _handle_one(prompt: str) -> Optional[str]:
        low = (prompt or "").lower().strip()
        # TRENCH ADAPTATION 4: in the trench model the zone (IfcRoadPart) is called a trench; same unit, different name
        low = re.sub(r"\btrenches\b", "roadparts", re.sub(r"\btrench\b", "roadpart", low))
        # TRENCH ADAPTATION 5: in the trench model all excavation is IfcEarthworksCut, so "cut" as a noun = excavation
        low = re.sub(r"\bcuts?(?=\s+(?:section|sections|carbon|co2|co₂|emission|emissions|volume|volumes|work|stage|activity|fuel consumption|fuel use)\b)", "excavation", low)
        if not low:
            return ""
        _nf = _entity_check(low)
        if _nf is not None:
            return _nf

        # Router safety check: do not answer blindly when the question is not a plain request.
        # (a) Premise rule: a claim before the question ("Since ...", "Because ...") must be
        #     checked against the numbers, so the LLM supervisor handles it.
        if re.match(r"\s*(since|because|given that|given|assuming|as)\b", low):
            return None
        # (b) Several requests in one sentence ("... and also ...") are not answered by the
        #     first keyword alone; they go to the LLM supervisor (a splitter is added later).
        if re.search(r"\band also\b|\balso\b", low):
            return None
        if "validate" in low and "graph" in low:
            return _json(validate_graph_readiness_payload())


        # --------------------------------------------------------------
        # General intent rules (checked before the sensitivity parser, because words such as
        # "cut" (soil cut) or "change" also appear in non-sensitivity questions).
        # --------------------------------------------------------------
        stage0 = _infer_stage(low)

        # Share / percentage of the project total
        if (
            any(w in low for w in ["percentage", "percent", "share"])
            and stage0 in {"transport", "compaction", "excavation"}
            and ("total" in low or "project" in low or "whole" in low)
            and ("co2" in low or "co₂" in low)
        ):
            return _json(project_total_payload())

        # Per-task output for a stage
        if stage0 in {"transport", "compaction", "excavation"} and any(
            k in low for k in ["per task", "by task", "task-level", "each task"]
        ):
            return _json({"transport": calculate_transport_payload, "compaction": calculate_compaction_payload,
                          "excavation": calculate_excavation_payload}[stage0]("by_task"))

        # Compare two groups inside one stage
        if "compare" in low and "cut" in low and "fill" in low:
            return _json(calculate_compaction_payload("cut_vs_fill"))
        if "compare" in low and "borrow" in low and "internal" in low:
            return _json(calculate_transport_payload("internal_vs_borrow"))

        # "most critical driver" / "varied by x%": test both directions
        if stage0 in {"transport", "compaction", "excavation"} and (
            "critical driver" in low or "most critical" in low or "varied by" in low
        ):
            return _json(sensitivity_sweep_payload(stage0, abs(_parse_delta(low)), "both"))

        # Two or more parameter changes in one question: apply them together
        if stage0 in {"transport", "compaction", "excavation"} and any(
            w in low for w in ["combined", "simultaneously", "together", "both"]
        ):
            changes = []
            for clause in re.split(r"\band\b|,|;", low):
                if "%" not in clause:
                    continue
                for key, param in _PARAM_MAP[stage0]:
                    if key in clause:
                        if param not in [c[0] for c in changes]:
                            changes.append((param, _parse_delta(clause)))
                        break
            if len(changes) >= 2:
                return _json(combined_sensitivity_payload(stage0, changes))

        definition = _definition_answer(low)
        sens = _parse_sensitivity(low)
        if definition and sens:
            if sens.get("favourable"):
                result = favourable_sweep_payload(sens["stage"], sens.get("delta_pct", 10.0))
            elif sens.get("sweep"):
                result = sensitivity_sweep_payload(sens["stage"], sens.get("delta_pct", 10.0), sens.get("mode", "increase"))
            else:
                result = sensitivity_payload(sens["stage"], sens["param"], sens["delta_pct"])
            return definition + "\n\n" + _json(result)
        if definition:
            return definition

        # Special multi-parameter and cross-stage sensitivity queries
        if "across all three stages" in low and ("largest" in low or "greatest" in low) and "reduction" in low:
            return _json(all_stage_best_reduction_payload(10.0))

        if sens:
            if sens.get("favourable"):
                return _json(favourable_sweep_payload(sens["stage"], sens.get("delta_pct", 10.0)))
            if sens.get("sweep"):
                return _json(sensitivity_sweep_payload(sens["stage"], sens.get("delta_pct", 10.0), sens.get("mode", "increase")))
            return _json(sensitivity_payload(sens["stage"], sens["param"], sens["delta_pct"]))

        # RoadPart side-by-side and ranking queries
        if "side by side" in low or "for each roadpart" in low or "all three stages side" in low:
            return _json(roadpart_stage_payload())
        if "rank all roadparts" in low or "top two" in low or "more than half" in low:
            return _json(roadpart_rank_payload())
        if "lowest" in low and ("hotspot" in low or "highest" in low):
            return _json(lowest_vs_hotspot_payload())

        # Comparisons and hotspots
        if "combined" in low and "compaction" in low and "excavation" in low and "transport" in low:
            return _json(compare_stages_payload())
        if "compare" in low and "borrow" in low and "internal" in low:
            return _json(calculate_transport_payload("internal_vs_borrow"))
        if "borrow" in low and "internal" in low and "fuel" in low:
            return _json(calculate_transport_payload("internal_vs_borrow"))
        if "compare" in low and "cut" in low and "fill" in low:
            return _json(calculate_compaction_payload("cut_vs_fill"))
        if "which stage" in low or ("contributes the most" in low and "stage" in low):
            return _json(compare_stages_payload())
        if "hotspot" in low or "highest" in low or "biggest" in low or "dominant zone" in low:
            stage = _infer_stage(low)
            if stage not in {"transport", "compaction", "excavation"}:
                stage = "total"
            return _json(identify_hotspot_payload(stage))

        # Standard calculation and breakdowns
        stage = _infer_stage(low)
        output = _infer_output(low)
        if stage == "total" or ("overall" in low and ("fuel" in low or "co2" in low or "co₂" in low)):
            return _json(project_total_payload())
        if stage == "transport":
            return _json(calculate_transport_payload(output))
        if stage == "compaction":
            return _json(calculate_compaction_payload(output))
        if stage == "excavation":
            return _json(calculate_excavation_payload(output))

        return None

    _RULES = SHARED_RULES

    # ------------------------------------------------------------------
    # Fallback LLM MAS agents for unusual prompts
    # ------------------------------------------------------------------
    transport_agent = Agent(
        name="TransportAgent",
        model=model,
        instructions="Transport CO2 only. Always call calculate_transport_co2 before giving numbers." + _RULES,
        tools=[calculate_transport_co2],
    )
    compaction_agent = Agent(
        name="CompactionAgent",
        model=model,
        instructions="Compaction CO2 only. Always call calculate_compaction_co2 before giving numbers." + _RULES,
        tools=[calculate_compaction_co2],
    )
    excavation_agent = Agent(
        name="ExcavationAgent",
        model=model,
        instructions="Excavation CO2 only. Always call calculate_excavation_co2 before giving numbers." + _RULES,
        tools=[calculate_excavation_co2],
    )
    analyst_agent = Agent(
        name="AnalystAgent",
        model=model,
        instructions="Project totals, stage comparisons, rankings, and hotspots. Always call tools before numbers." + _RULES,
        tools=[get_project_total_co2, compare_stages, identify_hotspot, rank_roadparts],
    )
    sensitivity_agent = Agent(
        name="SensitivityAgent",
        model=model,
        instructions="Sensitivity analysis only. Always call a sensitivity tool before giving numbers." + _RULES,
        tools=[run_sensitivity, run_sensitivity_sweep, run_favourable_sweep, run_combined_sensitivity, best_reduction_across_stages],
    )
    supervisor = Agent(
        name="EarthworkSupervisor",
        model=model,
        instructions="Project Shahzad supervisor. Route to specialist agents. Never invent CO2 numbers." + _RULES,
        handoffs=[transport_agent, compaction_agent, excavation_agent, analyst_agent, sensitivity_agent],
        tools=[validate_graph_readiness],
    )
    _analyst_tools = [get_project_total_co2, compare_stages, identify_hotspot, rank_roadparts]
    if architecture == "supervisor":
        entry_agent = supervisor
    elif architecture == "no_supervisor":
        # M3: no supervisor. An entry agent with the analysis tools can hand off to the specialists.
        entry_agent = Agent(
            name="AnalystAgent",
            model=model,
            instructions=(
                "Entry specialist (there is no supervisor). Use your own tools for project totals, stage "
                "comparisons, hotspots and road part rankings, or hand off to TransportAgent, CompactionAgent, "
                "ExcavationAgent or SensitivityAgent when the question belongs to them. "
                "Always use a tool or handoff before giving numbers." + _RULES
            ),
            handoffs=[transport_agent, compaction_agent, excavation_agent, sensitivity_agent],
            tools=_analyst_tools + [validate_graph_readiness],
        )
    elif architecture == "single_agent":
        # M4: one agent with every tool (can call several tools in one run).
        entry_agent = Agent(
            name="EarthworkAgent",
            model=model,
            instructions=(
                "You answer earthwork carbon questions. Always call the tools before giving numbers; "
                "you may call several tools for one question." + _RULES
            ),
            tools=[calculate_transport_co2, calculate_compaction_co2, calculate_excavation_co2] + _analyst_tools
                  + [run_sensitivity, run_sensitivity_sweep, run_favourable_sweep, run_combined_sensitivity,
                     best_reduction_across_stages, validate_graph_readiness],
        )
    else:
        raise ValueError(f"unknown architecture {architecture}")

    _ms_kwargs = {}
    if temperature is not None:
        _ms_kwargs["temperature"] = temperature
    if max_tokens is not None:
        _ms_kwargs["max_tokens"] = max_tokens
    if _ms_kwargs:
        run_config = RunConfig(model=model, model_settings=ModelSettings(**_ms_kwargs))
    else:
        run_config = RunConfig(model=model)
    _run_kwargs = {"max_turns": max_turns} if max_turns is not None else {}
    _run_settings = {"model": model, "temperature": temperature, "max_tokens": max_tokens,
                     "max_turns": max_turns if max_turns is not None else "library default",
                     "splitter": splitter, "router": router, "architecture": architecture}

    # ------------------------------------------------------------------
    # Evaluation-enabled ask()
    # Normal mode: ask(prompt) -> string
    # Evaluation mode: ask(prompt, return_trace=True) -> dict
    # ------------------------------------------------------------------
    def _try_parse_json(text: str) -> Any:
        try:
            return json.loads(text)
        except Exception:
            # Try to extract the last JSON object if the response contains explanatory text first.
            match = re.search(r"(\{.*\})\s*$", text, flags=re.S)
            if match:
                try:
                    return json.loads(match.group(1))
                except Exception:
                    pass
            return {"raw_text": text}

    def _make_trace_for_output(prompt_part: str, structured: Any) -> Dict[str, Any]:

        low = (prompt_part or "").lower()
        trace = {
            "query": prompt_part,
            "detected_intents": [],
            "routed_agents": [],
            "functions_called": [],
            "parameters": {},
            "notes": []
        }
        if not isinstance(structured, dict):
            trace["notes"].append("Structured output is not a dictionary.")
            return trace

        typ = structured.get("type", "")

        if typ == "sensitivity":
            trace["detected_intents"].append("sensitivity")
            trace["routed_agents"].append("SensitivityAgent")
            trace["functions_called"].append("run_sensitivity")
            trace["parameters"] = {"stage": structured.get("stage"), "parameter": structured.get("parameter"), "delta_pct": structured.get("delta_pct", structured.get("change_pct"))}
            return trace

        if typ in {"sensitivity_sweep", "favourable_sweep", "combined_sensitivity", "all_stage_best_reduction"}:
            trace["detected_intents"].append("sensitivity_sweep")
            trace["routed_agents"].append("SensitivityAgent")
            trace["functions_called"].append("run_sensitivity_sweep")
            trace["parameters"] = {"stage": structured.get("stage"), "delta_pct": structured.get("delta_pct", structured.get("magnitude_pct"))}
            return trace

        if typ == "project_total":
            trace["detected_intents"].append("project_total")
            trace["routed_agents"].append("AnalystAgent")
            trace["functions_called"].append("get_project_total_co2")
            return trace

        if typ == "stage_comparison":
            trace["detected_intents"].append("comparison")
            trace["routed_agents"].append("AnalystAgent")
            trace["functions_called"].append("compare_stages")
            return trace

        if typ == "hotspot":
            trace["detected_intents"].append("hotspot")
            trace["routed_agents"].append("AnalystAgent")
            trace["functions_called"].append("identify_hotspot")
            trace["parameters"] = {"stage": structured.get("stage")}
            return trace

        if typ in {"roadpart_rank", "lowest_vs_hotspot", "roadpart_stage_breakdown"}:
            trace["detected_intents"].append("ranking")
            trace["routed_agents"].append("AnalystAgent")
            trace["functions_called"].append("rank_roadparts")
            return trace

        if typ == "internal_vs_borrow":
            if "compare" in low or "versus" in low or "vs" in low:
                trace["detected_intents"].append("comparison")
                trace["routed_agents"].append("AnalystAgent")
                trace["functions_called"].append("compare_stages")
            else:
                trace["detected_intents"].append("transport")
                trace["routed_agents"].append("TransportAgent")
                trace["functions_called"].append("calculate_transport_co2")
            return trace

        if typ == "cut_vs_fill":
            if "compare" in low or "versus" in low or "vs" in low:
                trace["detected_intents"].append("comparison")
                trace["routed_agents"].append("AnalystAgent")
                trace["functions_called"].append("compare_stages")
            else:
                trace["detected_intents"].append("compaction")
                trace["routed_agents"].append("CompactionAgent")
                trace["functions_called"].append("calculate_compaction_co2")
            return trace

        if typ == "excavation_mode_split":
            trace["detected_intents"].append("excavation")
            trace["routed_agents"].append("ExcavationAgent")
            trace["functions_called"].append("calculate_excavation_co2")
            trace["parameters"] = {"output": "by_mode"}
            return trace

        stage = structured.get("stage")
        if stage == "transport":
            trace["detected_intents"].append("transport")
            trace["routed_agents"].append("TransportAgent")
            trace["functions_called"].append("calculate_transport_co2")
            return trace
        if stage == "compaction":
            trace["detected_intents"].append("compaction")
            trace["routed_agents"].append("CompactionAgent")
            trace["functions_called"].append("calculate_compaction_co2")
            return trace
        if stage == "excavation":
            trace["detected_intents"].append("excavation")
            trace["routed_agents"].append("ExcavationAgent")
            trace["functions_called"].append("calculate_excavation_co2")
            return trace

        if typ == "graph_validation":
            trace["detected_intents"].append("graph_validation")
            trace["routed_agents"].append("EarthworkSupervisor")
            trace["functions_called"].append("validate_graph_readiness")
            return trace

        trace["notes"].append(f"No trace rule matched output type: {typ}")
        return trace

    # ------------------------------------------------------------------
    # Splitter: turns one multi-request question into single requests
    # ------------------------------------------------------------------
    _JOINT_WORDS = ["combined", "together", "simultaneously", "side by side"]
    _STAGE_WORDS = ["transport", "compaction", "excavation"]

    def _tidy(piece: str) -> str:
        piece = piece.strip().rstrip(".;,")
        if not piece:
            return ""
        piece = piece[0].upper() + piece[1:]
        return piece if piece.endswith("?") else piece + "?"

    def _rule_split(part: str) -> Optional[List[str]]:
        """Cheap rule: split on 'and also'. Returns None when the rule does not apply."""
        low = part.lower()
        if any(w in low for w in _JOINT_WORDS):
            return None
        pieces = [_tidy(x) for x in re.split(r",?\s+and also\s+", part.strip(), flags=re.I)]
        pieces = [x for x in pieces if x]
        return pieces if len(pieces) >= 2 else None

    def _looks_multi(part: str) -> bool:
        """Is the rule unsure? Several stages named in a comma list, not a joint request."""
        low = part.lower()
        if any(w in low for w in _JOINT_WORDS) or "which stage" in low:
            return False
        return sum(w in low for w in _STAGE_WORDS) >= 2 and "," in low

    splitter_agent = Agent(
        name="QuestionSplitter",
        model=model,
        instructions=(
            "Split the user's question into separate, self-contained questions, one per requested item. "
            "Each output question must make sense on its own (replace words like 'it' or 'its' with what they refer to). "
            "Keep the user's wording as far as possible. Do NOT split a request that asks for one combined number "
            "or one breakdown. Do not answer the questions. "
            "Return ONLY a JSON array of strings. If the input is a single request, return an array with the original question."
        ),
    )

    async def _split_part(part: str) -> List[str]:
        if splitter != "rule_llm":
            return [part]
        pieces = _rule_split(part)
        if pieces:
            _LOG["splits"].append({"input": part[:160], "method": "rule", "parts": pieces})
            return pieces
        if not _looks_multi(part):
            return [part]
        try:
            hk = _TimingHooks()
            res = await Runner.run(splitter_agent, part, run_config=run_config, hooks=hk, **_run_kwargs)
            _LOG["splitter_runs"].append(_extract_run_info(res, hk))
            data = json.loads(re.search(r"\[.*\]", str(res.final_output), re.S).group(0))
            pieces = [_tidy(str(x)) for x in data if str(x).strip()]
            if not (1 <= len(pieces) <= 6):
                raise ValueError("bad split")
            _LOG["splits"].append({"input": part[:160], "method": "llm", "parts": pieces})
            return pieces
        except MaxTurnsExceeded:
            raise
        except Exception as e:
            _LOG["splits"].append({"input": part[:160], "method": "llm_failed", "error": str(e)[:120], "parts": [part]})
            return [part]

    async def _ask_async(prompt: str, return_trace: bool = False) -> Any:
        _reset_log(_run_settings)
        parts = []
        for _blk in _split_queries(prompt):
            parts.extend(await _split_part(_blk))
        if not parts:
            if return_trace:
                return {"answer": "", "structured_output": {}, "trace": {"query": prompt, "detected_intents": [], "routed_agents": [], "functions_called": [], "parameters": {}, "notes": ["Empty prompt."]}}
            return ""

        text_outputs = []
        structured_outputs = []
        traces = []

        for part in parts:
            det = _handle_one(part) if router else None
            if det is not None:
                _LOG["parts"].append({"text": part[:120], "path": "deterministic_router"})
                answer_text = det
                structured = _try_parse_json(det)
                trace = _make_trace_for_output(part, structured)
            else:
                _LOG["parts"].append({"text": part[:120], "path": "llm_supervisor"})
                try:
                    hk = _TimingHooks()
                    result = await Runner.run(entry_agent, part, run_config=run_config, hooks=hk, **_run_kwargs)
                except MaxTurnsExceeded:
                    _LOG["max_turns_reached"] = True
                    raise
                _LOG["llm_runs"].append(_extract_run_info(result, hk))
                answer_text = result.final_output
                structured = _try_parse_json(answer_text)
                trace = _make_trace_for_output(part, structured)
                trace["notes"].append("Fallback LLM supervisor path used.")

            text_outputs.append(answer_text)
            structured_outputs.append(structured)
            traces.append(trace)

        final_text = "\n\n".join(text_outputs)
        if not return_trace:
            return final_text

        if len(parts) == 1:
            return {"answer": final_text, "structured_output": structured_outputs[0], "trace": traces[0], "log": dict(_LOG)}

        return {
            "answer": final_text,
            "structured_output": structured_outputs,
            "log": dict(_LOG),
            "trace": {
                "query": prompt,
                "subtraces": traces,
                "routed_agents": sorted(list({a for tr in traces for a in tr.get("routed_agents", [])})),
                "functions_called": sorted(list({f for tr in traces for f in tr.get("functions_called", [])})),
                "detected_intents": sorted(list({i for tr in traces for i in tr.get("detected_intents", [])})),
                "parameters": {},
                "notes": ["Multi-query prompt processed."]
            }
        }

    def ask(prompt: str, return_trace: bool = False) -> Any:
        # One persistent event loop for all questions: the OpenAI client is bound to the loop
        # it was first used in, so asyncio.run() (a new loop each time) fails on question 2
        # with "Event loop is closed". nest_asyncio is used only when a loop is already running
        # (notebook / Streamlit); it breaks the OpenAI client on newer Python versions otherwise.
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            if _LOOP[0] is None or _LOOP[0].is_closed():
                _LOOP[0] = asyncio.new_event_loop()
            return _LOOP[0].run_until_complete(_ask_async(prompt, return_trace=return_trace))
        import nest_asyncio
        nest_asyncio.apply()
        return asyncio.get_event_loop().run_until_complete(_ask_async(prompt, return_trace=return_trace))

    return ask
