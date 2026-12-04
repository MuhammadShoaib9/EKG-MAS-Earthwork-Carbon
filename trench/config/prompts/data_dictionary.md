Structure of the IFC4X3 model
- IfcProject SA_01 > IfcSite Site_01 > IfcRoad Road_001 > 8 IfcRoadPart. Road part names are RP_<start chainage>_<end chainage> in metres (the last one is RP_0350_0395p24, chainage 350 to 395.24).
- Each road part contains (spatial containment) one IfcEarthworksCut and/or one IfcEarthworksFill solid. Some road parts have only a fill.
- IfcTask entities hold the work. The task name starts with a prefix and ends with the road part name:
  TT_INTERNAL_<road part> and TT_BORROW_<road part> = transport tasks (soil moved inside the site, or brought from the borrow pit);
  EXC_<road part> = excavation task;
  COMPACT_CUT_<road part> and COMPACT_FILL_<road part> = compaction tasks (compaction of cut material, or of fill).
- IfcRelAssignsToProcess links each task to its road part. IfcRelAssignsToResource links an equipment resource to the task that uses it.
- IfcConstructionEquipmentResource entities are the machines: HAULER_* (haulers), EXCAVATOR_Medium, ROLLER_* (compactors).

Where the values are stored (property sets, Pset)
- Road part: Pset_RoadPartIdentity (chainage), Pset_EarthworkZone (zone id, chainage), Pset_EarthworkZoneQuantities (CutVolume_Bank_m3, FillVolume_Compacted_m3, FillVolume_BankRequired_m3, ShrinkFactor_CompactedPerBank, SwellFactor_LoosePerBank).
- Transport task: Pset_EarthworkTransportTask (TransportType, AssignedHauler, InternalOneWayDistance_m, InternalRoundTripDistance_m, BorrowPitDistance_m, BorrowPitRoundTripDistance_m, TransportVolume_Bank_m3, TransportVolume_Loose_m3, IsActive, and others).
- Excavation task: Pset_EarthworkExcavationTaskInputs (TargetCutVolume_Bank_m3, LoadFactor_fixed, EquipmentRef, DailySchedule_min, BreakPerHour_min, IsActive, and others).
- Compaction task: Pset_EarthworkCompactionTaskInputs (CompactionType, AssignedCompactor, Passes_N, TreatedVolume_m3, LoadFactor_fixed, RoadFormationWidth_m, TreatmentThickness_m, IsActive, and others).
- Hauler resource: Pset_EarthworkHaulerParameters (CarryingCapacity_m3, FuelConsumptionRate_L_per_h, LoadFactorLoaded, LoadFactorEmpty, SpeedLoaded_mps, SpeedEmpty_mps).
- Excavator resource: Pset_EarthworkExcavatorParameters (BucketCapacity_m3, CycleTime_min, FuelConsumptionRate_L_per_h, and others). The excavator also carries Pset_EarthworkExcavationModeModel (ModeTime_Idle/Move/Work_pct, ModePower_Idle/Move/Work_pct).
- Compactor resource: Pset_EarthworkCompactorParameters (CompactedWidth_m, CompactedThickness_mm, Speed_kmh, FuelConsumptionRate_L_per_h, Passes_N_Default, and others).
- Project level (IfcProject): Pset_EarthworkEmissionFactors (DieselEF_kgCO2_per_L), Pset_EarthworkExcavationModeModel, Pset_EarthworkLoadFactorModel.
- Pset_DataProvenance records where a value came from.

Units follow the property names: _m3 cubic metres, _m metres, _mm millimetres, _mps metres per second, _kmh kilometres per hour, _L_per_h litres of diesel per hour, _min minutes, _pct percent, _kgCO2_per_L kilograms of CO2 per litre of diesel.
A task with IsActive = False is not used in the plan.
