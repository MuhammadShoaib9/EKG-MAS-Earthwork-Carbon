import ifcopenshell
import ifcopenshell.api
# Bonsai / BlenderBIM
try:
   from bonsai.bim.ifc import IfcStore
except Exception:
   from blenderbim.bim.ifc import IfcStore
# =========================
# PAPER VALUES (Lou et al., 2025)
# =========================
EXCAVATOR = {
   "Name": "EXCAVATOR_Medium",
   "OperatingWeight_kg": 47627.0,
   "RatedPower_kW": 278.0,
   "CycleTime_min": 0.32,
   "BucketCapacity_m3": 3.2,
   "FuelConsumptionRate_L_per_h": 39.7,
   "FuelType": "Diesel",
   "DieselEF_kgCO2_per_L": 2.6,
}
# Excavation class / soil / schedule (paper case assumptions)
EXC_ASSUMPTIONS = {
   "ExcavationClass": 2,                # medium workability
   "SoilDensityLoose_kgm3": 1840.0,     # clayey loose density
   "DailySchedule_min": 400.0,          # includes breaks
   "BreakPerHour_min": 10.0,
   "LoadFactor_fixed": 0.51,            # 51% (paper computed)
}
# Mode model (time % and power % of max)
MODE_MODEL = {
   "ModeTime_Idle_pct": 25.0,
   "ModeTime_Move_pct": 15.0,
   "ModeTime_Work_pct": 60.0,
   "ModePower_Idle_pct": 10.0,
   "ModePower_Move_pct": 25.0,
   "ModePower_Work_pct": 60.0,
}
# Load factor model coefficients (paper equations)
LF_MODEL = {
   "LF1_coeffA": 0.0339,   # LF1 = A * exp(B * gamma)
   "LF1_coeffB": 0.0014,
   "LF2_coeffA": 0.206,    # LF2 = A * exp(B * T)
   "LF2_coeffB": 0.0026,
   "LF_CombineMethod": "Average",   # (LF1 + LF2)/2
}
# =========================
# PSET NAMES (publication-friendly)
# =========================
PSET_ZONE      = "Pset_EarthworkZone"
PSET_ZONE_QTY  = "Pset_EarthworkZoneQuantities"
PSET_EXC_EQP   = "Pset_EarthworkExcavatorParameters"
PSET_EXC_MODE  = "Pset_EarthworkExcavationModeModel"
PSET_EXC_LF    = "Pset_EarthworkLoadFactorModel"
PSET_EXC_TASK  = "Pset_EarthworkExcavationTaskInputs"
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
def ensure_rel_assigns_to_process(f, task, product):
   # RelAssignsToProcess: RelatedObjects=[product], RelatingProcess=task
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
   # RelAssignsToResource: RelatedObjects=[task], RelatingResource=resource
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
def roadpart_zone_info(rp):
   ps = pset_props(get_pset(rp, PSET_ZONE))
   zid = ps.get("ZoneId", "") or (getattr(rp, "Name", "") or "")
   a = ps.get("ChainageStart_m", None)
   b = ps.get("ChainageEnd_m", None)
   return zid, a, b
def roadpart_cut_volume_bank(rp):
   q = pset_props(get_pset(rp, PSET_ZONE_QTY))
   v = q.get("CutVolume_Bank_m3", None)
   try:
       return float(v) if v is not None else None
   except Exception:
       return None
# =========================
# MAIN
# =========================
f = IfcStore.get_file()
if not f:
   raise RuntimeError("No IFC file open in Bonsai.")
project = get_project(f)
if not project:
   raise RuntimeError("No IfcProject found in IFC.")
roadparts = f.by_type("IfcRoadPart")
if not roadparts:
   raise RuntimeError("No IfcRoadPart found. Run semantic enrichment first.")
# 1) Ensure excavator resource + store paper params
exc_res = ensure_resource(f, EXCAVATOR["Name"])
ps_eqp = ensure_pset(f, exc_res, PSET_EXC_EQP)
api("pset.edit_pset", f, pset=ps_eqp, properties={
   "MachineClass": "Medium-size excavator",
   "OperatingWeight_kg": float(EXCAVATOR["OperatingWeight_kg"]),
   "RatedPower_kW": float(EXCAVATOR["RatedPower_kW"]),
   "CycleTime_min": float(EXCAVATOR["CycleTime_min"]),
   "BucketCapacity_m3": float(EXCAVATOR["BucketCapacity_m3"]),
   "FuelConsumptionRate_L_per_h": float(EXCAVATOR["FuelConsumptionRate_L_per_h"]),
   "FuelType": str(EXCAVATOR["FuelType"]),
   "DieselEF_kgCO2_per_L": float(EXCAVATOR["DieselEF_kgCO2_per_L"]),
})
ps_mode = ensure_pset(f, exc_res, PSET_EXC_MODE)
api("pset.edit_pset", f, pset=ps_mode, properties=dict(MODE_MODEL))
ps_lf = ensure_pset(f, exc_res, PSET_EXC_LF)
api("pset.edit_pset", f, pset=ps_lf, properties={
   **LF_MODEL,
   "SoilDensityLoose_kgm3_Default": float(EXC_ASSUMPTIONS["SoilDensityLoose_kgm3"]),
   "DailySchedule_min_Default": float(EXC_ASSUMPTIONS["DailySchedule_min"]),
   "LoadFactor_fixed_Default": float(EXC_ASSUMPTIONS["LoadFactor_fixed"]),
})
ps_prov_r = ensure_pset(f, exc_res, PSET_PROV)
api("pset.edit_pset", f, pset=ps_prov_r, properties={
   "ParameterSource": "Lou_et_al_2025_Table3_Table4_Eq4_Eq5",
   "Notes": "Excavation parameters stored only; no fuel/CO2 calculated in this script."
})
# 2) Store project-level excavation assumptions too (easy for agents to query once)
ps_proj_mode = ensure_pset(f, project, PSET_EXC_MODE)
api("pset.edit_pset", f, pset=ps_proj_mode, properties=dict(MODE_MODEL))
ps_proj_lf = ensure_pset(f, project, PSET_EXC_LF)
api("pset.edit_pset", f, pset=ps_proj_lf, properties={
   **LF_MODEL,
   "SoilDensityLoose_kgm3_Default": float(EXC_ASSUMPTIONS["SoilDensityLoose_kgm3"]),
   "DailySchedule_min_Default": float(EXC_ASSUMPTIONS["DailySchedule_min"]),
   "BreakPerHour_min_Default": float(EXC_ASSUMPTIONS["BreakPerHour_min"]),
   "LoadFactor_fixed_Default": float(EXC_ASSUMPTIONS["LoadFactor_fixed"]),
   "ExcavationClass_Default": int(EXC_ASSUMPTIONS["ExcavationClass"]),
})
ps_proj_prov = ensure_pset(f, project, PSET_PROV)
api("pset.edit_pset", f, pset=ps_proj_prov, properties={
   "ExcavationModelSource": "Lou_et_al_2025",
   "ExcavationModelSummary": "3-mode excavator fuel model with LF based on soil density + daily schedule; paper defaults stored."
})
# 3) Create/ensure one excavation task per RoadPart + link to RoadPart + excavator
resource
created = 0
linked = 0
skipped_missing_qty = 0
for rp in roadparts:
   rp_name = getattr(rp, "Name", None) or f"RoadPart_{rp.id()}"
   zone_id, ch0, ch1 = roadpart_zone_info(rp)
   cut_bank = roadpart_cut_volume_bank(rp)
   if cut_bank is None:
       skipped_missing_qty += 1
       continue
   task_name = f"EXC_{rp_name}"
   t = ensure_task(f, task_name)
   # Task pset inputs (what the agent will use)
   ps_t = ensure_pset(f, t, PSET_EXC_TASK)
   api("pset.edit_pset", f, pset=ps_t, properties={
       "TransportStage": "EXCAVATION",
       "ZoneId": str(zone_id),
       "ChainageStart_m": float(ch0) if ch0 is not None else None,
       "ChainageEnd_m": float(ch1) if ch1 is not None else None,
       "TargetCutVolume_Bank_m3": float(cut_bank),
       "ExcavationClass": int(EXC_ASSUMPTIONS["ExcavationClass"]),
       "SoilDensityLoose_kgm3": float(EXC_ASSUMPTIONS["SoilDensityLoose_kgm3"]),
       "DailySchedule_min": float(EXC_ASSUMPTIONS["DailySchedule_min"]),
       "BreakPerHour_min": float(EXC_ASSUMPTIONS["BreakPerHour_min"]),
       "LoadFactorMethod": "Paper_Eq4_Eq5_then_average",
       "LoadFactor_fixed": float(EXC_ASSUMPTIONS["LoadFactor_fixed"]),
       "ModeModelRef": PSET_EXC_MODE,
       "EquipmentRef": EXCAVATOR["Name"],
       "IsActive": bool(cut_bank > 0.0),
       "InputQuantityRef": f"IfcRoadPart.{PSET_ZONE_QTY}.CutVolume_Bank_m3",
   })
   ps_prov_t = ensure_pset(f, t, PSET_PROV)
   api("pset.edit_pset", f, pset=ps_prov_t, properties={
       "InputSource": "IFC_Psets",
       "ModelSource": "Lou_et_al_2025",
       "Notes": "Task stores excavation inputs; allocation/calculation performed later by agentic AI."
   })
   # Relationships
   ensure_rel_assigns_to_process(f, t, rp)
   ensure_rel_assigns_to_resource(f, t, exc_res)
   created += 1  # ensure_task might be existing; that's fine—still counts as ensured
   linked += 2
print("---- SUMMARY ----")
print(f"RoadParts found: {len(roadparts)}")
print(f"Excavation tasks ensured (per RoadPart): {created}")
print(f"Links ensured (Task->RoadPart and Task->Resource): {linked}")
print(f"Skipped RoadParts missing {PSET_ZONE_QTY}.CutVolume_Bank_m3: {skipped_missing_qty}")
print("Done. Export IFC from Bonsai to persist changes.")
