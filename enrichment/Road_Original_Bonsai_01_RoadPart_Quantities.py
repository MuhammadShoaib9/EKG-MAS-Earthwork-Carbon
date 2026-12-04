import os
import csv
import re
import ifcopenshell
import ifcopenshell.api
# Bonsai / BlenderBIM
try:
   from bonsai.bim.ifc import IfcStore
except Exception:
   from blenderbim.bim.ifc import IfcStore
# =========================
# USER SETTINGS
# =========================
CSV_PATH = r"earthwork_zone_template.csv"  # <-- CHANGE THIS ACCORDING TO YOUR FOLDER WHERE THE FILE IS SAVED
TOL_M = 0.05  # chainage matching tolerance (m)
# CSV columns (template)
COL_ZONE_ID = "zone_id"
COL_FROM = "sta_from_m"
COL_TO = "sta_to_m"
COL_CUT = "cut_bank_m3"
COL_FILL = "fill_comp_m3"
COL_SHRINK = "shrink_compacted_per_bank"
COL_SWELL = "swell_loose_per_bank"
COL_FILL_BANK_REQ = "fill_bank_required_m3"
# Psets (publication naming)
PSET_ZONE = "Pset_EarthworkZone"                   # ZoneId + ChainageStart/End/Mid only
PSET_ZONE_QTY = "Pset_EarthworkZoneQuantities"     # ONLY on IfcRoadPart (both cut+fill)
PSET_ELEM_QTY = "Pset_EarthworkElementQuantities"  # ONLY on IfcEarthworksCut/Fill
PSET_PROV = "Pset_DataProvenance"
PSET_RP_ID = "Pset_RoadPartIdentity"
# parse RP name like RP_0250_0300 or IfcRoadPart/RP_0250_0300
RP_NAME_RE = re.compile(r"RP[_/ ](\d+(?:\.\d+)?)_(\d+(?:\.\d+)?)", re.IGNORECASE)
# =========================
# IFC helpers
# =========================
def api(usecase, f, **kw):
   return ifcopenshell.api.run(usecase, f, **kw)
def get_pset(product, name):
   for rel in getattr(product, "IsDefinedBy", []) or []:
       pd = getattr(rel, "RelatingPropertyDefinition", None)
       if pd and pd.is_a("IfcPropertySet") and pd.Name == name:
           return pd
   return None
def pset_props(pset):
   out = {}
   if not pset:
       return out
   for p in getattr(pset, "HasProperties", []) or []:
       if p.is_a("IfcPropertySingleValue"):
           v = getattr(p, "NominalValue", None)
           if v is None:
               continue
           try:
               out[p.Name] = v.wrappedValue
           except Exception:
               out[p.Name] = v
   return out
def ensure_pset(f, product, name):
   p = get_pset(product, name)
   if p:
       return p
   return api("pset.add_pset", f, product=product, name=name)
def delete_single_value_prop(pset, prop_name):
   """True delete (removes the property object from the Pset)."""
   if not pset or not getattr(pset, "HasProperties", None):
       return False
   props = list(pset.HasProperties)
   new_props = [p for p in props if not (p.is_a("IfcPropertySingleValue") and p.Name
== prop_name)]
   if len(new_props) != len(props):
       pset.HasProperties = tuple(new_props)
       return True
   return False
def is_cut(ent):
   if ent.is_a("IfcEarthworksCut"):
       return True
   # fallback if some tool stored as GeographicElement with ObjectType tag
   return ent.is_a("IfcGeographicElement") and getattr(ent, "ObjectType", "") == "IfcEarthworksCut"
def is_fill(ent):
   if ent.is_a("IfcEarthworksFill"):
       return True
   return ent.is_a("IfcGeographicElement") and getattr(ent, "ObjectType", "") == "IfcEarthworksFill"
def roadpart_chainage(rp):
   """ Read chainage from: 1) Pset_RoadPartIdentity (ChainageFrom_m/ChainageTo_m) 2) RP Name like RP_0250_0300 3) Pset_EarthworkZone (ChainageStart/End) """
   d = pset_props(get_pset(rp, PSET_RP_ID))
   if "ChainageFrom_m" in d and "ChainageTo_m" in d:
       return float(d["ChainageFrom_m"]), float(d["ChainageTo_m"])
   nm = getattr(rp, "Name", "") or ""
   m = RP_NAME_RE.search(nm)
   if m:
       return float(m.group(1)), float(m.group(2))
   z = pset_props(get_pset(rp, PSET_ZONE))
   if "ChainageStart_m" in z and "ChainageEnd_m" in z:
       return float(z["ChainageStart_m"]), float(z["ChainageEnd_m"])
   return None, None
def build_containment_map(f):
   """Map: roadpart_id -> list(child elements) from IfcRelContainedInSpatialStructure"""
   m = {}
   for rel in f.by_type("IfcRelContainedInSpatialStructure"):
       rs = getattr(rel, "RelatingStructure", None)
       if not rs:
           continue
       m.setdefault(rs.id(), [])
       m[rs.id()].extend(list(getattr(rel, "RelatedElements", []) or []))
   return m
# =========================
# CSV helpers
# =========================
def read_csv_rows(path):
   rows = []
   with open(path, "r", newline="", encoding="utf-8-sig") as fcsv:
       rd = csv.DictReader(fcsv)
       for r in rd:
           try:
               rows.append({
                   "zone_id": str(r.get(COL_ZONE_ID, "")).strip().upper(),
                   "from": float(r[COL_FROM]),
                   "to": float(r[COL_TO]),
                   "cut_bank_m3": float(r.get(COL_CUT, 0) or 0),
                   "fill_comp_m3": float(r.get(COL_FILL, 0) or 0),
                   "shrink": float(r.get(COL_SHRINK, 0) or 0),
                   "swell": float(r.get(COL_SWELL, 0) or 0),
                   "fill_bank_req": float(r.get(COL_FILL_BANK_REQ, 0) or 0),
               })
           except Exception:
               continue
   return rows
def best_match_csv(rows, a, b, tol):
   best = None
   best_err = 1e18
   for r in rows:
       if abs(r["from"] - a) <= tol and abs(r["to"] - b) <= tol:
           err = abs(r["from"] - a) + abs(r["to"] - b)
           if err < best_err:
               best_err = err
               best = r
   return best
# =========================
# MAIN
# =========================
f = IfcStore.get_file()
if not f:
   raise RuntimeError("No IFC file open in Bonsai.")
if not os.path.exists(CSV_PATH):
   raise RuntimeError(f"CSV not found. Fix CSV_PATH:\n{CSV_PATH}")
csv_rows = read_csv_rows(CSV_PATH)
if not csv_rows:
   raise RuntimeError("CSV loaded 0 rows. Check headers and content.")
dataset = os.path.basename(CSV_PATH)
roadparts = f.by_type("IfcRoadPart")
if not roadparts:
   raise RuntimeError("No IfcRoadPart found. Your 'semantic enriched version' must include them.")
containment = build_containment_map(f)
rp_updated = 0
elem_updated = 0
rp_no_match = 0
for rp in roadparts:
   a, b = roadpart_chainage(rp)
   if a is None or b is None:
       continue
   row = best_match_csv(csv_rows, a, b, TOL_M)
   if not row:
       rp_no_match += 1
       continue
   # -----------------------
   # 1) RoadPart: clean zone identity + chainage (no duplicates)
   # -----------------------
   pz = ensure_pset(f, rp, PSET_ZONE)
   api("pset.edit_pset", f, pset=pz, properties={
       "ZoneId": row["zone_id"],
       "ZoneType": "EARTHWORK_ZONE",
       "ChainageStart_m": float(row["from"]),
       "ChainageEnd_m": float(row["to"]),
       "ChainageMid_m": float((row["from"] + row["to"]) / 2.0),
   })
   # delete legacy duplicates if present
   delete_single_value_prop(pz, "ChainageFrom_m")
   delete_single_value_prop(pz, "ChainageTo_m")
   # -----------------------
   # 2) RoadPart: zone quantities (BOTH cut+fill)
   # -----------------------
   pq = ensure_pset(f, rp, PSET_ZONE_QTY)
   api("pset.edit_pset", f, pset=pq, properties={
       "CutVolume_Bank_m3": float(row["cut_bank_m3"]),
       "FillVolume_Compacted_m3": float(row["fill_comp_m3"]),
       "FillVolume_BankRequired_m3": float(row["fill_bank_req"]),
       "ShrinkFactor_CompactedPerBank": float(row["shrink"]),
       "SwellFactor_LoosePerBank": float(row["swell"]),
   })
   # -----------------------
   # 3) RoadPart: provenance
   # -----------------------
   pp = ensure_pset(f, rp, PSET_PROV)
   api("pset.edit_pset", f, pset=pp, properties={
       "QuantitySource": "CSV",
       "SourceDataset": dataset,
       "MatchingKey": "IfcRoadPart chainage start/end",
       "MatchingTolerance_m": float(TOL_M),
   })
   rp_updated += 1
   # -----------------------
   # 4) Child elements: element quantities (each gets ONLY its own volume)
   # -----------------------
   children = containment.get(rp.id(), [])
   for e in children:
       if not (is_cut(e) or is_fill(e)):
           continue
       # clean zone pset on element too (optional but helps agent queries)
       ez = ensure_pset(f, e, PSET_ZONE)
       api("pset.edit_pset", f, pset=ez, properties={
           "ZoneId": row["zone_id"],
           "ZoneType": "CUT" if is_cut(e) else "FILL",
           "ChainageStart_m": float(row["from"]),
           "ChainageEnd_m": float(row["to"]),
           "ChainageMid_m": float((row["from"] + row["to"]) / 2.0),
       })
       delete_single_value_prop(ez, "ChainageFrom_m")
       delete_single_value_prop(ez, "ChainageTo_m")
       pe = ensure_pset(f, e, PSET_ELEM_QTY)
       if is_cut(e):
           vol = float(row["cut_bank_m3"])
           basis = "BANK"
           signed = -vol
       else:
           vol = float(row["fill_comp_m3"])
           basis = "COMPACTED"
           signed = vol
       api("pset.edit_pset", f, pset=pe, properties={
           "ElementVolume_m3": float(vol),
           "SignedElementVolume_m3": float(signed),
           "VolumeBasis": basis,
       })
       elem_updated += 1
print("---- SUMMARY ----")
print(f"RoadParts total: {len(roadparts)}")
print(f"RoadParts updated: {rp_updated}")
print(f"RoadParts with no CSV match: {rp_no_match}")
print(f"Cut/Fill elements updated: {elem_updated}")
print("Done. Export IFC from Bonsai to persist changes.")
