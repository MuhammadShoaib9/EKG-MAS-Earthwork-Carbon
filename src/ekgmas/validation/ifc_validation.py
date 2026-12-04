"""Pre-conversion validation of the enriched IFC earthwork model.

Run BEFORE the IFC is converted to the graph. It reads the IFC file with IfcOpenShell, applies the checks below
and returns a list of findings, each with a severity (ERROR or WARNING), the entity, the property and the rule.

ERROR   : the stage calculation would be impossible, incomplete or wrong (the task would be dropped by the stage
          queries, or an input is missing, non-numeric or physically impossible). Conversion should not start.
WARNING : the model can be calculated, but the input is implausible or two inputs contradict each other.

The checks follow the defect classes named by the reviewer:
  1. missing property sets / properties        (rule MISSING_PSET, MISSING_PROPERTY)
  2. invalid units / value types               (rule UNIT_PROJECT, VALUE_TYPE)
  3. absent task-resource / task-zone links    (rule NO_RESOURCE, NO_ZONE, MULTI_RESOURCE)
  4. out-of-range parameters                   (rule RANGE)
  5. conflicting values                        (rule CONFLICT_*)

The plausibility bands in RANGES are engineering bands chosen for this validator (they are not standard values)
and can be edited. Usage:  python -m ekgmas.validation.ifc_validation model.ifc [--json out.json]
"""
import json
import sys
from typing import Any, Dict, List, Optional, Tuple

import ifcopenshell

PSET_TT = "Pset_EarthworkTransportTask"
PSET_HAUL = "Pset_EarthworkHaulerParameters"
PSET_CT = "Pset_EarthworkCompactionTaskInputs"
PSET_CP = "Pset_EarthworkCompactorParameters"
PSET_ET = "Pset_EarthworkExcavationTaskInputs"
PSET_EP = "Pset_EarthworkExcavatorParameters"
PSET_EM = "Pset_EarthworkExcavationModeModel"
PSET_EF = "Pset_EarthworkEmissionFactors"

# stage -> (task pset, [task properties], resource pset(s) with their properties)
REQUIRED = {
    "transport": {
        "task": (PSET_TT, ["TransportVolume_Loose_m3", "IsActive"]),
        "resource": [(PSET_HAUL, ["CarryingCapacity_m3", "FuelConsumptionRate_L_per_h", "LoadFactorEmpty",
                                  "LoadFactorLoaded", "SpeedEmpty_mps", "SpeedLoaded_mps"])],
    },
    "compaction": {
        "task": (PSET_CT, ["TreatedVolume_m3", "Passes_N", "LoadFactor_fixed", "IsActive"]),
        "resource": [(PSET_CP, ["CompactedWidth_m", "Speed_kmh", "CompactedThickness_mm",
                                "FuelConsumptionRate_L_per_h"])],
    },
    "excavation": {
        "task": (PSET_ET, ["TargetCutVolume_Bank_m3", "LoadFactor_fixed", "IsActive"]),
        "resource": [(PSET_EP, ["BucketCapacity_m3", "CycleTime_min", "FuelConsumptionRate_L_per_h"]),
                     (PSET_EM, ["ModeTime_Idle_pct", "ModeTime_Move_pct", "ModeTime_Work_pct",
                                "ModePower_Idle_pct", "ModePower_Move_pct", "ModePower_Work_pct"])],
    },
}

# plausibility bands (low, high, inclusive); None = no bound
RANGES: Dict[str, Tuple[Optional[float], Optional[float]]] = {
    "TransportVolume_Loose_m3": (0, 1e7), "TransportVolume_Bank_m3": (0, 1e7),
    "InternalRoundTripDistance_m": (1, 1e5), "BorrowPitRoundTripDistance_m": (1, 1e5),
    "TreatedVolume_m3": (0, 1e7), "TargetCutVolume_Bank_m3": (0, 1e7),
    "Passes_N": (1, 30), "LoadFactor_fixed": (0.01, 1.0),
    "CarryingCapacity_m3": (1, 100), "FuelConsumptionRate_L_per_h": (1, 500),
    "LoadFactorEmpty": (0.01, 1.0), "LoadFactorLoaded": (0.01, 1.0),
    "SpeedEmpty_mps": (0.5, 30), "SpeedLoaded_mps": (0.5, 30),
    "CompactedWidth_m": (0.5, 10), "Speed_kmh": (0.5, 30), "CompactedThickness_mm": (20, 1000),
    "BucketCapacity_m3": (0.1, 30), "CycleTime_min": (0.05, 5),
    "ModeTime_Idle_pct": (0, 100), "ModeTime_Move_pct": (0, 100), "ModeTime_Work_pct": (0.001, 100),
    "ModePower_Idle_pct": (0, 100), "ModePower_Move_pct": (0, 100), "ModePower_Work_pct": (0, 100),
    "DieselEF_kgCO2_per_L": (1.0, 5.0),
}
SWELL = 1.25
SWELL_TOL = 0.005  # 0.5 % of the loose volume


def _props(obj) -> Dict[str, Dict[str, Tuple[Any, Optional[str]]]]:
    out: Dict[str, Dict[str, Tuple[Any, Optional[str]]]] = {}
    for rel in getattr(obj, "IsDefinedBy", None) or []:
        if not rel.is_a("IfcRelDefinesByProperties"):
            continue
        ps = rel.RelatingPropertyDefinition
        if ps is None or not ps.is_a("IfcPropertySet"):
            continue
        d = out.setdefault(ps.Name or "", {})
        for p in ps.HasProperties or []:
            if p.is_a("IfcPropertySingleValue"):
                v = p.NominalValue
                d[p.Name] = (getattr(v, "wrappedValue", None) if v is not None else None,
                             v.is_a() if v is not None else None)
    return out


def _stage(task_name: str) -> Optional[str]:
    n = (task_name or "").upper()
    if n.startswith("TT_"):
        return "transport"
    if n.startswith("COMPACT_"):
        return "compaction"
    if n.startswith("EXC_"):
        return "excavation"
    return None


def validate(ifc_path: str) -> List[Dict[str, Any]]:
    model = ifcopenshell.open(ifc_path)
    F: List[Dict[str, Any]] = []

    def add(sev, rule, entity, prop, msg):
        F.append({"severity": sev, "rule": rule, "entity": entity, "property": prop, "message": msg})

    # --- 2a. project units (SI metre, cubic metre, second expected: the property names carry m, m3, mps, min, pct)
    for u in model.by_type("IfcSIUnit"):
        t = u.UnitType
        if t in ("LENGTHUNIT", "VOLUMEUNIT", "TIMEUNIT") and u.Prefix:
            add("ERROR", "UNIT_PROJECT", f"IfcProject unit {t}", "", f"unit has prefix {u.Prefix}; SI base unit expected")
    for u in model.by_type("IfcConversionBasedUnit"):
        if u.UnitType in ("LENGTHUNIT", "VOLUMEUNIT", "TIMEUNIT"):
            add("ERROR", "UNIT_PROJECT", f"IfcProject unit {u.UnitType}", "", f"conversion-based unit {u.Name}; SI base unit expected")

    # --- relations
    res_of: Dict[str, List[str]] = {}
    for r in model.by_type("IfcRelAssignsToResource"):
        for t in r.RelatedObjects or []:
            res_of.setdefault(t.Name, []).append(r.RelatingResource.Name)
    zone_of: Dict[str, List[str]] = {}
    for r in model.by_type("IfcRelAssignsToProcess"):
        for o in r.RelatedObjects or []:
            if o.is_a("IfcRoadPart"):
                zone_of.setdefault(r.RelatingProcess.Name, []).append(o.Name)
    resources = {r.Name: r for r in model.by_type("IfcConstructionEquipmentResource")}

    # --- project-level emission factor
    ef_proj = None
    for p in model.by_type("IfcProject"):
        ps = _props(p).get(PSET_EF)
        if ps is None:
            add("ERROR", "MISSING_PSET", "IfcProject", PSET_EF, "project emission factor property set is missing")
        else:
            v = ps.get("DieselEF_kgCO2_per_L")
            if v is None or v[0] is None:
                add("ERROR", "MISSING_PROPERTY", "IfcProject", "DieselEF_kgCO2_per_L", "emission factor is missing")
            else:
                ef_proj = v[0]

    def check_values(entity: str, pset: str, values: Dict[str, Tuple[Any, Optional[str]]], names: List[str], inactive: bool = False):
        for n in names:
            if n not in values or values[n][0] is None:
                add("ERROR", "MISSING_PROPERTY", entity, f"{pset}.{n}", "required property is missing or empty")
                continue
            val, typ = values[n]
            if n == "IsActive":
                if not isinstance(val, bool):
                    add("ERROR", "VALUE_TYPE", entity, f"{pset}.{n}", f"boolean expected, found {typ}")
                continue
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                add("ERROR", "VALUE_TYPE", entity, f"{pset}.{n}",
                    f"numeric value expected, found {typ} '{val}' (value with unit text or wrong unit?)")
                continue
            if inactive and val == 0:
                continue  # an inactive task may carry zero values
            lo, hi = RANGES.get(n, (None, None))
            if (lo is not None and val < lo) or (hi is not None and val > hi):
                sev = "ERROR" if (val < 0 or (lo is not None and lo > 0 and val <= 0)) else "WARNING"
                if n.endswith("_pct") and (val < 0 or val > 100):
                    sev = "ERROR"
                add(sev, "RANGE", entity, f"{pset}.{n}", f"value {val} outside the band [{lo}, {hi}]")

    # --- tasks
    for t in model.by_type("IfcTask"):
        st = _stage(t.Name)
        if st is None:
            continue
        spec = REQUIRED[st]
        pr = _props(t)
        tpset, tprops = spec["task"]
        tv = pr.get(tpset)
        if tv is None:
            add("ERROR", "MISSING_PSET", t.Name, tpset, "task property set is missing; the stage query drops this task")
        else:
            names = list(tprops)
            if st == "transport":
                names.append("BorrowPitRoundTripDistance_m" if "BORROW" in t.Name.upper() else "InternalRoundTripDistance_m")
            inactive = tv.get("IsActive", (True,))[0] is False
            check_values(t.Name, tpset, tv, names, inactive)
            if st == "transport" and "TransportVolume_Bank_m3" in tv and tv["TransportVolume_Bank_m3"][0] is not None:
                check_values(t.Name, tpset, tv, ["TransportVolume_Bank_m3"])
                b, l = tv["TransportVolume_Bank_m3"][0], tv.get("TransportVolume_Loose_m3", (None,))[0]
                if isinstance(b, (int, float)) and isinstance(l, (int, float)) and l > 0 and abs(l - SWELL * b) > SWELL_TOL * abs(l):
                    add("WARNING", "CONFLICT_SWELL", t.Name, f"{tpset}.TransportVolume_Loose_m3",
                        f"loose volume {l} differs from bank volume {b} x {SWELL} = {round(SWELL * b, 3)}")
            cs, ce = tv.get("ChainageStart_m", (None,))[0], tv.get("ChainageEnd_m", (None,))[0]
            if isinstance(cs, (int, float)) and isinstance(ce, (int, float)) and ce <= cs:
                add("WARNING", "CONFLICT_CHAINAGE", t.Name, tpset, f"chainage end {ce} is not larger than start {cs}")
        # links
        if not zone_of.get(t.Name):
            add("ERROR", "NO_ZONE", t.Name, "IfcRelAssignsToProcess", "task is not assigned to a road part; it is dropped by the stage query")
        rs = res_of.get(t.Name, [])
        if not rs:
            add("ERROR", "NO_RESOURCE", t.Name, "IfcRelAssignsToResource", "task has no equipment resource; it is dropped by the stage query")
        elif len(rs) > 1:
            add("WARNING", "MULTI_RESOURCE", t.Name, "IfcRelAssignsToResource",
                f"{len(rs)} resources assigned; trip sharing is implemented for hauling only")
        # assigned equipment name vs linked resource
        if tv is not None and rs:
            nm = (tv.get("AssignedHauler") or tv.get("AssignedCompactor") or tv.get("EquipmentRef") or (None,))[0]
            if nm and not any(r == nm or r.split("_", 1)[-1] == nm for r in rs):
                add("WARNING", "CONFLICT_EQUIPMENT", t.Name, tpset, f"task names equipment '{nm}' but is linked to {rs}")
        # resource data
        for rn in rs:
            ro = resources.get(rn)
            rp = _props(ro) if ro is not None else {}
            for rpset, rprops in spec["resource"]:
                if rpset not in rp:
                    add("ERROR", "MISSING_PSET", rn, rpset, f"resource property set missing (used by {t.Name}); the task is dropped by the stage query")
                else:
                    check_values(rn, rpset, rp[rpset], rprops)

    # --- resource-level conflicts (checked once per resource)
    for rn, ro in resources.items():
        rp = _props(ro)
        m = rp.get(PSET_EM)
        if m and all(k in m and isinstance(m[k][0], (int, float)) for k in ("ModeTime_Idle_pct", "ModeTime_Move_pct", "ModeTime_Work_pct")):
            s = sum(m[k][0] for k in ("ModeTime_Idle_pct", "ModeTime_Move_pct", "ModeTime_Work_pct"))
            if abs(s - 100.0) > 0.5:
                add("WARNING", "CONFLICT_MODE_SUM", rn, PSET_EM, f"idle + move + work time shares sum to {s} %, not 100 %")
        ep = rp.get(PSET_EP)
        if ep and "DieselEF_kgCO2_per_L" in ep and ef_proj is not None and isinstance(ep["DieselEF_kgCO2_per_L"][0], (int, float)):
            if abs(ep["DieselEF_kgCO2_per_L"][0] - ef_proj) > 1e-9:
                add("WARNING", "CONFLICT_EF", rn, f"{PSET_EP}.DieselEF_kgCO2_per_L",
                    f"{ep['DieselEF_kgCO2_per_L'][0]} differs from the project emission factor {ef_proj}")
    if ef_proj is not None:
        check_values("IfcProject", PSET_EF, {"DieselEF_kgCO2_per_L": (ef_proj, "IfcReal")}, ["DieselEF_kgCO2_per_L"])
    seen, out = set(), []
    for f in F:
        k = (f["severity"], f["rule"], f["entity"], f["property"], f["message"])
        if k not in seen:
            seen.add(k)
            out.append(f)
    return out


def main(argv: List[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    findings = validate(argv[1])
    n_err = sum(f["severity"] == "ERROR" for f in findings)
    n_warn = len(findings) - n_err
    for f in findings:
        print(f"{f['severity']:7s} {f['rule']:18s} {f['entity']} | {f['property']} | {f['message']}")
    print(f"\n{n_err} error(s), {n_warn} warning(s)" + ("  -> conversion not recommended" if n_err else "  -> model accepted"))
    if "--json" in argv:
        with open(argv[argv.index("--json") + 1], "w", encoding="utf-8") as fh:
            json.dump(findings, fh, indent=1)
    return 1 if n_err else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
