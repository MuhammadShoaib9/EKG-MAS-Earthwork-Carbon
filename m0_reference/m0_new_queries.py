"""M0 reference for the NEW development queries (Q3, Q26, Q46-Q55, Q61).

Independent of the system: reads the IFC file directly with IfcOpenShell and uses its own
extraction and equations (ported from the M0 notebook). It imports nothing from src/.
Run from the project folder:   python m0_reference\\m0_new_queries.py
Output: data/ground_truth/gt_new_queries.json   (full precision; rounding is done at scoring time)
"""
import json
import math
from pathlib import Path

import ifcopenshell
import ifcopenshell.util.element as ifc_element
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IFC_PATH = ROOT / "data" / "ifc" / "Final_Enriched_IFC_Evaluation.ifc"
OUT = ROOT / "data" / "ground_truth" / "gt_new_queries.json"

model = ifcopenshell.open(str(IFC_PATH))
roadparts = list(model.by_type("IfcRoadPart"))
tasks = list(model.by_type("IfcTask"))


def psets(e):
    try:
        return ifc_element.get_psets(e) or {}
    except Exception:
        return {}


def num(x, d=0.0):
    try:
        return d if x is None else float(x)
    except Exception:
        return d


def pct(x):
    v = num(x)
    return v / 100.0 if abs(v) > 1 else v


def div(a, b):
    return float(a) / float(b) if b else 0.0


task_rp, task_res = {}, {}
for rel in model.by_type("IfcRelAssignsToProcess"):
    t = rel.RelatingProcess
    if t is not None and t.is_a("IfcTask"):
        for o in rel.RelatedObjects:
            if o.is_a("IfcRoadPart"):
                task_rp[t.id()] = o.Name
for rel in model.by_type("IfcRelAssignsToResource"):
    r = rel.RelatingResource
    if r is not None and r.is_a("IfcConstructionEquipmentResource"):
        for o in rel.RelatedObjects:
            if o.is_a("IfcTask"):
                task_res.setdefault(o.id(), []).append(r)


def resource_with(task, pset_name):
    for r in task_res.get(task.id(), []):
        if pset_name in psets(r):
            return r
    return None


EF = num(psets(model.by_type("IfcProject")[0]).get("Pset_EarthworkEmissionFactors", {}).get("DieselEF_kgCO2_per_L"), 2.6)

# ---------------- inputs (active tasks with positive volume only) ----------------
T, C, E = [], [], []
for t in tasks:
    n = t.Name or ""
    ps = psets(t)
    if n.startswith("TT_"):
        p = ps.get("Pset_EarthworkTransportTask", {})
        loose = num(p.get("TransportVolume_Loose_m3"))
        if not p or p.get("IsActive") is False or loose <= 0:
            continue
        res = resource_with(t, "Pset_EarthworkHaulerParameters")
        h = psets(res)["Pset_EarthworkHaulerParameters"]
        rt = num(p.get("BorrowPitRoundTripDistance_m")) if "BORROW" in n else num(p.get("InternalRoundTripDistance_m"))
        T.append(dict(RoadPart=task_rp.get(t.id()), TaskName=n, Vol=loose, RoundTrip_m=rt,
                      Cap=num(h.get("CarryingCapacity_m3")), Fuel=num(h.get("FuelConsumptionRate_L_per_h")),
                      SpeedLoaded_mps=num(h.get("SpeedLoaded_mps")), SpeedEmpty_mps=num(h.get("SpeedEmpty_mps")),
                      LFL=num(h.get("LoadFactorLoaded")), LFE=num(h.get("LoadFactorEmpty"))))
    elif "COMPACT_" in n:
        p = ps.get("Pset_EarthworkCompactionTaskInputs", {})
        vol = num(p.get("TreatedVolume_m3"))
        if not p or p.get("IsActive") is False or vol <= 0:
            continue
        res = resource_with(t, "Pset_EarthworkCompactorParameters")
        c = psets(res)["Pset_EarthworkCompactorParameters"]
        C.append(dict(RoadPart=task_rp.get(t.id()), TaskName=n, Vol=vol, Passes_N=num(p.get("Passes_N")),
                      LF=num(p.get("LoadFactor_fixed")), Width=num(c.get("CompactedWidth_m")),
                      Speed_kmh=num(c.get("Speed_kmh")), Thick=num(c.get("CompactedThickness_mm")),
                      Fuel=num(c.get("FuelConsumptionRate_L_per_h"))))
    elif n.startswith("EXC"):
        p = ps.get("Pset_EarthworkExcavationTaskInputs", {})
        vol = num(p.get("TargetCutVolume_Bank_m3"))
        if not p or p.get("IsActive") is False or vol <= 0:
            continue
        res = resource_with(t, "Pset_EarthworkExcavatorParameters")
        rp_ = psets(res)
        e = rp_["Pset_EarthworkExcavatorParameters"]
        m = rp_.get("Pset_EarthworkExcavationModeModel", {})
        E.append(dict(RoadPart=task_rp.get(t.id()), TaskName=n, Vol=vol, LF=num(p.get("LoadFactor_fixed")),
                      Bucket=num(e.get("BucketCapacity_m3")), Cycle=num(e.get("CycleTime_min")),
                      Fuel=num(e.get("FuelConsumptionRate_L_per_h")),
                      TI=pct(m.get("ModeTime_Idle_pct")), TM=pct(m.get("ModeTime_Move_pct")), TW=pct(m.get("ModeTime_Work_pct")),
                      PI=pct(m.get("ModePower_Idle_pct")), PM=pct(m.get("ModePower_Move_pct")), PW=pct(m.get("ModePower_Work_pct"))))


def transport(rows):
    out = []
    for r in rows:
        trips = math.ceil(div(r["Vol"], r["Cap"]))
        ow = r["RoundTrip_m"] / 2.0
        tl, te = div(ow, r["SpeedLoaded_mps"]) / 3600, div(ow, r["SpeedEmpty_mps"]) / 3600
        out.append(trips * r["Fuel"] * (r["LFL"] * tl + r["LFE"] * te))
    return out


def compaction(rows):
    out = []
    for r in rows:
        prod = div(r["Width"] * r["Speed_kmh"] * r["Thick"], r["Passes_N"])
        out.append(r["Fuel"] * r["LF"] * div(r["Vol"], prod))
    return out


def excavation(rows):
    out = []
    for r in rows:
        work_h = div(r["Vol"], r["Bucket"]) * r["Cycle"] / 60.0
        tot = div(work_h, r["TW"])
        out.append(sum(r["Fuel"] * r["LF"] * tot * t * p for t, p in [(r["TI"], r["PI"]), (r["TM"], r["PM"]), (r["TW"], r["PW"])]))
    return out


FUNCS = {"transport": (T, transport), "compaction": (C, compaction), "excavation": (E, excavation)}


def stage_fuel(stage, rows=None):
    base, fn = FUNCS[stage]
    return sum(fn(rows if rows is not None else base))


def by_roadpart(stage):
    base, fn = FUNCS[stage]
    acc = {}
    for r, f in zip(base, fn(base)):
        acc[r["RoadPart"]] = acc.get(r["RoadPart"], 0.0) + f
    return acc


def sens(stage, param, change_pct):
    base, fn = FUNCS[stage]
    new = [dict(r) for r in base]
    for r in new:
        r[param] = r[param] * (1 + change_pct / 100.0)
    b, n = sum(fn(base)), sum(fn(new))
    return {"stage": stage, "parameter": param, "change_pct": change_pct,
            "base_fuel_L": b, "new_fuel_L": n, "delta_fuel_L": n - b,
            "base_CO2_kg": b * EF, "new_CO2_kg": n * EF, "delta_CO2_kg": (n - b) * EF,
            "impact_pct": 100 * div(n - b, b)}


fuel = {s: stage_fuel(s) for s in FUNCS}
co2 = {s: v * EF for s, v in fuel.items()}
tot_fuel, tot_co2 = sum(fuel.values()), sum(co2.values())
comp_rp = by_roadpart("compaction")
comp_hot = max(comp_rp, key=comp_rp.get)
trans_rp = by_roadpart("transport")
trans_hot = max(trans_rp, key=trans_rp.get)
least = min(fuel, key=fuel.get)
exc_rp = by_roadpart("excavation")

gt = {
    "_meta": {"ifc": IFC_PATH.name, "EF_kgCO2_per_L": EF, "note": "full precision; round at scoring"},
    "_base": {"fuel_L": fuel, "CO2_kg": co2, "total_fuel_L": tot_fuel, "total_CO2_kg": tot_co2},
    "Q3": {"type": "numeric", "fields": {"total_fuel_L": tot_fuel}},
    "Q26": {"type": "name_and_number", "fields": {"stage": least, "fuel_L": fuel[least]}},
    "Q46": {"type": "numeric", "fields": {"transport_CO2_kg": co2["transport"]}},
    "Q47": {"type": "numeric", "fields": {"compaction_fuel_L": fuel["compaction"]}},
    "Q48": {"type": "name", "fields": {"roadpart": trans_hot}},
    "Q49": {"type": "name_and_number", "fields": {"roadpart": comp_hot, "fuel_L": comp_rp[comp_hot]}},
    "Q50": {"type": "multi", "fields": {"transport_CO2_kg": co2["transport"], "compaction_CO2_kg": co2["compaction"]}},
    "Q51": {"type": "multi", "fields": {"excavation_fuel_L": fuel["excavation"],
                                          "transport_delta_CO2_kg": sens("transport", "RoundTrip_m", -10)["delta_CO2_kg"],
                                          "transport_impact_pct": sens("transport", "RoundTrip_m", -10)["impact_pct"]}},
    "Q52": {"type": "multi", "fields": {"roadpart": comp_hot,
                                          "compaction_delta_CO2_kg": sens("compaction", "Speed_kmh", 10)["delta_CO2_kg"],
                                          "compaction_impact_pct": sens("compaction", "Speed_kmh", 10)["impact_pct"]}},
    "Q53": {"type": "multi", "fields": {"transport_fuel_L": fuel["transport"]}},   # mode split taken from Q17 reference
    "Q54": {"type": "multi", "fields": {"total_CO2_kg": tot_co2,
                                          "transport_delta_CO2_kg": sens("transport", "SpeedLoaded_mps", 10)["delta_CO2_kg"],
                                          "transport_impact_pct": sens("transport", "SpeedLoaded_mps", 10)["impact_pct"]}},
    "Q55": {"type": "multi", "fields": {"compaction_CO2_kg": co2["compaction"], "excavation_CO2_kg": co2["excavation"],
                                          "transport_delta_CO2_kg": sens("transport", "RoundTrip_m", -10)["delta_CO2_kg"]}},
    "Q61": {"type": "numeric", "fields": {"excavation_fuel_L_RP_0250_0300": exc_rp.get("RP_0250_0300", 0.0)}},
    "_sensitivity_cases": {
        "transport_RoundTrip_-10": sens("transport", "RoundTrip_m", -10),
        "compaction_Speed_+10": sens("compaction", "Speed_kmh", 10),
        "transport_SpeedLoaded_+10": sens("transport", "SpeedLoaded_mps", 10),
    },
}
OUT.write_text(json.dumps(gt, indent=2, ensure_ascii=False), encoding="utf-8")

# ---------------- check against the numbers already in the paper (M0 notebook output) ----------------
paper = {"total_fuel_L": 2560.015802, "total_CO2_kg": 6656.041085, "transport_CO2_kg": 5118.022374,
         "compaction_CO2_kg": 903.164549, "excavation_CO2_kg": 634.854162, "compaction_fuel_L": 347.370981}
mine = {"total_fuel_L": tot_fuel, "total_CO2_kg": tot_co2, "transport_CO2_kg": co2["transport"],
        "compaction_CO2_kg": co2["compaction"], "excavation_CO2_kg": co2["excavation"], "compaction_fuel_L": fuel["compaction"]}
ok = True
for k, v in paper.items():
    good = abs(mine[k] - v) < 1e-4
    ok &= good
    print(f"{'OK  ' if good else 'DIFF'} {k}: new script {mine[k]:.6f}   paper M0 {v:.6f}")
print("Q3  total fuel L        :", round(tot_fuel, 2))
print("Q26 least-fuel stage    :", least, round(fuel[least], 2))
print("Q47 compaction fuel L   :", round(fuel['compaction'], 2))
print("Q48 transport hotspot   :", trans_hot)
print("Q49 compaction hotspot  :", comp_hot, round(comp_rp[comp_hot], 2), "L")
for k, v in gt["_sensitivity_cases"].items():
    print(f"{k}: delta CO2 {v['delta_CO2_kg']:.2f} kg ({v['impact_pct']:.2f} %)")
print("Q61 excavation fuel RP_0250_0300:", exc_rp.get("RP_0250_0300", 0.0))
print("Saved", OUT)
print("\nALL BASE NUMBERS MATCH THE PAPER" if ok else "\nMISMATCH WITH THE PAPER - CHECK")
