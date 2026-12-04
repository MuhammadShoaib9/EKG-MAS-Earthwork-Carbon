"""Load settings and credentials. Secrets come from environment variables only."""
import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


def load_env() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except Exception:
        pass  # python-dotenv optional; real environment variables still work


def load_settings() -> dict:
    with open(ROOT / "config" / "settings.yaml", "r", encoding="utf-8") as f:
        s = yaml.safe_load(f) or {}
    override = os.getenv("OPENAI_MODEL", "").strip()
    if override:
        s["model"] = override
    return s


def load_config(name: str) -> dict:
    with open(ROOT / "config" / "configs" / f"{name}.yaml", "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def credentials(needs_neo4j: bool = True) -> dict:
    cred = {
        "openai_key": os.getenv("OPENAI_API_KEY", ""),
        "neo4j_uri": os.getenv("NEO4J_URI", ""),
        "neo4j_user": os.getenv("NEO4J_USER", ""),
        "neo4j_pass": os.getenv("NEO4J_PASS", ""),
    }
    required = cred if needs_neo4j else {"openai_key": cred["openai_key"]}
    missing = [k for k, v in required.items() if not v.strip()]
    if missing:
        raise SystemExit(
            "Missing credentials: " + ", ".join(missing)
            + ". Fill them in the .env file (see .env.example)."
        )
    return cred
