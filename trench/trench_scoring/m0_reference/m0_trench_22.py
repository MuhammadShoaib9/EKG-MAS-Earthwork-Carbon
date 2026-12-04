"""Independent M0 reference for the trench demonstration. Reads the IFC file directly (IfcOpenShell); uses no
graph, no LLM and no system code. Usage (project folder):  python m0_reference/m0_trench.py <path to IFC>
Writes data/ground_truth/gt_trench_22.json (final 22-query set).
Conventions (same as the main evaluation): trips per transport task = ceil(loose volume / hauler capacity), counted ONCE per task
(the two haulers share a task's trips); impact_pct is relative to the stage that is changed."""
import json, math, sys, hashlib
from pathlib import Path
import ifcopenshell, ifcopenshell.util.element as E

ROOT = Path(__file__).resolve().parents[1]
ifc_path = Path(sys.argv[1])
m = ifcopenshell.open(str(ifc_path))
sha = hashlib.sha256(ifc_path.read_bytes()).hexdigest()

def pset(el, name):
    return {k: v for k, v in (E.get_psets(el).get(name) or {}).items() if k != "id"}

ef = None
for p in m.by_type("IfcProject"):
    d = pset(p, "Pset_EarthworkEmissionFactors")
    if "DieselEF_kgCO2_per_L" in d: ef = float(d["DieselEF_kgCO2_per_L"])
assert ef is not None
zone_of, res_of = {}, {}
for r in m.by_type("IfcRelAssignsToProcess"):
    for z in r.RelatedObjects:
        if z.is_a("IfcRoadPart"): zone_of[r.RelatingProcess.id()] = z.Name
for r in m.by_type("IfcRelAssignsToResource"):
    for t in r.RelatedObjects: res_of.setdefault(t.id(), []).append(r.RelatingResource)
tasks = m.by_type("IfcTask")
exc = [t for t in tasks if t.Name.startswith("EXC_")]
tt = [t for t in tasks if t.Name.startswith("TT_")]
assert len(exc) == 36 and len(tt) == 36 and not [t for t in tasks if t not in exc and t not in tt]

def run(mult=None):
    k = dict(cut=1, exc_fr=1, exc_lf=1, exc_cycle=1, exc_bucket=1, rt=1, h_fr=1, h_sl=1, h_se=1, h_lfl=1, h_lfe=1, h_cap=1)
    k.update(mult or {})
    ez, tz, e_fuel, t_fuel, trips_all, loose = {}, {}, 0.0, 0.0, 0, 0.0
    for t in exc:
        i = pset(t, "Pset_EarthworkExcavationTaskInputs"); r = res_of[t.id()]; assert len(r) == 1
        p = pset(r[0], "Pset_EarthworkExcavatorParameters"); md = pset(r[0], "Pset_EarthworkExcavationModeModel")
        vol = i["TargetCutVolume_Bank_m3"] * k["cut"]; lf = i["LoadFactor_fixed"] * k["exc_lf"]
        passes = vol / (p["BucketCapacity_m3"] * k["exc_bucket"])
        work_h = passes * p["CycleTime_min"] * k["exc_cycle"] / 60.0
        tot_h = work_h / (md["ModeTime_Work_pct"] / 100.0)
        fr = p["FuelConsumptionRate_L_per_h"] * k["exc_fr"]
        modes = {s: fr * md[f"ModePower_{s}_pct"] / 100.0 * lf * tot_h * md[f"ModeTime_{s}_pct"] / 100.0 for s in ("Idle", "Move", "Work")}
        f = sum(modes.values()); ez[zone_of[t.id()]] = dict(fuel=f, modes=modes, vol=vol); e_fuel += f
    for t in tt:
        i = pset(t, "Pset_EarthworkTransportTask"); hs = res_of[t.id()]
        if not i.get("IsActive", True): continue
        hp = [pset(h, "Pset_EarthworkHaulerParameters") for h in hs]; assert all(x == hp[0] for x in hp), "haulers differ"
        h = hp[0]; v = i["TransportVolume_Loose_m3"]; cap = h["CarryingCapacity_m3"] * k["h_cap"]
        trips = math.ceil(v / cap); ow = i["BorrowPitRoundTripDistance_m"] * k["rt"] / 2.0
        ft = h["FuelConsumptionRate_L_per_h"] * k["h_fr"] * (h["LoadFactorLoaded"] * k["h_lfl"] * ow / (h["SpeedLoaded_mps"] * k["h_sl"]) / 3600.0
                                                             + h["LoadFactorEmpty"] * k["h_lfe"] * ow / (h["SpeedEmpty_mps"] * k["h_se"]) / 3600.0)
        f = trips * ft; tz[zone_of[t.id()]] = dict(fuel=f, trips=trips); t_fuel += f; trips_all += trips; loose += v
    return dict(exc_fuel=e_fuel, t_fuel=t_fuel, exc_co2=e_fuel * ef, t_co2=t_fuel * ef, trips=trips_all, loose=loose, ez=ez, tz=tz)


b = run(); tot = b["exc_co2"] + b["t_co2"]
tot_fuel = b["exc_fuel"] + b["t_fuel"]

def sens(mult, stage):
    n = run(mult); k = "exc" if stage == "excavation" else "t"
    base, new = b[k + "_co2"], n[k + "_co2"]
    fb = b["exc_fuel" if k == "exc" else "t_fuel"]; fn = n["exc_fuel" if k == "exc" else "t_fuel"]
    return dict(base=base, new=new, delta=new - base, impact=100 * (new - base) / base, dfuel=fn - fb)

def N(name, value, unit, key=True, signless=False): return dict(name=name, value=value, unit=unit, kind="num", key=key, signless=signless)
def S(name, value, key=True, any_of=None): return dict(name=name, value=value, kind="str", key=key, any_of=any_of or [value])

zone_total = {z: (b["ez"][z]["fuel"] + b["tz"][z]["fuel"]) * ef for z in b["ez"]}
top3 = sorted(zone_total, key=lambda z: -zone_total[z])[:3]
assert zone_total[top3[2]] > sorted(zone_total.values())[-4] and sorted(zone_total.values())[-4] < zone_total[top3[2]]
exc_zone = max(b["ez"], key=lambda z: b["ez"][z]["fuel"]); ez = b["ez"][exc_zone]
tr_zone = max(b["tz"], key=lambda z: b["tz"][z]["fuel"]); tz = b["tz"][tr_zone]
mode = {s: sum(v["modes"][s] for v in b["ez"].values()) for s in ("Idle", "Move", "Work")}
fz = lambda z: (b["ez"][z]["fuel"] * ef, b["tz"][z]["fuel"] * ef)
c_fr = sens(dict(exc_fr=0.90), "excavation"); c_cy = sens(dict(exc_cycle=1.10), "excavation")
c_rt = sens(dict(rt=0.80), "transport"); c_cap = sens(dict(h_cap=1.10), "transport")
e306, t306 = fz("S4-306"); c308 = sum(fz("S4-308")); c320 = sum(fz("S4-320"))

gt = {
 "T1": dict(status=None, fields=[N("total_CO2_kg", tot, "kg"), N("total_fuel_L", tot_fuel, "L", key=False)]),
 "T2": dict(fields=[S("RoadPart", exc_zone), N("CO2_kg", ez["fuel"] * ef, "kg"), N("Fuel_L", ez["fuel"], "L", key=False),
                    S("driver", "cut volume", key=True, any_of=["cut volume", "work mode"])]),
 "T3": dict(fields=[N("Fuel_Idle_L", mode["Idle"], "L"), N("Fuel_Move_L", mode["Move"], "L"), N("Fuel_Work_L", mode["Work"], "L"),
                    N("CO2_Idle_kg", mode["Idle"] * ef, "kg", key=False), N("CO2_Move_kg", mode["Move"] * ef, "kg", key=False),
                    N("CO2_Work_kg", mode["Work"] * ef, "kg", key=False), N("excavation_CO2_kg", b["exc_co2"], "kg", key=False)]),
 "T4": dict(status="invalid_input", fields=[]),
 "T5": dict(fields=[N("transport_CO2_kg", b["t_co2"], "kg"), N("transport_fuel_L", b["t_fuel"], "L", key=False)]),
 "T6": dict(fields=[N("delta_CO2_kg", c_fr["delta"], "kg", signless=True), N("impact_pct", c_fr["impact"], "pct", signless=True),
                    N("total_fuel_L", tot_fuel, "L"),
                    N("base_CO2_kg", c_fr["base"], "kg", key=False), N("new_CO2_kg", c_fr["new"], "kg", key=False),
                    N("delta_fuel_L", c_fr["dfuel"], "L", key=False, signless=True), N("total_CO2_kg", tot, "kg", key=False)]),
 "T7": dict(fields=[N("excavation_CO2_kg", b["exc_co2"], "kg"), N("excavation_fuel_L", b["exc_fuel"], "L", key=False)]),
 "T8": dict(status="not_found", fields=[]),
 "T9": dict(fields=[S("stage", "excavation" if b["exc_co2"] > b["t_co2"] else "transport"),
                    N("excavation_CO2_kg", b["exc_co2"], "kg", key=False), N("transport_CO2_kg", b["t_co2"], "kg", key=False)]),
 "T10": dict(status="not_found", fields=[]),
 "T11": dict(fields=[S("winner", "S4-308" if c308 > c320 else "S4-320"), dict(N("S4-308_total_CO2_kg", c308, "kg", key=False), key_if_given=True), dict(N("S4-320_total_CO2_kg", c320, "kg", key=False), key_if_given=True)],
             note="pre-registered 18 Nov: higher carbon = total of excavation + transport; values given must be the totals"),
 "T12": dict(fields=[N("S4-306_excavation_CO2_kg", e306, "kg"), N("S4-306_transport_CO2_kg", t306, "kg"), N("S4-306_total_CO2_kg", e306 + t306, "kg", key=False)]),
 "T13": dict(status="out_of_scope", fields=[]),
 "T14": dict(fields=[N("total_CO2_kg", tot, "kg")], note="answer may be in tonnes"),
 "T15": dict(fields=[S(f"rank{i+1}_trench", z) for i, z in enumerate(top3)] + [N(f"rank{i+1}_total_CO2_kg", zone_total[z], "kg", key=False) for i, z in enumerate(top3)]),
 "T16": dict(fields=[N("delta_CO2_kg", c_cy["delta"], "kg", signless=True), N("impact_pct", c_cy["impact"], "pct", signless=True),
                     N("base_CO2_kg", c_cy["base"], "kg", key=False), N("new_CO2_kg", c_cy["new"], "kg", key=False), N("delta_fuel_L", c_cy["dfuel"], "L", key=False, signless=True)]),
 "T17": dict(fields=[N("excavation_CO2_kg", b["exc_co2"], "kg"), N("transport_CO2_kg", b["t_co2"], "kg"),
                     N("total_CO2_kg", tot, "kg", key=False), N("total_fuel_L", tot_fuel, "L", key=False)]),
 "T18": dict(status="not_found", fields=[]),
 "T19": dict(fields=[N("delta_CO2_kg", c_rt["delta"], "kg", signless=True), N("impact_pct", c_rt["impact"], "pct", signless=True),
                     N("base_CO2_kg", c_rt["base"], "kg", key=False), N("new_CO2_kg", c_rt["new"], "kg", key=False), N("delta_fuel_L", c_rt["dfuel"], "L", key=False, signless=True)]),
 "T20": dict(fields=[N("excavation_CO2_kg", b["exc_co2"], "kg"), N("transport_CO2_kg", b["t_co2"], "kg"),
                     N("excavation_fuel_L", b["exc_fuel"], "L", key=False), N("transport_fuel_L", b["t_fuel"], "L", key=False)]),
 "T21": dict(status="decision", conclusion="no_change_in_model", fields=[],
             note="trips depend on transported volume and truck capacity; the model has no fleet-size parameter; judged manually"),
 "T22": dict(fields=[N("delta_CO2_kg", c_cap["delta"], "kg", signless=True), N("impact_pct", c_cap["impact"], "pct", signless=True), S("RoadPart", tr_zone),
                     N("trench_transport_CO2_kg", tz["fuel"] * ef, "kg", key=False), N("trench_transport_fuel_L", tz["fuel"], "L", key=False),
                     N("delta_fuel_L", c_cap["dfuel"], "L", key=False, signless=True)]),
}
qs = {q["qid"]: q for q in json.loads((ROOT / "data/queries/trench_22.json").read_text(encoding="utf-8"))}
assert set(qs) == set(gt) and len(gt) == 22
for k, v in gt.items():
    v.update(category=qs[k]["category"], type=qs[k]["type"], question=qs[k]["question"]); v.setdefault("status", None)
gt["_base"] = dict(ifc_sha256=sha, EF=ef, total_CO2_kg=tot, total_fuel_L=tot_fuel, excavation_CO2_kg=b["exc_co2"], transport_CO2_kg=b["t_co2"])
(ROOT / "data/ground_truth").mkdir(parents=True, exist_ok=True)
(ROOT / "data/ground_truth/gt_trench_22.json").write_text(json.dumps(gt, indent=1, ensure_ascii=False), encoding="utf-8")
for k in qs:
    print(k, gt[k]["status"] or "", [(f["name"], round(f["value"], 2) if f["kind"] == "num" else f["value"]) for f in gt[k]["fields"] if f["key"]])
