import ifcopenshell
import ifcopenshell.api
# Bonsai / BlenderBIM
try:
   from bonsai.bim.ifc import IfcStore
except Exception:
   from blenderbim.bim.ifc import IfcStore
# =========================
# YOUR DECISION (fixed)
# =========================
PASSES_N = 6
# Paper defaults stored for audit (Eq 10 inputs)
FIELD_DRY_DENSITY_GCM3 = 1.84
MOISTURE_W_PERCENT = 10.0
# Paper indicates relatively flat grade ~2°; store as default
DEFAULT_SLOPE_G_DEG = 2.0
# Paper says LF result ~49.5% for rollers; store as fixed default
DEFAULT_LF = 0.495
# Use same clayey density used elsewhere in paper (store as default)
DEFAULT_SOIL_DENSITY_KGM3 = 1840.0
# =========================
# PAPER TABLE 7 (rollers)
# =========================
ROLLERS = {
   "Sheepsfoot": {
       "ResourceName": "ROLLER_Sheepsfoot",
       "RollerType": "Sheepsfoot roller",
       "Power_kW": 75.0,
       "CompactedWidth_m": 1.68,
       "CompactedThickness_mm": 150.0,
       "Speed_kmh": 12.0,
       "FuelRate_L_per_h": 8.0,
       "UseFor": "CUT"
   },
   "Vibratory": {
       "ResourceName": "ROLLER_Vibratory",
       "RollerType": "Vibratory roller",
       "Power_kW": 98.0,
       "CompactedWidth_m": 2.13,
       "CompactedThickness_mm": 100.0,
       "Speed_kmh": 10.0,
       "FuelRate_L_per_h": 10.0,
       "UseFor": "FILL"
   }
}
# Compaction productivity model (Eq 11): Pr = (L * V * S) / N
# Works dimensionally if V in km/h and S in mm (gives m3/h after implicit conversions).
PROD_MODEL = {
   "EquationId": "Eq11",
   "Form": "Pr_roll_m3ph = (L_m * V_kmh * S_mm) / N",
   "UnitNote": "If V in km/h and S in mm, result is m3/h (km→m and mm→m conversions cancel)."
}
# Roller LF models (Eq 12 and Eq 13) stored for audit + later computation
LF_MODEL = {
   "EquationId_LF1": "Eq12",
   "LF1_Form": "LF1 = 0.05173 * exp(0.00142 * gamma_kgm3)",
   "LF1_coeffA": 0.05173,
   "LF1_coeffB": 0.00142,
   "EquationId_LF2": "Eq13",
   "LF2_Form": "LF2 = 0.21032 * (G_deg ** 0.43210)",
   "LF2_coeffA": 0.21032,
   "LF2_exponent": 0.43210,
   "LF_CombineMethod": "PaperResultUsedAsDefault",
}
# =========================
# PSET NAMES
# =========================
PSET_ZONE      = "Pset_EarthworkZone"
PSET_ZONE_QTY  = "Pset_EarthworkZoneQuantities"
PSET_ROLLER    = "Pset_EarthworkCompactorParameters"
PSET_COMP_TASK = "Pset_EarthworkCompactionTaskInputs"
PSET_COMP_LF   = "Pset_EarthworkCompactionLoadFactorModel"
PSET_COMP_PROD = "Pset_EarthworkCompactionProductivityModel"
PSET_PROV      = "Pset_DataProvenance"
# =========================
# Helpers
# =========================
def api(usecase, f, **kw):
   return ifcopenshell.api.run(usecase, f, **kw)
def guid():
   return ifcopenshell.guid.new()
def get_owner_history(f):
   oh = f.by_type("IfcOwnerHistory")
   return oh[0] if oh else None
def get_project(f):
   prj = f.by_type("IfcProject")
   return prj[0] if prj else None
def get_pset(product, name):
   for rel in getattr(product, "IsDefinedBy", []) or []:
       pd = getattr(rel, "RelatingPropertyDefinition", None)
       if pd and pd.is_a("IfcPropertySet") and pd.Name == name:
           return pd
   return None
def ensure_pset(f, product, name):
   p = get_pset(product, name)
   if p:
       return p
   return api("pset.add_pset", f, product=product, name=name)
def pset_props(pset):
   out = {}
   if not pset:
       return out
   for p in getattr(pset, "HasProperties", []) or []:
       if p.is_a("IfcPropertySingleValue") and p.NominalValue is not None:
           try:
               out[p.Name] = p.NominalValue.wrappedValue
           except Exception:
               out[p.Name] = p.NominalValue
   return out
def ensure_resource(f, name):
   for r in f.by_type("IfcConstructionEquipmentResource"):
       if getattr(r, "Name", None) == name:
           return r
   return f.create_entity(
       "IfcConstructionEquipmentResource",
       GlobalId=guid(),
       OwnerHistory=get_owner_history(f),
       Name=name
   )
def ensure_task(f, name):
   for t in f.by_type("IfcTask"):
       if getattr(t, "Name", None) == name:
           return t
   return f.create_entity(
       "IfcTask",
       GlobalId=guid(),
       OwnerHistory=get_owner_history(f),
       Name=name
   )
def ensure_rel_assigns_to_process(f, task, product):
   for rel in f.by_type("IfcRelAssignsToProcess"):
       if rel.RelatingProcess == task and product in (rel.RelatedObjects or []):
           return rel
   return f.create_entity(
       "IfcRelAssignsToProcess",
       GlobalId=guid(),
       OwnerHistory=get_owner_history(f),
       RelatedObjects=[product],
       RelatingProcess=task
   )
def ensure_rel_assigns_to_resource(f, task, resource):
   for rel in f.by_type("IfcRelAssignsToResource"):
       if rel.RelatingResource == resource and task in (rel.RelatedObjects or []):
           return rel
   return f.create_entity(
       "IfcRelAssignsToResource",
       GlobalId=guid(),
       OwnerHistory=get_owner_history(f),
       RelatedObjects=[task],
       RelatingResource=resource
   )
def roadpart_zone_info(rp):
   ps = pset_props(get_pset(rp, PSET_ZONE))
   zid = ps.get("ZoneId", "") or (getattr(rp, "Name", "") or "")
   ch0 = ps.get("ChainageStart_m", None)
   ch1 = ps.get("ChainageEnd_m", None)
   return zid, ch0, ch1
def roadpart_qty(rp):
   q = pset_props(get_pset(rp, PSET_ZONE_QTY))
   def fnum(x):
       try: return float(x)
       except: return None
   return {
       "CutVolume_Bank_m3": fnum(q.get("CutVolume_Bank_m3", None)),
       "FillVolume_Compacted_m3": fnum(q.get("FillVolume_Compacted_m3", None)),
       "FillVolume_BankRequired_m3": fnum(q.get("FillVolume_BankRequired_m3", None)),
   }
# =========================
# MAIN
# =========================
f = IfcStore.get_file()
if not f:
   raise RuntimeError("No IFC file open in Bonsai.")
project = get_project(f)
if not project:
   raise RuntimeError("No IfcProject found.")
roadparts = f.by_type("IfcRoadPart")
if not roadparts:
   raise RuntimeError("No IfcRoadPart found. Run semantic enrichment first.")
# 1) Create/ensure roller resources + store their parameters
roller_res = {}
for key, spec in ROLLERS.items():
   r = ensure_resource(f, spec["ResourceName"])
   roller_res[key] = r
   ps = ensure_pset(f, r, PSET_ROLLER)
   api("pset.edit_pset", f, pset=ps, properties={
       "RollerType": spec["RollerType"],
       "RatedPower_kW": float(spec["Power_kW"]),
       "CompactedWidth_m": float(spec["CompactedWidth_m"]),
       "CompactedThickness_mm": float(spec["CompactedThickness_mm"]),
       "Speed_kmh": float(spec["Speed_kmh"]),
       "FuelConsumptionRate_L_per_h": float(spec["FuelRate_L_per_h"]),
       "FuelType": "Diesel",
       "UseFor": spec["UseFor"],
       "Passes_N_Default": int(PASSES_N),
   })
   prov = ensure_pset(f, r, PSET_PROV)
   api("pset.edit_pset", f, pset=prov, properties={
       "ParameterSource": "Paper_Table7",
       "Notes": "Compaction roller parameters stored; no calculations performed here."
   })
# 2) Store compaction models at project level (agent reads once)
ps_prod = ensure_pset(f, project, PSET_COMP_PROD)
api("pset.edit_pset", f, pset=ps_prod, properties={
   **PROD_MODEL,
   "Passes_N_Default": int(PASSES_N),
})
ps_lf = ensure_pset(f, project, PSET_COMP_LF)
api("pset.edit_pset", f, pset=ps_lf, properties={
   **LF_MODEL,
   "SoilDensity_kgm3_Default": float(DEFAULT_SOIL_DENSITY_KGM3),
   "SlopeGrade_deg_Default": float(DEFAULT_SLOPE_G_DEG),
   "LoadFactor_fixed_Default": float(DEFAULT_LF),
   "FieldDryDensity_gcm3_Default": float(FIELD_DRY_DENSITY_GCM3),
   "Moisture_w_percent_Default": float(MOISTURE_W_PERCENT),
   "Passes_N_Default": int(PASSES_N),
})
prov_proj = ensure_pset(f, project, PSET_PROV)
api("pset.edit_pset", f, pset=prov_proj, properties={
   "CompactionModelSource": "Lou_et_al_2025",
   "CompactionSummary": "Two rollers (sheepsfoot for cut, vibratory for fill), N=6 passes, productivity Eq11, LF Eq12/13 with default LF=0.495.",
})
# 3) Create tasks per RoadPart and link to RoadPart + correct roller
created = 0
linked = 0
skipped_missing_qty = 0
for rp in roadparts:
   rp_name = getattr(rp, "Name", None) or f"RoadPart_{rp.id()}"
   zone_id, ch0, ch1 = roadpart_zone_info(rp)
   q = roadpart_qty(rp)
   if q["CutVolume_Bank_m3"] is None and q["FillVolume_Compacted_m3"] is None:
       skipped_missing_qty += 1
       continue
   # --- CUT compaction task (Sheepsfoot) ---
   t_cut_name = f"COMPACT_CUT_{rp_name}"
   t_cut = ensure_task(f, t_cut_name)
   ps_tc = ensure_pset(f, t_cut, PSET_COMP_TASK)
   api("pset.edit_pset", f, pset=ps_tc, properties={
       "Stage": "COMPACTION",
       "CompactionType": "CUT",
       "AssignedCompactor": "Sheepsfoot",
       "ZoneId": str(zone_id),
       "ChainageStart_m": float(ch0) if ch0 is not None else None,
       "ChainageEnd_m": float(ch1) if ch1 is not None else None,
       "Passes_N": int(PASSES_N),
       "FieldDryDensity_gcm3": float(FIELD_DRY_DENSITY_GCM3),
       "Moisture_w_percent": float(MOISTURE_W_PERCENT),
       "SoilDensity_kgm3": float(DEFAULT_SOIL_DENSITY_KGM3),
       "SlopeGrade_deg": float(DEFAULT_SLOPE_G_DEG),
       "LoadFactor_fixed": float(DEFAULT_LF),
       # treated volume (proxy) – flagged clearly
       "TreatedVolume_m3": float(q["CutVolume_Bank_m3"] or 0.0),
       "TreatedVolumeBasis": "BANK_PROXY",
       "InputQuantityRef": f"IfcRoadPart.{PSET_ZONE_QTY}.CutVolume_Bank_m3",
       "IsActive": bool((q["CutVolume_Bank_m3"] or 0.0) > 0.0),
       "AssumptionNote": "CUT compaction treated volume uses cut bank volume as proxy; replace with pavement-layer volume if available."
   })
   prov_tc = ensure_pset(f, t_cut, PSET_PROV)
   api("pset.edit_pset", f, pset=prov_tc, properties={
       "ModelSource": "Lou_et_al_2025",
       "Notes": "Compaction inputs stored only; productivity/time/fuel/CO2 computed later by agent."
   })
   ensure_rel_assigns_to_process(f, t_cut, rp)
   ensure_rel_assigns_to_resource(f, t_cut, roller_res["Sheepsfoot"])
   linked += 2
   # --- FILL compaction task (Vibratory) ---
   t_fill_name = f"COMPACT_FILL_{rp_name}"
   t_fill = ensure_task(f, t_fill_name)
   ps_tf = ensure_pset(f, t_fill, PSET_COMP_TASK)
   api("pset.edit_pset", f, pset=ps_tf, properties={
       "Stage": "COMPACTION",
       "CompactionType": "FILL",
       "AssignedCompactor": "Vibratory",
       "ZoneId": str(zone_id),
       "ChainageStart_m": float(ch0) if ch0 is not None else None,
       "ChainageEnd_m": float(ch1) if ch1 is not None else None,
       "Passes_N": int(PASSES_N),
       "FieldDryDensity_gcm3": float(FIELD_DRY_DENSITY_GCM3),
       "Moisture_w_percent": float(MOISTURE_W_PERCENT),
       "SoilDensity_kgm3": float(DEFAULT_SOIL_DENSITY_KGM3),
       "SlopeGrade_deg": float(DEFAULT_SLOPE_G_DEG),
       "LoadFactor_fixed": float(DEFAULT_LF),
       # treated volume (best available from your file)
       "TreatedVolume_m3": float(q["FillVolume_Compacted_m3"] or 0.0),
       "TreatedVolumeBasis": "COMPACTED",
       "InputQuantityRef": f"IfcRoadPart.{PSET_ZONE_QTY}.FillVolume_Compacted_m3",
       "IsActive": bool((q["FillVolume_Compacted_m3"] or 0.0) > 0.0),
   })
   prov_tf = ensure_pset(f, t_fill, PSET_PROV)
   api("pset.edit_pset", f, pset=prov_tf, properties={
       "ModelSource": "Lou_et_al_2025",
       "Notes": "Compaction inputs stored only; productivity/time/fuel/CO2 computed later by agent."
   })
   ensure_rel_assigns_to_process(f, t_fill, rp)
   ensure_rel_assigns_to_resource(f, t_fill, roller_res["Vibratory"])
   linked += 2
   created += 2
print("---- SUMMARY ----")
print(f"RoadParts found: {len(roadparts)}")
print(f"Compaction tasks ensured: {created} (2 per RoadPart)")
print(f"Links ensured (Task->RoadPart and Task->Resource): {linked}")
print(f"Skipped RoadParts missing zone quantities: {skipped_missing_qty}")
print("Done. Export IFC from Bonsai to persist changes.")
