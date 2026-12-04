import ifcopenshell
import ifcopenshell.api
# Bonsai / BlenderBIM
try:
   from bonsai.bim.ifc import IfcStore
except Exception:
   from blenderbim.bim.ifc import IfcStore
# -----------------------------
# USER STRATEGY SETTINGS
# -----------------------------
BORROW_PIT_DISTANCE_M = 5000.0  # one-way distance (m)
# -----------------------------
# PSET NAMES (publication-friendly)
# -----------------------------
PSET_HAULER = "Pset_EarthworkHaulerParameters"
PSET_TTASK  = "Pset_EarthworkTransportTask"
PSET_TSTRAT = "Pset_EarthworkTransportStrategy"
PSET_PROV   = "Pset_DataProvenance"
PSET_ZONE_QTY = "Pset_EarthworkZoneQuantities"  # already present from your CSV enrichment
PSET_ZONE     = "Pset_EarthworkZone"            # chainage + zone id
# -----------------------------
# PAPER VALUES (Table 5)
# Units in the paper table:
# Capacity (m3), Fuel (L/h), Speed (m/s), LoadFactor (-)
# -----------------------------
HAULERS = {
   "WheelDozer": {
       "Capacity_m3": 15.0,
       "Fuel_L_per_h": 8.7,
       "SpeedLoaded_mps": 3.0,
       "SpeedEmpty_mps": 6.0,
       "LoadFactorLoaded": 0.45,
       "LoadFactorEmpty": 0.80,
       "EconomicHaulDistanceRange_m": "0-100",
       "TypicalUse": "Very short haul / push"
   },
   "TractorScraper": {
       "Capacity_m3": 18.0,
       "Fuel_L_per_h": 40.0,
       "SpeedLoaded_mps": 4.0,
       "SpeedEmpty_mps": 8.0,
       "LoadFactorLoaded": 0.40,
       "LoadFactorEmpty": 0.75,
       "EconomicHaulDistanceRange_m": "100-1000",
       "TypicalUse": "Medium haul / cut-to-fill"
   },
   "ArticulatedDumpTruck": {
       "Capacity_m3": 25.0,
       "Fuel_L_per_h": 20.0,
       "SpeedLoaded_mps": 8.0,
       "SpeedEmpty_mps": 12.0,
       "LoadFactorLoaded": 0.25,
       "LoadFactorEmpty": 0.50,
       "EconomicHaulDistanceRange_m": ">1000",
       "TypicalUse": "Long haul / borrow or dump"
   }
}
# -----------------------------
# Helpers
# -----------------------------
def api(usecase, f, **kw):
   return ifcopenshell.api.run(usecase, f, **kw)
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
def get_owner_history(f):
   oh = f.by_type("IfcOwnerHistory")
   return oh[0] if oh else None
def guid():
   return ifcopenshell.guid.new()
def get_project(f):
   prj = f.by_type("IfcProject")
   return prj[0] if prj else None
def find_by_name(entities, name):
   for e in entities:
       if getattr(e, "Name", None) == name:
           return e
   return None
def ensure_rel_assigns_to_process(f, task, product):
   # avoid duplicates
   for rel in f.by_type("IfcRelAssignsToProcess"):
       if rel.RelatingProcess == task and product in (rel.RelatedObjects or []):
           return rel
   rel = f.create_entity(
       "IfcRelAssignsToProcess",
       GlobalId=guid(),
       OwnerHistory=get_owner_history(f),
       RelatedObjects=[product],
       RelatingProcess=task
   )
   return rel
def ensure_rel_assigns_to_resource(f, task, resource):
   for rel in f.by_type("IfcRelAssignsToResource"):
       if rel.RelatingResource == resource and task in (rel.RelatedObjects or []):
           return rel
   rel = f.create_entity(
       "IfcRelAssignsToResource",
       GlobalId=guid(),
       OwnerHistory=get_owner_history(f),
       RelatedObjects=[task],
       RelatingResource=resource
   )
   return rel
def chainage_of_roadpart(rp):
   z = pset_props(get_pset(rp, PSET_ZONE))
   if "ChainageStart_m" in z and "ChainageEnd_m" in z:
       return float(z["ChainageStart_m"]), float(z["ChainageEnd_m"]), z.get("ZoneId",
"")
   # fallback: try identity pset if you have it
   rid = pset_props(get_pset(rp, "Pset_RoadPartIdentity"))
   if "ChainageFrom_m" in rid and "ChainageTo_m" in rid:
       return float(rid["ChainageFrom_m"]), float(rid["ChainageTo_m"]), z.get("ZoneId","")
   return None, None, z.get("ZoneId","")
# -----------------------------
# MAIN
# -----------------------------
f = IfcStore.get_file()
if not f:
   raise RuntimeError("No IFC open in Bonsai.")
project = get_project(f)
if not project:
   raise RuntimeError("No IfcProject found.")
# 1) Ensure hauler resources exist + store paper parameters
existing_resources = {r.Name: r for r in f.by_type("IfcConstructionEquipmentResource")
if getattr(r,"Name",None)}
resources = {}
for name, params in HAULERS.items():
   res_name = f"HAULER_{name}"
   res = existing_resources.get(res_name)
   if not res:
       res = f.create_entity(
           "IfcConstructionEquipmentResource",
           GlobalId=guid(),
           OwnerHistory=get_owner_history(f),
           Name=res_name
       )
   ps = ensure_pset(f, res, PSET_HAULER)
   api("pset.edit_pset", f, pset=ps, properties={
       "EquipmentName": name,
       "CarryingCapacity_m3": float(params["Capacity_m3"]),
       "FuelConsumptionRate_L_per_h": float(params["Fuel_L_per_h"]),
       "SpeedLoaded_mps": float(params["SpeedLoaded_mps"]),
       "SpeedEmpty_mps": float(params["SpeedEmpty_mps"]),
       "LoadFactorLoaded": float(params["LoadFactorLoaded"]),
       "LoadFactorEmpty": float(params["LoadFactorEmpty"]),
       "EconomicHaulDistanceRange_m": str(params["EconomicHaulDistanceRange_m"]),
       "TypicalUse": str(params["TypicalUse"]),
       "FuelType": "Diesel",
   })
   prov = ensure_pset(f, res, PSET_PROV)
   api("pset.edit_pset", f, pset=prov, properties={
       "ParameterSource": "Paper_Table5",
       "Notes": "Hauler parameters stored for later fuel/CO2 calculation. No CO2 computed here."
   })
   resources[name] = res
# 2) Store global transport strategy at project level (so your agent can read intent)
pstr = ensure_pset(f, project, PSET_TSTRAT)
api("pset.edit_pset", f, pset=pstr, properties={
   "StrategyName": "Scraper_Internal_then_BorrowTruck",
   "InternalTransportHauler": "TractorScraper",
   "BorrowTransportHauler": "ArticulatedDumpTruck",
   "BorrowPitDistance_m": float(BORROW_PIT_DISTANCE_M),
   "BorrowPitRoundTripDistance_m": float(2.0 * BORROW_PIT_DISTANCE_M),
   "AllocationRule": (
       "Use internal cut-to-fill (scraper) while cumulative bank cut >= cumulative bank-required fill. "
       "When cumulative reaches deficit, remaining bank-required fill is supplied from borrow pit (dump truck). "
       "Allocation volumes are computed later by agentic AI from Pset_EarthworkZoneQuantities."
   ),
   "VolumeInputs": "CutVolume_Bank_m3 and FillVolume_BankRequired_m3 on IfcRoadPart",
})
# 3) Create per-RoadPart transport tasks and link them
existing_tasks = {t.Name: t for t in f.by_type("IfcTask") if getattr(t,"Name",None)}
roadparts = f.by_type("IfcRoadPart")
if not roadparts:
   raise RuntimeError("No IfcRoadPart found. Your semantic enrichment must include IfcRoadPart.")
created_tasks = 0
linked_tasks = 0
for rp in roadparts:
   ch0, ch1, zid = chainage_of_roadpart(rp)
   if ch0 is None or ch1 is None:
       continue
   rp_name = getattr(rp, "Name", None) or f"RP_{ch0:g}_{ch1:g}"
   zone_id = zid or rp_name
   # INTERNAL task (Scraper)
   t_int_name = f"TT_INTERNAL_{rp_name}"
   t_int = existing_tasks.get(t_int_name)
   if not t_int:
       t_int = f.create_entity(
           "IfcTask",
           GlobalId=guid(),
           OwnerHistory=get_owner_history(f),
           Name=t_int_name
       )
       existing_tasks[t_int_name] = t_int
       created_tasks += 1
   ps_int = ensure_pset(f, t_int, PSET_TTASK)
   api("pset.edit_pset", f, pset=ps_int, properties={
       "TransportType": "INTERNAL_CUT_TO_FILL",
       "AssignedHauler": "TractorScraper",
       "EconomicHaulDistanceRange_m": "100-1000",
       "HaulDistanceMethod": "MassHaul_AverageDistance",
       "ActivationRule": "Active when internal bank cut is available (cumulative balance >= 0).",
       "ZoneId": str(zone_id),
       "ChainageStart_m": float(ch0),
       "ChainageEnd_m": float(ch1),
       "InputQuantityRefs": "IfcRoadPart.Pset_EarthworkZoneQuantities.(CutVolume_Bank_m3, FillVolume_BankRequired_m3)"
   })
   ensure_rel_assigns_to_process(f, t_int, rp)
   ensure_rel_assigns_to_resource(f, t_int, resources["TractorScraper"])
   linked_tasks += 1
   # BORROW task (Dump truck)
   t_bor_name = f"TT_BORROW_{rp_name}"
   t_bor = existing_tasks.get(t_bor_name)
   if not t_bor:
       t_bor = f.create_entity(
           "IfcTask",
           GlobalId=guid(),
           OwnerHistory=get_owner_history(f),
           Name=t_bor_name
       )
       existing_tasks[t_bor_name] = t_bor
       created_tasks += 1
   ps_b = ensure_pset(f, t_bor, PSET_TTASK)
   api("pset.edit_pset", f, pset=ps_b, properties={
       "TransportType": "BORROW_TO_FILL",
       "AssignedHauler": "ArticulatedDumpTruck",
       "EconomicHaulDistanceRange_m": ">1000",
       "HaulDistanceMethod": "AssumedConstant",
       "BorrowPitDistance_m": float(BORROW_PIT_DISTANCE_M),
       "BorrowPitRoundTripDistance_m": float(2.0 * BORROW_PIT_DISTANCE_M),
       "ActivationRule": "Active when internal cut is insufficient (cumulative balance < 0).",
       "ZoneId": str(zone_id),
       "ChainageStart_m": float(ch0),
       "ChainageEnd_m": float(ch1),
       "InputQuantityRefs":
"IfcRoadPart.Pset_EarthworkZoneQuantities.FillVolume_BankRequired_m3 (shortfall computed later)"
   })
   ensure_rel_assigns_to_process(f, t_bor, rp)
   ensure_rel_assigns_to_resource(f, t_bor, resources["ArticulatedDumpTruck"])
   linked_tasks += 1
print("---- SUMMARY ----")
print(f"RoadParts processed: {len(roadparts)}")
print(f"Tasks created: {created_tasks}")
print(f"Task links created/ensured: {linked_tasks}")
print("Done. Export IFC from Bonsai to persist changes.")
