# ============================================================
# IFC4X3 / IFC2X3 TO NEO4J CONVERTER
# Local VS Code version
#
# Main requirement:
# Preserve IFC wrapped values as graph nodes:
#
# (:IfcPropertySingleValue)-[:NominalValue]->(:IfcReal {wrappedValue: ...})
#
# This is required for EKG-MAS calculation.
# ============================================================

import os
import re
import getpass
from uuid import uuid4
from typing import Any, List

import pandas as pd
import ifcopenshell
import ifcopenshell.ifcopenshell_wrapper as wrapper
from neo4j import GraphDatabase
from tqdm import tqdm


# ============================================================
# 1. CONFIGURATION
# ============================================================

import getpass

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

IFC_FILE_PATH = os.path.join(
    SCRIPT_DIR, "..", "data", "ifc", "Final_Enriched_IFC_Evaluation.ifc"
)
from dotenv import load_dotenv
load_dotenv()
NEO4J_URI = os.getenv("NEO4J_URI", "bolt://localhost:7687")
NEO4J_USER = os.getenv("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = os.environ["NEO4J_PASS"]
CLEAR_DATABASE_BEFORE_IMPORT = True
BATCH_SIZE = 250

SKIP_OWNER_HISTORY = True
INCLUDE_INVERSE_RELATIONSHIPS = True


# ============================================================
# 2. BASIC HELPERS
# ============================================================

def safe_cypher_identifier(name: str) -> str:
    """
    Sanitise labels and relationship types for Cypher.
    """
    name = str(name or "").strip()
    name = re.sub(r"[^A-Za-z0-9_]", "_", name)

    if not name:
        name = "UNKNOWN"

    if name[0].isdigit():
        name = "_" + name

    return name


def neo4j_safe_value(v: Any) -> Any:
    """
    Convert IfcOpenShell values into Neo4j-safe primitive properties.
    """
    if v is None:
        return None

    if isinstance(v, (int, float, str, bool)):
        return v

    if hasattr(v, "wrappedValue"):
        return neo4j_safe_value(v.wrappedValue)

    if isinstance(v, (list, tuple)):
        out = [neo4j_safe_value(x) for x in v]
        out = [x for x in out if x is not None]

        if all(isinstance(x, (int, float, str, bool)) for x in out):
            return out

        return str(out)

    return str(v)


def get_step_id(entity: Any) -> int:
    if not hasattr(entity, "id"):
        return 0

    try:
        return entity.id()
    except Exception:
        return 0


def get_ifc_type(entity: Any) -> str:
    try:
        return entity.is_a()
    except Exception:
        return type(entity).__name__


def is_typed_literal_entity(v: Any) -> bool:
    """
    Detect typed IFC literals such as:
    IfcReal, IfcLabel, IfcBoolean, IfcInteger.

    In IfcOpenShell, these usually have wrappedValue and id() == 0.
    """
    if v is None:
        return False

    if not hasattr(v, "wrappedValue"):
        return False

    return get_step_id(v) == 0


def make_literal_node_id(parent_entity: Any, rel_name: str, value_obj: Any, index: int = 0) -> str:
    parent_id = get_step_id(parent_entity)

    if parent_id and parent_id > 0:
        base = str(parent_id)
    else:
        base = str(uuid4())

    value_type = get_ifc_type(value_obj)

    return f"VALUE::{base}::{rel_name}::{index}::{value_type}"


def remove_none_properties(props: dict) -> dict:
    return {k: v for k, v in props.items() if v is not None}


# ============================================================
# 3. LOAD IFC
# ============================================================

if not os.path.exists(IFC_FILE_PATH):
    raise FileNotFoundError(f"IFC file not found: {IFC_FILE_PATH}")

ifc_file = ifcopenshell.open(IFC_FILE_PATH)

print("IFC loaded:", IFC_FILE_PATH)
print("IFC schema:", ifc_file.schema)
print("IFC instance count:", len(list(ifc_file)))

schema = wrapper.schema_by_name(ifc_file.schema)

ALL_IFC_TYPES = [
    decl.name()
    for decl in schema.declarations()
    if isinstance(decl, wrapper.entity)
]

print("Schema entity labels loaded:", len(ALL_IFC_TYPES))


# ============================================================
# 4. NEO4J CONNECTION
# ============================================================

driver = GraphDatabase.driver(
    NEO4J_URI,
    auth=(NEO4J_USER, NEO4J_PASSWORD),
)

with driver.session() as session:
    result = session.run("RETURN 1 AS ok").single()
    print("Neo4j connection test:", result["ok"])


# ============================================================
# 5. DATABASE SETUP
# ============================================================

def setup_database() -> None:
    with driver.session() as session:
        if CLEAR_DATABASE_BEFORE_IMPORT:
            print("Clearing existing Neo4j database...")
            session.run("MATCH (n) DETACH DELETE n")
            print("Database cleared.")

        statements = [
            "CREATE CONSTRAINT ifc_id_unique IF NOT EXISTS FOR (n:IFC) REQUIRE n.ifc_id IS UNIQUE",
            "CREATE INDEX ifc_type_index IF NOT EXISTS FOR (n:IFC) ON (n.type)",
            "CREATE INDEX ifc_name_index IF NOT EXISTS FOR (n:IFC) ON (n.Name)",
            "CREATE INDEX ifc_global_id_index IF NOT EXISTS FOR (n:IFC) ON (n.global_id)",
            "CREATE INDEX ifc_value_index IF NOT EXISTS FOR (n:IFCValue) ON (n.wrappedValue)",
        ]

        for stmt in statements:
            try:
                session.run(stmt)
            except Exception as e:
                print("Index/constraint skipped:", stmt)
                print("Reason:", e)


setup_database()


# ============================================================
# 6. NODE PROPERTY CREATION
# ============================================================

def hierarchy_labels_for_entity(ifc_entity: Any) -> List[str]:
    labels = ["IFC", get_ifc_type(ifc_entity)]

    for label in ALL_IFC_TYPES:
        try:
            if ifc_entity.is_a(label):
                labels.append(label)
        except Exception:
            pass

    # Remove duplicates while preserving order
    return list(dict.fromkeys(labels))


def create_entity_properties(ifc_entity: Any) -> dict:
    step_id = get_step_id(ifc_entity)

    props = {
        "ifc_id": step_id if step_id and step_id > 0 else str(uuid4()),
        "id": step_id if step_id and step_id > 0 else None,
        "type": get_ifc_type(ifc_entity),
    }

    if hasattr(ifc_entity, "GlobalId"):
        props["global_id"] = getattr(ifc_entity, "GlobalId", None)

    if hasattr(ifc_entity, "Name"):
        props["Name"] = getattr(ifc_entity, "Name", None)

    skip_types = {
        "ENTITY INSTANCE",
        "AGGREGATE OF ENTITY INSTANCE",
    }

    try:
        for i in range(ifc_entity.__len__()):
            arg_type = ifc_entity.wrapped_data.get_argument_type(i)

            if arg_type in skip_types:
                continue

            arg_name = ifc_entity.wrapped_data.get_argument_name(i)
            raw_value = ifc_entity.wrapped_data.get_argument(i)
            props[arg_name] = neo4j_safe_value(raw_value)

    except Exception:
        pass

    # Convenience properties on IfcPropertySingleValue
    # The real graph path is still preserved as:
    # p -[:NominalValue]-> v
    try:
        if ifc_entity.is_a("IfcPropertySingleValue"):
            nominal = getattr(ifc_entity, "NominalValue", None)
            value = neo4j_safe_value(nominal)

            props["value_str"] = None if value is None else str(value)
            props["wrappedValue"] = float(value) if isinstance(value, (int, float)) else None
            props["value_ifc_type"] = nominal.is_a() if nominal is not None and hasattr(nominal, "is_a") else None

    except Exception:
        pass

    return remove_none_properties(props)


def create_literal_properties(parent_entity: Any, rel_name: str, value_obj: Any, index: int = 0) -> dict:
    value_type = get_ifc_type(value_obj)
    wrapped_value = neo4j_safe_value(value_obj)

    props = {
        "ifc_id": make_literal_node_id(parent_entity, rel_name, value_obj, index),
        "type": value_type,
        "wrappedValue": wrapped_value,
        "value_str": None if wrapped_value is None else str(wrapped_value),
        "source_attribute": rel_name,
        "parent_step_id": get_step_id(parent_entity),
    }

    return remove_none_properties(props)


# ============================================================
# 7. CYPHER MERGE HELPERS
# ============================================================

def merge_node(tx, labels: List[str], props: dict) -> None:
    labels = [safe_cypher_identifier(label) for label in labels]
    labels = list(dict.fromkeys(labels))

    label_clause = "".join([f":`{label}`" for label in labels])

    query = f"""
    MERGE (n:IFC {{ifc_id: $ifc_id}})
    SET n += $props
    SET n{label_clause}
    """

    tx.run(
        query,
        ifc_id=props["ifc_id"],
        props=props,
    )


def merge_relationship(tx, source_ifc_id: Any, rel_name: str, target_ifc_id: Any) -> None:
    rel_type = safe_cypher_identifier(rel_name)

    query = f"""
    MATCH (a:IFC {{ifc_id: $source_ifc_id}})
    MATCH (b:IFC {{ifc_id: $target_ifc_id}})
    MERGE (a)-[r:`{rel_type}`]->(b)
    """

    tx.run(
        query,
        source_ifc_id=source_ifc_id,
        target_ifc_id=target_ifc_id,
    )


def should_skip_reference(parent_entity: Any, sub_entity: Any) -> bool:
    if not SKIP_OWNER_HISTORY:
        return False

    try:
        if sub_entity.is_a("IfcOwnerHistory") and not parent_entity.is_a("IfcProject"):
            return True
    except Exception:
        pass

    return False


# ============================================================
# 8. ENTITY CONVERSION
# ============================================================

def create_entity_node(tx, ifc_entity: Any) -> dict:
    props = create_entity_properties(ifc_entity)
    labels = hierarchy_labels_for_entity(ifc_entity)

    merge_node(tx, labels, props)

    return props


def create_literal_node(tx, parent_entity: Any, rel_name: str, value_obj: Any, index: int = 0) -> dict:
    props = create_literal_properties(parent_entity, rel_name, value_obj, index)
    value_type = props["type"]

    labels = ["IFC", "IFCValue", value_type]

    merge_node(tx, labels, props)

    return props


def create_subgraph_for_entity(tx, ifc_entity: Any) -> None:
    source_props = create_entity_node(tx, ifc_entity)
    source_id = source_props["ifc_id"]

    try:
        attr_count = ifc_entity.__len__()
    except Exception:
        attr_count = 0

    for i in range(attr_count):
        try:
            value = ifc_entity[i]
        except Exception:
            continue

        if value is None:
            continue

        rel_name = ifc_entity.wrapped_data.get_argument_name(i)
        arg_type = ifc_entity.wrapped_data.get_argument_type(i)

        # ----------------------------------------------------
        # ENTITY INSTANCE
        # ----------------------------------------------------
        if arg_type == "ENTITY INSTANCE":
            sub = value

            if is_typed_literal_entity(sub):
                literal_props = create_literal_node(
                    tx,
                    parent_entity=ifc_entity,
                    rel_name=rel_name,
                    value_obj=sub,
                    index=0,
                )

                merge_relationship(tx, source_id, rel_name, literal_props["ifc_id"])
                continue

            if should_skip_reference(ifc_entity, sub):
                continue

            target_props = create_entity_node(tx, sub)
            merge_relationship(tx, source_id, rel_name, target_props["ifc_id"])

        # ----------------------------------------------------
        # AGGREGATE OF ENTITY INSTANCE
        # ----------------------------------------------------
        elif arg_type == "AGGREGATE OF ENTITY INSTANCE":
            try:
                iterable = list(value)
            except Exception:
                iterable = []

            for idx, sub in enumerate(iterable):
                if sub is None:
                    continue

                if is_typed_literal_entity(sub):
                    literal_props = create_literal_node(
                        tx,
                        parent_entity=ifc_entity,
                        rel_name=rel_name,
                        value_obj=sub,
                        index=idx,
                    )

                    merge_relationship(tx, source_id, rel_name, literal_props["ifc_id"])
                    continue

                if should_skip_reference(ifc_entity, sub):
                    continue

                target_props = create_entity_node(tx, sub)
                merge_relationship(tx, source_id, rel_name, target_props["ifc_id"])

    # --------------------------------------------------------
    # INVERSE RELATIONSHIPS
    # --------------------------------------------------------
    if INCLUDE_INVERSE_RELATIONSHIPS:
        try:
            inverse_names = ifc_entity.wrapped_data.get_inverse_attribute_names()

            for inv_rel_name in inverse_names:
                inverse_values = ifc_entity.wrapped_data.get_inverse(inv_rel_name)

                if not inverse_values:
                    continue

                for wrapped_rel_entity in inverse_values:
                    try:
                        rel_entity = ifc_file.by_id(wrapped_rel_entity.id())
                    except Exception:
                        continue

                    if rel_entity is None:
                        continue

                    target_props = create_entity_node(tx, rel_entity)
                    merge_relationship(tx, source_id, inv_rel_name, target_props["ifc_id"])

        except Exception:
            pass


# ============================================================
# 9. FULL IFC TO GRAPH CONVERSION
# ============================================================

def convert_ifc_to_neo4j() -> None:
    all_entities = list(ifc_file)

    print("\nStarting IFC to Neo4j conversion...")
    print("Entities to convert:", len(all_entities))

    with driver.session() as session:
        tx = session.begin_transaction()
        count = 0

        for entity in tqdm(all_entities, desc="IFC → Neo4j"):
            create_subgraph_for_entity(tx, entity)
            count += 1

            if count % BATCH_SIZE == 0:
                tx.commit()
                tx = session.begin_transaction()

        tx.commit()

    print(f"\nConversion complete. Converted {count} IFC instances.")


convert_ifc_to_neo4j()


# ============================================================
# 10. GRAPH SUMMARY
# ============================================================

def run_query(query: str, **params):
    with driver.session() as session:
        return [record.data() for record in session.run(query, **params)]


summary = run_query(
    """
    MATCH (n:IFC)
    RETURN n.type AS type, count(n) AS count
    ORDER BY count DESC
    LIMIT 30
    """
)

print("\nTop graph node types:")
for row in summary:
    print(row)

graph_counts = run_query(
    """
    MATCH (n:IFC)
    WITH count(n) AS node_count
    MATCH ()-[r]->()
    RETURN node_count, count(r) AS relationship_count
    """
)[0]

print("\nGraph summary:")
print("IFC nodes:", graph_counts["node_count"])
print("Relationships:", graph_counts["relationship_count"])


# ============================================================
# 11. WRAPPED VALUE VALIDATION
# ============================================================

VALIDATION_PROPERTIES = [
    "CutVolume_Bank_m3",
    "TargetCutVolume_Bank_m3",
    "TransportVolume_Bank_m3",
    "TransportVolume_Loose_m3",
    "BorrowPitDistance_m",
    "BorrowPitRoundTripDistance_m",
    "SwellFactor_LoosePerBank",
    "BucketCapacity_m3",
    "CycleTime_min",
    "FuelConsumptionRate_L_per_h",
    "CarryingCapacity_m3",
    "SpeedLoaded_mps",
    "SpeedEmpty_mps",
    "LoadFactorLoaded",
    "LoadFactorEmpty",
    "LoadFactor_fixed",
    "ModeTime_Idle_pct",
    "ModeTime_Move_pct",
    "ModeTime_Work_pct",
    "ModePower_Idle_pct",
    "ModePower_Move_pct",
    "ModePower_Work_pct",
    "DieselEF_kgCO2_per_L",
    "IsActive",
]

validation_rows = run_query(
    """
    MATCH (p:IfcPropertySingleValue)-[:NominalValue]->(v:IFCValue)
    WHERE p.Name IN $properties
    RETURN
      p.Name AS property,
      count(v.wrappedValue) AS values_found,
      collect(v.wrappedValue)[0..5] AS sample_values,
      collect(v.type)[0..5] AS value_types
    ORDER BY property
    """,
    properties=VALIDATION_PROPERTIES,
)

validation_df = pd.DataFrame(validation_rows)

print("\nWrapped-value validation:")
print(validation_df.to_string(index=False))


# ============================================================
# 12. STRICT VALIDATION
# ============================================================

found_properties = set(row["property"] for row in validation_rows)
expected_properties = set(VALIDATION_PROPERTIES)

missing_properties = sorted(expected_properties - found_properties)

zero_value_properties = [
    row["property"]
    for row in validation_rows
    if row["values_found"] == 0
]

if missing_properties or zero_value_properties:
    print("\nVALIDATION FAILED")

    if missing_properties:
        print("Missing properties:")
        for prop in missing_properties:
            print("-", prop)

    if zero_value_properties:
        print("Properties with zero wrapped values:")
        for prop in zero_value_properties:
            print("-", prop)

    raise RuntimeError("Wrapped-value validation failed.")

print("\nWrapped-value validation passed.")
print("All required properties have NominalValue nodes with wrappedValue.")


# ============================================================
# 13. TASK / RESOURCE VALIDATION
# ============================================================

task_counts = run_query(
    """
    MATCH (t:IfcTask)
    RETURN
      count(t) AS total_tasks,
      count(CASE WHEN t.Name STARTS WITH 'EXC_' THEN 1 END) AS excavation_tasks,
      count(CASE WHEN t.Name STARTS WITH 'TT_' THEN 1 END) AS transport_tasks
    """
)[0]

resource_counts = run_query(
    """
    MATCH (r:IfcConstructionEquipmentResource)
    RETURN
      count(r) AS equipment_resources,
      collect(r.Name) AS resource_names
    """
)[0]

process_assignment_count = run_query(
    """
    MATCH (rel:IfcRelAssignsToProcess)-[:RelatingProcess]->(t:IfcTask)
    RETURN count(*) AS count
    """
)[0]["count"]

resource_assignment_count = run_query(
    """
    MATCH (rel:IfcRelAssignsToResource)-[:RelatedObjects]->(t:IfcTask)
    MATCH (rel)-[:RelatingResource]->(r:IfcConstructionEquipmentResource)
    RETURN count(*) AS count
    """
)[0]["count"]

print("\nTask validation:")
print(task_counts)

print("\nResource validation:")
print(resource_counts)

print("\nIfcRelAssignsToProcess task assignments:", process_assignment_count)
print("IfcRelAssignsToResource task-resource assignments:", resource_assignment_count)


# ============================================================
# 14. SAMPLE PROPERTY PATH CHECKS
# ============================================================

sample_excavation_paths = run_query(
    """
    MATCH (rel:IfcRelDefinesByProperties)-[:RelatedObjects]->(t:IfcTask)
    MATCH (rel)-[:RelatingPropertyDefinition]->(:IfcPropertySet)-[:HasProperties]->(p:IfcPropertySingleValue)
    MATCH (p)-[:NominalValue]->(v:IFCValue)
    WHERE t.Name STARTS WITH 'EXC_'
      AND p.Name = 'TargetCutVolume_Bank_m3'
    RETURN
      t.Name AS task,
      p.Name AS property,
      v.wrappedValue AS value,
      v.type AS value_type
    LIMIT 10
    """
)

print("\nSample excavation task property paths:")
for row in sample_excavation_paths:
    print(row)


sample_transport_paths = run_query(
    """
    MATCH (rel:IfcRelDefinesByProperties)-[:RelatedObjects]->(t:IfcTask)
    MATCH (rel)-[:RelatingPropertyDefinition]->(:IfcPropertySet)-[:HasProperties]->(p:IfcPropertySingleValue)
    MATCH (p)-[:NominalValue]->(v:IFCValue)
    WHERE t.Name STARTS WITH 'TT_'
      AND p.Name IN ['TransportVolume_Loose_m3', 'BorrowPitRoundTripDistance_m']
    RETURN
      t.Name AS task,
      p.Name AS property,
      v.wrappedValue AS value,
      v.type AS value_type
    LIMIT 10
    """
)

print("\nSample transport task property paths:")
for row in sample_transport_paths:
    print(row)


print("\nIFC-to-Neo4j conversion completed successfully.")

driver.close()