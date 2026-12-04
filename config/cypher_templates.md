# Cypher queries

Source: `src/ekgmas/agents/m1_system.py`. The queries match the graph produced by `ifc_to_graph/ifc_to_neo4j.py`, in which every IFC value is a node that keeps its wrapped value: `(:IfcPropertySingleValue)-[:NominalValue]->(:IfcReal {wrappedValue: ...})`. Before the first query, the system checks that the graph has NominalValue relationships and stops if it has none.

Property sets used: Pset_EarthworkEmissionFactors, Pset_EarthworkTransportTask, Pset_EarthworkHaulerParameters, Pset_EarthworkCompactionTaskInputs, Pset_EarthworkCompactorParameters, Pset_EarthworkExcavationTaskInputs, Pset_EarthworkExcavatorParameters, Pset_EarthworkExcavationModeModel.

## Emission factor

```cypher
MATCH (proj:IfcProject)
MATCH (proj)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
      (ps:IfcPropertySet {Name:'Pset_EarthworkEmissionFactors'})
MATCH (ps)-[:HasProperties]->(:IfcPropertySingleValue {Name:'DieselEF_kgCO2_per_L'})-[:NominalValue]->(vEF)
RETURN vEF.wrappedValue AS EF
LIMIT 1
```

## Transport stage

```cypher
MATCH (rp:IfcRoadPart)-[:RelatedObjects]-(:IfcRelAssignsToProcess)-[:RelatingProcess]-(t:IfcTask)
WHERE t.Name CONTAINS 'TT_INTERNAL_' OR t.Name CONTAINS 'TT_BORROW_'

MATCH (t)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
      (psT:IfcPropertySet {Name:'Pset_EarthworkTransportTask'})
MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {Name:'TransportVolume_Loose_m3'})-[:NominalValue]->(vVol)

OPTIONAL MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {Name:'TransportVolume_Bank_m3'})-[:NominalValue]->(vBank)
OPTIONAL MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {Name:'BorrowPitRoundTripDistance_m'})-[:NominalValue]->(vBOR)
OPTIONAL MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {Name:'InternalRoundTripDistance_m'})-[:NominalValue]->(vINT)
OPTIONAL MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {Name:'IsActive'})-[:NominalValue]->(vActive)

MATCH (t)-[:RelatedObjects]-(:IfcRelAssignsToResource)-[:RelatingResource]-(r:IfcConstructionEquipmentResource)
MATCH (r)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
      (psR:IfcPropertySet {Name:'Pset_EarthworkHaulerParameters'})
MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {Name:'CarryingCapacity_m3'})-[:NominalValue]->(vCap)
MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {Name:'FuelConsumptionRate_L_per_h'})-[:NominalValue]->(vFR)
MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {Name:'LoadFactorEmpty'})-[:NominalValue]->(vLFe)
MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {Name:'LoadFactorLoaded'})-[:NominalValue]->(vLFl)
MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {Name:'SpeedEmpty_mps'})-[:NominalValue]->(vSe)
MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {Name:'SpeedLoaded_mps'})-[:NominalValue]->(vSl)

RETURN DISTINCT
       rp.Name AS RoadPart,
       t.Name AS TaskName,
       CASE WHEN t.Name CONTAINS 'TT_BORROW_' THEN 'Borrow' ELSE 'Internal' END AS TaskType,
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
```

## Compaction stage

```cypher
MATCH (rp:IfcRoadPart)-[:RelatedObjects]-(:IfcRelAssignsToProcess)-[:RelatingProcess]-(t:IfcTask)
WHERE t.Name CONTAINS 'COMPACT_'

MATCH (t)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
      (psT:IfcPropertySet {Name:'Pset_EarthworkCompactionTaskInputs'})
MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {Name:'TreatedVolume_m3'})-[:NominalValue]->(vV)
MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {Name:'Passes_N'})-[:NominalValue]->(vN)
MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {Name:'LoadFactor_fixed'})-[:NominalValue]->(vLF)
OPTIONAL MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {Name:'IsActive'})-[:NominalValue]->(vActive)

MATCH (t)-[:RelatedObjects]-(:IfcRelAssignsToResource)-[:RelatingResource]-(r:IfcConstructionEquipmentResource)
MATCH (r)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
      (psR:IfcPropertySet {Name:'Pset_EarthworkCompactorParameters'})
MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {Name:'CompactedWidth_m'})-[:NominalValue]->(vW)
MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {Name:'Speed_kmh'})-[:NominalValue]->(vS)
MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {Name:'CompactedThickness_mm'})-[:NominalValue]->(vT)
MATCH (psR)-[:HasProperties]->(:IfcPropertySingleValue {Name:'FuelConsumptionRate_L_per_h'})-[:NominalValue]->(vFR)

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
```

## Excavation stage

```cypher
MATCH (rp:IfcRoadPart)-[:RelatedObjects]-(:IfcRelAssignsToProcess)-[:RelatingProcess]-(t:IfcTask)
WHERE t.Name CONTAINS 'EXC_'

MATCH (t)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
      (psT:IfcPropertySet {Name:'Pset_EarthworkExcavationTaskInputs'})
MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {Name:'TargetCutVolume_Bank_m3'})-[:NominalValue]->(vV)
MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {Name:'LoadFactor_fixed'})-[:NominalValue]->(vLF)
OPTIONAL MATCH (psT)-[:HasProperties]->(:IfcPropertySingleValue {Name:'IsActive'})-[:NominalValue]->(vActive)

MATCH (t)-[:RelatedObjects]-(:IfcRelAssignsToResource)-[:RelatingResource]-(r:IfcConstructionEquipmentResource)
MATCH (r)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
      (psP:IfcPropertySet {Name:'Pset_EarthworkExcavatorParameters'})
MATCH (psP)-[:HasProperties]->(:IfcPropertySingleValue {Name:'BucketCapacity_m3'})-[:NominalValue]->(vBucket)
MATCH (psP)-[:HasProperties]->(:IfcPropertySingleValue {Name:'CycleTime_min'})-[:NominalValue]->(vCycle)
MATCH (psP)-[:HasProperties]->(:IfcPropertySingleValue {Name:'FuelConsumptionRate_L_per_h'})-[:NominalValue]->(vFR)

MATCH (r)-[:IsDefinedBy]-(:IfcRelDefinesByProperties)-[:RelatingPropertyDefinition]-
      (psM:IfcPropertySet {Name:'Pset_EarthworkExcavationModeModel'})
MATCH (psM)-[:HasProperties]->(:IfcPropertySingleValue {Name:'ModeTime_Idle_pct'})-[:NominalValue]->(vTI)
MATCH (psM)-[:HasProperties]->(:IfcPropertySingleValue {Name:'ModeTime_Move_pct'})-[:NominalValue]->(vTM)
MATCH (psM)-[:HasProperties]->(:IfcPropertySingleValue {Name:'ModeTime_Work_pct'})-[:NominalValue]->(vTW)
MATCH (psM)-[:HasProperties]->(:IfcPropertySingleValue {Name:'ModePower_Idle_pct'})-[:NominalValue]->(vPI)
MATCH (psM)-[:HasProperties]->(:IfcPropertySingleValue {Name:'ModePower_Move_pct'})-[:NominalValue]->(vPM)
MATCH (psM)-[:HasProperties]->(:IfcPropertySingleValue {Name:'ModePower_Work_pct'})-[:NominalValue]->(vPW)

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
```

## Graph checks

NominalValue check before the first query (the system stops if the count is 0):

```cypher
MATCH ()-[r:NominalValue]->() RETURN count(r) AS n
```

Required property values (tool `validate_graph_readiness`):

```cypher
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
```
