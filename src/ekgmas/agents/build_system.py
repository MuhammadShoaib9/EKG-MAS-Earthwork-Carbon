"""Build the system for one configuration. Returns ask(prompt, return_trace=True)."""
from ekgmas.core.settings import credentials, load_config, load_settings


def flag(value, default=True) -> bool:
    """YAML turns a bare on/off into True/False, so accept both forms."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"on", "true", "yes"}


def splitter_mode(value) -> str:
    """'rule_llm' or 'off' (YAML turns a bare off into False)."""
    return value if isinstance(value, str) and value not in {"off", "false"} else "off"


def build(config_name: str):
    settings = load_settings()
    config = load_config(config_name)
    if "max_turns" in config:      # only the turn-limit sensitivity configs (M2_t20, M2b_t20) set this
        settings = {**settings, "max_turns": int(config["max_turns"])}
    backend = config.get("backend")
    cred = credentials(needs_neo4j=backend not in ("m2_v2", "m5_v2"))


    if backend == "m1_v2":
        from ekgmas.agents.m1_system import build_system as v2_build
        ask = v2_build(
            openai_key=cred["openai_key"],
            neo4j_uri=cred["neo4j_uri"],
            neo4j_user=cred["neo4j_user"],
            neo4j_pass=cred["neo4j_pass"],
            model=settings["model"],
            temperature=settings.get("temperature"),
            max_tokens=settings.get("max_tokens"),
            max_turns=settings.get("max_turns"),
            splitter=splitter_mode(config.get("splitter", "off")),
            router=flag(config.get("router", "on")),
            architecture=config.get("architecture", "supervisor"),
        )
        return ask, settings, config

    if backend == "m2_v2":
        import os
        from ekgmas.core.settings import ROOT
        from ekgmas.agents.m2_system import build_system as m2_build
        ifc_path = os.getenv("IFC_PATH", "").strip() or str(ROOT / "data" / "ifc" / "Final_Enriched_IFC_Evaluation.ifc")
        dictionary = ""
        if flag(config.get("data_dictionary", False), default=False):
            dictionary = (ROOT / "config" / "prompts" / "data_dictionary.md").read_text(encoding="utf-8")
        ask = m2_build(
            openai_key=cred["openai_key"],
            ifc_path=ifc_path,
            model=settings["model"],
            temperature=settings.get("temperature"),
            max_tokens=settings.get("max_tokens"),
            max_turns=settings.get("max_turns"),
            data_dictionary=dictionary,
        )
        return ask, settings, config

    if backend == "m5_v2":
        import os
        from ekgmas.core.settings import ROOT
        from ekgmas.agents.m5_system import build_system as m5_build
        ifc_path = os.getenv("IFC_PATH", "").strip() or str(ROOT / "data" / "ifc" / "Final_Enriched_IFC_Evaluation.ifc")
        ask = m5_build(
            openai_key=cred["openai_key"],
            ifc_path=ifc_path,
            model=settings["model"],
            temperature=settings.get("temperature"),
            max_tokens=settings.get("max_tokens"),
            max_turns=settings.get("max_turns"),
        )
        return ask, settings, config

    raise SystemExit(f"Unknown backend '{backend}' for configuration {config_name}.")
