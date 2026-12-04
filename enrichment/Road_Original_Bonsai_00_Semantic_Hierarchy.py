import re
import ifcopenshell
import ifcopenshell.api
# Bonsai / BlenderBIM compatibility
try:
   from bonsai.bim.ifc import IfcStore
except Exception:
   from blenderbim.bim.ifc import IfcStore
ZONE_RE = re.compile(r"^(CUT|FILL)_Z(\d+(?:\.\d+)?)_(\d+(?:\.\d+)?)$")
# -----------------------------
# Small API helper for signature differences
# -----------------------------
def api(usecase, f, **kw):
   return ifcopenshell.api.run(usecase, f, **kw)
def aggregate_assign(f, relating_object, products):
   # your API expects products=[...]
   return api("aggregate.assign_object", f, relating_object=relating_object,
products=products)
def spatial_assign(f, relating_structure, products):
   return api("spatial.assign_container", f, relating_structure=relating_structure,
products=products)
def reassign_class(f, product, ifc_class):
   # signature differs across builds; try common forms
   try:
       return api("root.reassign_class", f, product=product, ifc_class=ifc_class)
   except Exception:
       try:
           res = api("root.reassign_class", f, products=[product],
ifc_class=ifc_class)
           # some builds return list, some single
           if isinstance(res, list) and res:
               return res[0]
           return res if res else product
       except Exception:
           # last fallback: don't reassign, just tag
           try:
               product.ObjectType = ifc_class
           except Exception:
               pass
           return product
# -----------------------------
# Core helpers
# -----------------------------
def get_ifc_file():
   f = IfcStore.get_file()
   if not f:
       raise RuntimeError("No IFC file open in Bonsai.")
   return f
def fmt_ch(x):
   s = f"{x:g}"
   if "." in s:
       a, b = s.split(".", 1)
       a = a.zfill(4)
       return f"{a}p{b}"
   return s.zfill(4)
def build_layer_map(f):
   """ Map assigned item id -> layer name.In your IFC, the layer is assigned to IfcShapeRepresentation (not to the brep item)."""
   layer_map = {}
   # Most relevant in your file
   for layer in f.by_type("IfcPresentationLayerWithStyle"):
       name = getattr(layer, "Name", None)
       assigned = getattr(layer, "AssignedItems", None) or []
       for it in assigned:
           try:
               layer_map[it.id()] = name
           except Exception:
               pass
   # Safety: handle IfcPresentationLayerAssignment too (some exports use it)
   for layer in f.by_type("IfcPresentationLayerAssignment"):
       name = getattr(layer, "Name", None)
       assigned = getattr(layer, "AssignedItems", None) or []
       for it in assigned:
           try:
               layer_map[it.id()] = name
           except Exception:
               pass
   return layer_map
def get_layer_name(product, layer_map):
   rep = getattr(product, "Representation", None)
   if not rep:
       return None
   reps = getattr(rep, "Representations", None) or []
   for shape_rep in reps:
       # 1) Most important: layer assigned to the shape representation
       try:
           nm = layer_map.get(shape_rep.id())
           if nm:
               return nm
       except Exception:
           pass
       # 2) Fallback: layer assigned to items
       items = getattr(shape_rep, "Items", None) or []
       for item in items:
           try:
               nm = layer_map.get(item.id())
               if nm:
                   return nm
           except Exception:
               pass
   return None
def get_or_create_site(f, name="Site_01"):
   sites = f.by_type("IfcSite")
   if sites:
       return sites[0]
   site = api("root.create_entity", f, ifc_class="IfcSite", name=name)
   proj = f.by_type("IfcProject")[0]
   aggregate_assign(f, proj, [site])
   return site
def get_or_create_road(f, site, name="Road_001"):
   roads = f.by_type("IfcRoad")
   if roads:
       road = roads[0]
       try:
           aggregate_assign(f, site, [road])
       except Exception:
           pass
       return road
   road = api("root.create_entity", f, ifc_class="IfcRoad", name=name)
   aggregate_assign(f, site, [road])
   return road
def get_or_create_roadpart(f, road, ch_from, ch_to):
   nm = f"RP_{fmt_ch(ch_from)}_{fmt_ch(ch_to)}"
   for rp in f.by_type("IfcRoadPart"):
       if getattr(rp, "Name", None) == nm:
           return rp
   rp = api("root.create_entity", f, ifc_class="IfcRoadPart", name=nm)
   aggregate_assign(f, road, [rp])
   pset = api("pset.add_pset", f, product=rp, name="Pset_RoadPartIdentity")
   api("pset.edit_pset", f, pset=pset, properties={
       "ChainageFrom_m": float(ch_from),
       "ChainageTo_m": float(ch_to),
       "ChainageMid_m": float((ch_from + ch_to)/2.0),
   })
   return rp
def ensure_zone_pset(f, product, zone_type, ch_from, ch_to, zone_id):
   pset = api("pset.add_pset", f, product=product, name="Pset_EarthworkZone")
   api("pset.edit_pset", f, pset=pset, properties={
       "ZoneId": zone_id,
       "ZoneType": zone_type,  # CUT/FILL
       "ChainageFrom_m": float(ch_from),
       "ChainageTo_m": float(ch_to),
       "ChainageMid_m": float((ch_from + ch_to)/2.0),
   })
def upgrade_zone_class(f, product, zone_type):
   # Try real classes first; if not supported, fallback to GeographicElement + ObjectType tag
   target = "IfcEarthworksCut" if zone_type == "CUT" else "IfcEarthworksFill"
   try:
       return reassign_class(f, product, target)
   except Exception:
       ge = reassign_class(f, product, "IfcGeographicElement")
       try:
           ge.ObjectType = target
       except Exception:
           pass
       return ge
def assign_zone_to_roadpart(f, zone, roadpart):
   # If RoadPart supports spatial containment, do it. If not, fall back to aggregation.
   try:
       spatial_assign(f, roadpart, [zone])
   except Exception:
       try:
           aggregate_assign(f, roadpart, [zone])
       except Exception:
           pass
# -----------------------------
# MAIN
# -----------------------------
f = get_ifc_file()
layer_map = build_layer_map(f)
# quick debug: show some layer names found
print(f"Layer map entries found: {len(layer_map)}")
site = get_or_create_site(f, "Site_01")
road = get_or_create_road(f, site, "Road_001")
candidates = f.by_type("IfcBuildingElementProxy")
print(f"Candidate proxies: {len(candidates)}")
roadparts = {}
processed, skipped = 0, 0
for prod in candidates:
   layer = get_layer_name(prod, layer_map)
   if not layer:
       skipped += 1
       continue
   m = ZONE_RE.match(layer.strip())
   if not m:
       skipped += 1
       continue
   zone_type = m.group(1)  # CUT/FILL
   ch_from = float(m.group(2))
   ch_to   = float(m.group(3))
   zone_id = layer.strip()
   key = (ch_from, ch_to)
   rp = roadparts.get(key)
   if not rp:
       rp = get_or_create_roadpart(f, road, ch_from, ch_to)
       roadparts[key] = rp
   new_prod = upgrade_zone_class(f, prod, zone_type)
   try:
       new_prod.Name = zone_id
   except Exception:
       pass
   ensure_zone_pset(f, new_prod, zone_type, ch_from, ch_to, zone_id)
   assign_zone_to_roadpart(f, new_prod, rp)
   processed += 1
print(f"Processed zones: {processed} | Skipped: {skipped}")
print("Done. Now SAVE/EXPORT from Bonsai to persist changes.")
