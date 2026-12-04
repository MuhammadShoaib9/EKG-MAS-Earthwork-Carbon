import ifcopenshell
import ifcopenshell.api
try:
   from bonsai.bim.ifc import IfcStore
except Exception:
   from blenderbim.bim.ifc import IfcStore
# -------------------------
# YOUR ASSUMPTION
# -------------------------
ROAD_FORMATION_WIDTH_M = 7.0
# Paper layer thicknesses (Table 7)
SHEEPSFOOT_THICKNESS_M = 0.150  # 150 mm for CUT
VIBRATORY_THICKNESS_M  = 0.100  # 100 mm for FILL (kept for reference)
# -------------------------
# Psets used in your model
# -------------------------
PSET_ZONE      = "Pset_EarthworkZone"
PSET_ZONE_QTY  = "Pset_EarthworkZoneQuantities"
PSET_COMP_TASK = "Pset_EarthworkCompactionTaskInputs"
PSET_PROV      = "Pset_DataProvenance"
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
def get_zone_chainage(rp):
   z = pset_props(get_pset(rp, PSET_ZONE))
   a = z.get("ChainageStart_m", None)
   b = z.get("ChainageEnd_m", None)
   zid = z.get("ZoneId", "") or (getattr(rp, "Name", "") or "")
   try:
       return zid, float(a), float(b)
   except Exception:
       return zid, None, None
def get_cut_volume_bank(rp):
   q = pset_props(get_pset(rp, PSET_ZONE_QTY))
   v = q.get("CutVolume_Bank_m3", 0.0)
   try:
       return float(v)
   except Exception:
       return 0.0
def find_task_by_name(f, name):
   for t in f.by_type("IfcTask"):
       if getattr(t, "Name", None) == name:
           return t
   return None
# -------------------------
# MAIN
# -------------------------
f = IfcStore.get_file()
if not f:
   raise RuntimeError("No IFC open in Bonsai.")
roadparts = f.by_type("IfcRoadPart")
if not roadparts:
   raise RuntimeError("No IfcRoadPart found.")
updated = 0
skipped = 0
for rp in roadparts:
   rp_name = getattr(rp, "Name", None) or f"RoadPart_{rp.id()}"
   zone_id, ch0, ch1 = get_zone_chainage(rp)
   if ch0 is None or ch1 is None:
       skipped += 1
       continue
   length_m = max(0.0, ch1 - ch0)
   # Use cut presence to activate/deactivate CUT compaction task
   cut_bank = get_cut_volume_bank(rp)
   is_active = bool(cut_bank > 0.0)
   # Geometry-based treated volume for CUT compaction
   treated_vol_cut = length_m * ROAD_FORMATION_WIDTH_M * SHEEPSFOOT_THICKNESS_M
   task_name = f"COMPACT_CUT_{rp_name}"
   t = find_task_by_name(f, task_name)
   if not t:
       # If you somehow deleted tasks, we won't recreate here; this is strictly an updater.
       skipped += 1
       continue
   ps = ensure_pset(f, t, PSET_COMP_TASK)
   api("pset.edit_pset", f, pset=ps, properties={
       "Stage": "COMPACTION",
       "CompactionType": "CUT",
       "ZoneId": str(zone_id),
       "ChainageStart_m": float(ch0),
       "ChainageEnd_m": float(ch1),
       # NEW: geometry-based volume
       "RoadFormationWidth_m": float(ROAD_FORMATION_WIDTH_M),
       "TreatmentThickness_m": float(SHEEPSFOOT_THICKNESS_M),
       "TreatedVolume_m3": float(treated_vol_cut),
       "TreatedVolumeBasis": "GEOMETRY_WIDTHxTHICKNESSxLENGTH",
       "InputQuantityRef": "Derived from chainage length × assumed formation width × assumed treatment thickness",
       "IsActive": is_active,
       # Keep a clean audit note
       "AssumptionNote": (
           "CUT compaction treated volume computed as (ChainageEnd-ChainageStart) × RoadFormationWidth × TreatmentThickness. "
           "RoadFormationWidth assumed 7.0 m; TreatmentThickness 0.15 m (paper Table 7 sheepsfoot layer)."
       )
   })
   prov = ensure_pset(f, t, PSET_PROV)
   api("pset.edit_pset", f, pset=prov, properties={
       "CutCompactionVolumeMethod": "GeometryBased",
       "RoadFormationWidth_m": float(ROAD_FORMATION_WIDTH_M),
       "TreatmentThickness_m": float(SHEEPSFOOT_THICKNESS_M),
       "Notes": "Overrides prior BANK_PROXY treated volume if it existed."
   })
   updated += 1
print("---- SUMMARY ----")
print(f"RoadParts: {len(roadparts)}")
print(f"CUT compaction tasks updated (geometry-based): {updated}")
print(f"Skipped (missing chainage or task): {skipped}")
print("Done. Export IFC from Bonsai to persist changes.")
