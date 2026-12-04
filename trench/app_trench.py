# app_trench.py
# Compact conversational UI for Earthwork Operational Carbon Multi Agent System (trench demonstration copy)
# Same app as the main project; only change: model list starts with the pinned evaluation model gpt-4o-2024-08-06.
# Backend expected: earthwork_core.py with build_system(...) -> ask(prompt)->str

import json
import re
import traceback
import importlib
import html
from typing import Any, Dict, List, Tuple, Optional

import streamlit as st


# ============================================================
# PAGE SETUP
# ============================================================

st.set_page_config(
    page_title="Earthwork Operational Carbon MAS",
    page_icon="🌍",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .block-container {
        padding-top: 4.6rem !important;
        padding-bottom: 0.7rem !important;
        max-width: 1260px;
    }

    .app-header {
        text-align: center;
        width: 100%;
        margin: 0 auto 0.65rem auto;
        padding-top: 0.35rem;
    }

    .app-title {
        font-size: 1.70rem;
        font-weight: 800;
        color: #111827;
        margin-bottom: 0.12rem;
        line-height: 1.12;
        text-align: center;
    }

    .app-subtitle {
        font-size: 1.02rem;
        font-weight: 500;
        color: #374151;
        margin-bottom: 0.35rem;
        text-align: center;
    }

    .status-badge {
        display: inline-block;
        border-radius: 999px;
        padding: 0.17rem 0.52rem;
        font-size: 0.72rem;
        margin-bottom: 0.1rem;
    }

    .connected {
        background: #f0fdf4;
        color: #166534;
        border: 1px solid #86efac;
    }

    .not-connected {
        background: #fffbeb;
        color: #92400e;
        border: 1px solid #fde68a;
    }

    .user-row {
        display: flex;
        justify-content: flex-end;
        align-items: flex-start;
        gap: 0.45rem;
        margin: 0.22rem 0 0.20rem 0;
    }

    .user-bubble {
        max-width: 58%;
        background: #e8f1ff;
        color: #111827;
        padding: 0.42rem 0.68rem;
        border-radius: 0.95rem 0.95rem 0.20rem 0.95rem;
        font-size: 0.84rem;
        line-height: 1.32;
        border: 1px solid #d6e4ff;
    }

    .user-avatar {
        width: 1.65rem;
        height: 1.65rem;
        min-width: 1.65rem;
        border-radius: 0.42rem;
        border: 1px solid #d1d5db;
        background: #f3f4f6;
        display: flex;
        align-items: center;
        justify-content: center;
        font-size: 0.88rem;
        margin-top: 0.05rem;
    }

    div[data-testid="stChatMessage"] {
        padding: 0.12rem 0.20rem !important;
        margin-bottom: 0.15rem !important;
        border-radius: 0.85rem !important;
        background: rgba(255, 255, 255, 0.96) !important;
    }

    div[data-testid="stChatMessageContent"] p,
    div[data-testid="stChatMessageContent"] li {
        font-size: 0.84rem !important;
        line-height: 1.32 !important;
        margin-bottom: 0.16rem !important;
    }

    div[data-testid="stChatMessageContent"] table {
        font-size: 0.73rem !important;
        background: white !important;
    }

    th, td {
        padding: 0.13rem 0.28rem !important;
    }

    div[data-testid="stVerticalBlock"] > div {
        gap: 0.12rem !important;
    }

    .stChatInput {
        padding-top: 0.20rem !important;
    }

    section[data-testid="stSidebar"] .block-container {
        padding-top: 0.85rem !important;
    }

    section[data-testid="stSidebar"] label,
    section[data-testid="stSidebar"] p {
        font-size: 0.80rem !important;
    }

    div.stButton > button {
        border-radius: 0.6rem !important;
        min-height: 2rem !important;
        font-size: 0.82rem !important;
    }

    div.stButton > button[kind="primary"] {
        background: #111827 !important;
        border-color: #111827 !important;
        color: white !important;
    }

    .footer-note {
        font-size: 0.70rem;
        color: #6b7280;
        margin-top: 0.15rem;
        text-align: center;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# ============================================================
# SESSION STATE
# ============================================================

DEFAULTS = {
    "ask_fn": None,
    "connected": False,
    "connect_message": "Not connected.",
    "last_error": "",
    "messages": [],
}

for key, value in DEFAULTS.items():
    if key not in st.session_state:
        st.session_state[key] = value


# ============================================================
# FORMAT HELPERS
# ============================================================

def num(x: Any, decimals: int = 2) -> str:
    try:
        return f"{float(x):,.{decimals}f}"
    except Exception:
        return str(x)


def pct(x: Any) -> str:
    try:
        return f"{float(x):.1f}%"
    except Exception:
        return str(x)


def simple_table(
    rows: List[Dict[str, Any]],
    columns: List[Tuple[str, str]],
    max_rows: Optional[int] = None,
) -> str:
    if not rows:
        return ""

    rows = rows[:max_rows] if max_rows else rows

    header = "| " + " | ".join(label for _, label in columns) + " |"
    sep = "|" + "|".join(["---" if i == 0 else "---:" for i, _ in enumerate(columns)]) + "|"

    body = []
    for row in rows:
        cells = []
        for key, _ in columns:
            val = row.get(key, "")
            if isinstance(val, float):
                val = num(val)
            cells.append(str(val))
        body.append("| " + " | ".join(cells) + " |")

    return "\n".join([header, sep] + body)


def try_extract_json_objects(text: str) -> Tuple[str, List[Dict[str, Any]]]:
    if not text:
        return "", []

    decoder = json.JSONDecoder()
    objects = []
    spans = []

    i = 0
    while i < len(text):
        if text[i] != "{":
            i += 1
            continue

        try:
            obj, end = decoder.raw_decode(text[i:])
            if isinstance(obj, dict):
                objects.append(obj)
                spans.append((i, i + end))
                i = i + end
            else:
                i += 1
        except Exception:
            i += 1

    if not spans:
        return text.strip(), []

    remaining = []
    last = 0
    for start, end in spans:
        remaining.append(text[last:start])
        last = end
    remaining.append(text[last:])

    non_json = "\n".join(part.strip() for part in remaining if part.strip())
    non_json = re.sub(r"\n{3,}", "\n\n", non_json).strip()

    return non_json, objects


# ============================================================
# ANSWER FORMATTING
# ============================================================

def payload_to_compact_markdown(data: Dict[str, Any], prompt: str = "") -> str:
    if not isinstance(data, dict):
        return str(data)

    if "answer" in data and isinstance(data.get("answer"), str):
        return data["answer"]

    if "error" in data:
        return f"**Error:** {data['error']}"

    dtype = data.get("type", "")

    if dtype == "status":
        return f"**{str(data.get('status', 'status')).replace('_', ' ').title()}.** {data.get('message', '')}"

    if dtype == "project_total" or all(
        k in data for k in ["transport_CO2_kg", "compaction_CO2_kg", "excavation_CO2_kg", "total_CO2_kg"]
    ):
        low_prompt = (prompt or "").lower()

        wants_stage_breakdown = any(
            k in low_prompt
            for k in [
                "stage",
                "each stage",
                "subtotal",
                "sub-total",
                "breakdown",
                "share",
                "transport",
                "compaction",
                "excavation",
            ]
        )

        if not wants_stage_breakdown:
            return (
                f"**Overall project CO2 = {num(data['total_CO2_kg'])} kg "
                f"({num(data.get('total_CO2_tonne', data['total_CO2_kg'] / 1000), 3)} t).**\n\n"
                f"Overall fuel consumption = **{num(data.get('total_fuel_L', 0))} L**."
            )

        rows = [
            {
                "Stage": "Transport",
                "Fuel": num(data.get("transport_fuel_L", 0)),
                "CO2": num(data.get("transport_CO2_kg", 0)),
                "Share": pct(data.get("transport_share_pct", 0)),
            },
            {
                "Stage": "Compaction",
                "Fuel": num(data.get("compaction_fuel_L", 0)),
                "CO2": num(data.get("compaction_CO2_kg", 0)),
                "Share": pct(data.get("compaction_share_pct", 0)),
            },
            {
                "Stage": "Excavation",
                "Fuel": num(data.get("excavation_fuel_L", 0)),
                "CO2": num(data.get("excavation_CO2_kg", 0)),
                "Share": pct(data.get("excavation_share_pct", 0)),
            },
        ]

        table = simple_table(
            rows,
            [("Stage", "Stage"), ("Fuel", "Fuel L"), ("CO2", "CO2 kg"), ("Share", "Share")],
        )

        stage_co2 = {
            "Transport": float(data.get("transport_CO2_kg", 0) or 0),
            "Compaction": float(data.get("compaction_CO2_kg", 0) or 0),
            "Excavation": float(data.get("excavation_CO2_kg", 0) or 0),
        }
        dominant_stage = max(stage_co2, key=stage_co2.get)   # computed from the numbers (the original text was hard-coded)
        absent = data.get("stages_not_in_model") or []
        absent_note = f" Not in the model: {', '.join(absent)}." if absent else ""

        return (
            f"**Total earthwork operational CO2 is {num(data['total_CO2_kg'])} kg "
            f"({num(data.get('total_CO2_tonne', data['total_CO2_kg'] / 1000), 3)} t).**\n\n"
            f"Total fuel consumption is **{num(data.get('total_fuel_L', 0))} L**.\n\n"
            f"{table}\n\n"
            f"{dominant_stage} is the dominant stage.{absent_note}"
        )

    if dtype == "stage_comparison" or "stages_ranked" in data:
        ranked = data.get("stages_ranked", [])
        rows = [
            {
                "Stage": str(r.get("stage", "")).title(),
                "Fuel": num(r.get("Fuel_L", 0)),
                "CO2": num(r.get("CO2_kg", 0)),
                "Share": pct(r.get("share_pct", 0)),
            }
            for r in ranked
        ]

        table = simple_table(
            rows,
            [("Stage", "Stage"), ("Fuel", "Fuel L"), ("CO2", "CO2 kg"), ("Share", "Share")],
        )

        dominant = data.get("dominant_stage", ranked[0].get("stage") if ranked else "")
        return f"**{str(dominant).title()} contributes the most CO2.**\n\n{table}"

    if dtype == "task_breakdown" or "tasks" in data:
        rows = data.get("tasks", [])
        cols = [("RoadPart", "RoadPart"), ("TaskName", "Task"), ("TaskType", "Type"), ("Resource", "Resource"),
                ("Trips", "Trips"), ("Fuel_L", "Fuel L"), ("CO2_kg", "CO2 kg")]
        cols = [c for c in cols if any(c[0] in r for r in rows)]
        table = simple_table(rows, cols)
        return (
            f"**{str(data.get('stage', '')).title()} per task. Total CO2 is {num(data.get('total_CO2_kg', 0))} kg "
            f"({num(data.get('total_fuel_L', 0))} L).**\n\n{table}"
        )

    if dtype == "zone_breakdown" or "by_zone" in data:
        zrows = []
        for zone, vals in data.get("by_zone", {}).items():
            zrows.append({"RoadPart": zone, "Fuel": num(vals.get("Fuel_L", 0)), "CO2_raw": float(vals.get("CO2_kg", 0))})
        zrows = sorted(zrows, key=lambda x: x["CO2_raw"], reverse=True)
        for row in zrows:
            row["CO2"] = num(row["CO2_raw"])
        ztable = simple_table(zrows, [("RoadPart", "RoadPart"), ("Fuel", "Fuel L"), ("CO2", "CO2 kg")])
        return (
            f"**{str(data.get('stage', '')).title()} zone breakdown. "
            f"Total CO2 is {num(data.get('total_CO2_kg', 0))} kg.**\n\n{ztable}"
        )

    if dtype == "stage_total" or (
        "total_CO2_kg" in data and "total_fuel_L" in data and "stage" in data
    ):
        stage = str(data.get("stage", "selected stage")).title()
        return (
            f"**{stage} CO2 is {num(data['total_CO2_kg'])} kg "
            f"({num(data.get('total_CO2_tonne', data['total_CO2_kg'] / 1000), 3)} t).**\n\n"
            f"Fuel consumption is **{num(data.get('total_fuel_L', 0))} L**."
        )

    if dtype == "internal_vs_borrow" or all(
        k in data for k in ["internal_CO2_kg", "borrow_CO2_kg", "total_CO2_kg"]
    ):
        rows = [
            {
                "Type": "Internal",
                "Fuel": num(data.get("internal_fuel_L", 0)),
                "CO2": num(data.get("internal_CO2_kg", 0)),
                "Share": pct(data.get("internal_pct", 0)),
            },
            {
                "Type": "Borrow",
                "Fuel": num(data.get("borrow_fuel_L", 0)),
                "CO2": num(data.get("borrow_CO2_kg", 0)),
                "Share": pct(data.get("borrow_pct", 0)),
            },
        ]

        table = simple_table(
            rows,
            [("Type", "Transport"), ("Fuel", "Fuel L"), ("CO2", "CO2 kg"), ("Share", "Share")],
        )

        return f"**Total transport CO2 is {num(data['total_CO2_kg'])} kg.**\n\n{table}"

    if dtype == "cut_vs_fill" or all(
        k in data for k in ["cut_CO2_kg", "fill_CO2_kg", "total_CO2_kg"]
    ):
        rows = [
            {
                "Type": "Cut",
                "Fuel": num(data.get("cut_fuel_L", 0)),
                "CO2": num(data.get("cut_CO2_kg", 0)),
                "Share": pct(data.get("cut_pct", 0)),
            },
            {
                "Type": "Fill",
                "Fuel": num(data.get("fill_fuel_L", 0)),
                "CO2": num(data.get("fill_CO2_kg", 0)),
                "Share": pct(data.get("fill_pct", 0)),
            },
        ]

        table = simple_table(
            rows,
            [("Type", "Compaction"), ("Fuel", "Fuel L"), ("CO2", "CO2 kg"), ("Share", "Share")],
        )

        return f"**Total compaction CO2 is {num(data['total_CO2_kg'])} kg.**\n\n{table}"

    if dtype == "excavation_mode_split" or all(
        k in data for k in ["CO2_Idle_kg", "CO2_Move_kg", "CO2_Work_kg"]
    ):
        rows = [
            {"Mode": "Idle", "Fuel": num(data.get("Fuel_Idle_L", 0)), "CO2": num(data.get("CO2_Idle_kg", 0))},
            {"Mode": "Move", "Fuel": num(data.get("Fuel_Move_L", 0)), "CO2": num(data.get("CO2_Move_kg", 0))},
            {"Mode": "Work", "Fuel": num(data.get("Fuel_Work_L", 0)), "CO2": num(data.get("CO2_Work_kg", 0))},
        ]

        table = simple_table(
            rows,
            [("Mode", "Mode"), ("Fuel", "Fuel L"), ("CO2", "CO2 kg")],
        )

        return f"**Total excavation CO2 is {num(data.get('total_CO2_kg', 0))} kg.**\n\n{table}"

    if dtype == "roadpart_stage_breakdown":
        rows = data.get("rows", [])

        table = simple_table(
            rows,
            [
                ("RoadPart", "RoadPart"),
                ("TransportCO2_kg", "Transport"),
                ("CompactionCO2_kg", "Compaction"),
                ("ExcavationCO2_kg", "Excavation"),
                ("TotalCO2_kg", "Total"),
            ],
        )

        return f"**RoadPart-level CO2 contribution from all three stages.**\n\n{table}"

    if dtype == "zone_breakdown" or "by_zone" in data:
        rows = []
        for zone, vals in data.get("by_zone", {}).items():
            rows.append(
                {
                    "RoadPart": zone,
                    "Fuel": num(vals.get("Fuel_L", 0)),
                    "CO2_raw": float(vals.get("CO2_kg", 0)),
                }
            )

        rows = sorted(rows, key=lambda x: x["CO2_raw"], reverse=True)
        for row in rows:
            row["CO2"] = num(row["CO2_raw"])

        table = simple_table(
            rows,
            [("RoadPart", "RoadPart"), ("Fuel", "Fuel L"), ("CO2", "CO2 kg")],
        )

        return (
            f"**{str(data.get('stage', '')).title()} zone breakdown. "
            f"Total CO2 is {num(data.get('total_CO2_kg', 0))} kg.**\n\n{table}"
        )

    if dtype == "hotspot" or "hotspot_zone" in data:
        return (
            f"**Hotspot zone is `{data.get('hotspot_zone')}`.**\n\n"
            f"Stage: **{data.get('stage', 'total')}**. "
            f"CO2: **{num(data.get('hotspot_CO2_kg', 0))} kg**. "
            f"Fuel: **{num(data.get('hotspot_fuel_L', 0))} L**. "
            f"Share: **{pct(data.get('hotspot_share_pct', 0))}**."
            + (f"\n\nDriver: {data['driver']}." if data.get("driver") else "")
        )

    if dtype == "roadpart_rank":
        rows = data.get("rows", [])
        table = simple_table(
            rows,
            [("RoadPart", "RoadPart"), ("TotalCO2_kg", "CO2 kg"), ("Share_pct", "Share %")],
        )

        status = "do" if data.get("top_two_exceed_half") else "do not"

        return (
            f"**RoadParts ranked by total CO2.** "
            f"The top two zones emit **{num(data.get('top_two_CO2_kg', 0))} kg CO2** "
            f"(**{pct(data.get('top_two_share_pct', 0))}**) and **{status}** exceed half of the project total.\n\n"
            f"{table}"
        )

    if dtype == "lowest_vs_hotspot":
        return (
            f"**Lowest zone:** `{data.get('lowest_zone')}` = **{num(data.get('lowest_CO2_kg', 0))} kg CO2**.\n\n"
            f"**Hotspot:** `{data.get('hotspot_zone')}` = **{num(data.get('hotspot_CO2_kg', 0))} kg CO2**.\n\n"
            f"Difference = **{num(data.get('difference_CO2_kg', 0))} kg CO2**."
        )

    if dtype in {"sensitivity", "combined_sensitivity"} or all(
        k in data for k in ["base_CO2_kg", "new_CO2_kg", "delta_CO2_kg"]
    ):
        if dtype == "combined_sensitivity":
            changes = ", ".join(
                [f"{c.get('parameter')} {num(c.get('delta_pct', 0), 0)}%" for c in data.get("changes", [])]
            )
            title = f"Combined sensitivity: {changes}"
        else:
            title = f"Sensitivity: {data.get('parameter')} changed by {num(data.get('delta_pct', 0), 0)}%"

        return (
            f"**{title}.**\n\n"
            f"For the **{data.get('stage', '')}** stage, CO2 changes from "
            f"**{num(data.get('base_CO2_kg', 0))} kg** to **{num(data.get('new_CO2_kg', 0))} kg**.\n\n"
            f"Change = **{num(data.get('delta_CO2_kg', 0))} kg CO2** "
            f"(**{num(data.get('impact_pct', 0), 2)}%**). "
            f"Fuel change = **{num(data.get('delta_fuel_L', 0))} L**."
        )

    if dtype == "sensitivity_sweep" or "parameters_ranked_by_impact" in data:
        ranked = data.get("parameters_ranked_by_impact", [])
        rows = [
            {
                "Parameter": r.get("parameter"),
                "Impact": num(r.get("impact_pct", 0), 2),
                "Delta": num(r.get("delta_CO2_kg", 0)),
            }
            for r in ranked[:6]
        ]

        table = simple_table(
            rows,
            [("Parameter", "Parameter"), ("Impact", "Impact %"), ("Delta", "Delta CO2 kg")],
        )

        return f"**Sensitivity ranking for the {data.get('stage')} stage.**\n\n{table}"

    if dtype == "graph_validation" or "checks" in data:
        rows = data.get("checks", [])
        table = simple_table(
            rows,
            [("property", "Property"), ("count_with_value", "Values found")],
        )

        return f"**Graph-readiness check completed.**\n\n{table}"

    return "```json\n" + json.dumps(data, indent=2, ensure_ascii=False) + "\n```"


def render_backend_answer(raw_answer: str, prompt: str = "") -> str:
    non_json, objects = try_extract_json_objects(raw_answer)

    parts = []

    if non_json:
        parts.append(non_json)

    for obj in objects:
        parts.append(payload_to_compact_markdown(obj, prompt))

    if parts:
        return "\n\n".join(parts)

    return raw_answer or "No answer returned."


# ============================================================
# SIDEBAR CONNECTION
# ============================================================

with st.sidebar:
    st.markdown("### System connection")

    with st.expander("Credentials", expanded=not st.session_state.connected):
        openai_key = st.text_input("OpenAI API key", type="password", placeholder="sk-...")
        model_name = st.selectbox(
            "Model",
            ["gpt-4o-2024-08-06", "gpt-4o", "gpt-4o-mini", "gpt-5", "gpt-5-mini"],
            index=0,
        )
        neo4j_uri = st.text_input("Neo4j URI", placeholder="neo4j://127.0.0.1:7687")
        neo4j_user = st.text_input("Neo4j username", placeholder="neo4j")
        neo4j_pass = st.text_input("Neo4j password", type="password")

        connect_btn = st.button("Connect system", type="primary", use_container_width=True)

    if st.session_state.connected:
        st.success(st.session_state.connect_message)
    else:
        st.warning(st.session_state.connect_message)

    if st.button("Clear conversation", use_container_width=True):
        st.session_state.messages = []
        st.session_state.last_error = ""
        st.rerun()

    if st.session_state.last_error:
        with st.expander("Debug error"):
            st.code(st.session_state.last_error)


# ============================================================
# CONNECT BACKEND
# ============================================================

if "connect_btn" in locals() and connect_btn:
    st.session_state.last_error = ""

    if not openai_key or not neo4j_uri or not neo4j_user or not neo4j_pass:
        st.session_state.connected = False
        st.session_state.ask_fn = None
        st.session_state.connect_message = "Please enter all credentials."
    else:
        try:
            with st.spinner("Connecting system..."):
                earthwork_core = importlib.import_module("earthwork_core")
                st.session_state.ask_fn = earthwork_core.build_system(
                    openai_key=openai_key,
                    neo4j_uri=neo4j_uri,
                    neo4j_user=neo4j_user,
                    neo4j_pass=neo4j_pass,
                    model=model_name,
                )

            st.session_state.connected = True
            st.session_state.connect_message = "Connected to earthwork carbon graph."

        except Exception:
            st.session_state.connected = False
            st.session_state.ask_fn = None
            st.session_state.connect_message = "Connection failed."
            st.session_state.last_error = traceback.format_exc()


# ============================================================
# HEADER
# ============================================================

status_html = (
    '<span class="status-badge connected">Connected to earthwork carbon graph</span>'
    if st.session_state.connected
    else '<span class="status-badge not-connected">Not connected</span>'
)

st.markdown(
    f"""
    <div class="app-header">
        <div class="app-title">Earthwork Operational Carbon Multi Agent System</div>
        <div class="app-subtitle">Conversational interface for earthwork operational CO2 computation.</div>
        {status_html}
    </div>
    """,
    unsafe_allow_html=True,
)


# ============================================================
# QUERY EXECUTION
# ============================================================

def run_query(prompt: str) -> None:
    prompt = (prompt or "").strip()
    if not prompt:
        return

    st.session_state.messages.append(
        {
            "role": "user",
            "content": prompt,
        }
    )

    if not st.session_state.connected or st.session_state.ask_fn is None:
        st.session_state.messages.append(
            {
                "role": "assistant",
                "content": "Please connect the graph and agent backend from the sidebar first.",
            }
        )
        return

    try:
        with st.spinner("Computing answer..."):
            raw_answer = st.session_state.ask_fn(prompt)

        display_answer = render_backend_answer(raw_answer, prompt)

        st.session_state.messages.append(
            {
                "role": "assistant",
                "content": display_answer,
            }
        )

    except Exception:
        st.session_state.last_error = traceback.format_exc()

        st.session_state.messages.append(
            {
                "role": "assistant",
                "content": "Execution failed. Open the sidebar debug panel for details.",
            }
        )


chat_prompt = st.chat_input("Ask about total CO2, hotspots, RoadParts, or sensitivity analysis...")

if chat_prompt:
    run_query(chat_prompt)


# ============================================================
# CHAT DISPLAY
# ============================================================

def render_user_message(text: str) -> None:
    safe_text = html.escape(text)
    st.markdown(
        f"""
        <div class="user-row">
            <div class="user-bubble">{safe_text}</div>
            <div class="user-avatar">👤</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_assistant_message(text: str) -> None:
    with st.chat_message("assistant", avatar="🌍"):
        st.markdown(text)


for msg in st.session_state.messages:
    if msg["role"] == "user":
        render_user_message(msg["content"])
    else:
        render_assistant_message(
            msg.get("content", ""),
        )


# ============================================================
# FOOTER
# ============================================================

st.markdown(
    '<div class="footer-note">Numerical values are computed at runtime from graph-retrieved quantities, equipment parameters, and emission factors.</div>',
    unsafe_allow_html=True,
)
