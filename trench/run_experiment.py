"""Run one configuration on one query set and write one raw log file per query.

Usage (from the project folder):
    python run_experiment.py --config M1 --queries dev_45_legacy --repeats 1

Raw logs are write-once: if a query file already exists it is skipped, so a
stopped run can be restarted without repeating finished queries.
Output: results/raw_logs/<config>/<queryset>/round<k>/<qid>.json
"""
import argparse
import json
import platform
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))   # lets "import ekgmas" work


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _versions() -> dict:
    from importlib import metadata
    out = {}
    for pkg in ("openai", "openai-agents", "neo4j", "pandas", "numpy"):
        try:
            out[pkg] = metadata.version(pkg)
        except Exception:
            out[pkg] = "n/a"
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True, help="e.g. M1")
    ap.add_argument("--queries", required=True, help="file name in data/queries without .json")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--first-round", type=int, default=1)
    ap.add_argument("--only", default="", help="comma-separated qids, e.g. Q1,Q4 (for quick tests)")
    args = ap.parse_args()

    from ekgmas.core.settings import load_env
    load_env()
    from ekgmas.agents.build_system import build

    queries = json.loads((ROOT / "data" / "queries" / f"{args.queries}.json").read_text(encoding="utf-8"))
    if args.only:
        wanted = {q.strip() for q in args.only.split(",")}
        queries = [q for q in queries if q["qid"] in wanted]

    ask, settings, config = build(args.config)
    run_id = uuid.uuid4().hex[:8]

    for rnd in range(args.first_round, args.first_round + args.repeats):
        out_dir = ROOT / "results" / "raw_logs" / args.config / args.queries / f"round{rnd}"
        out_dir.mkdir(parents=True, exist_ok=True)

        manifest = {
            "run_id": run_id, "config": args.config, "queryset": args.queries, "round": rnd,
            "settings": settings, "config_file": config,
            "python": platform.python_version(), "platform": platform.platform(),
            "packages": _versions(),
            "started": now(),
        }
        (out_dir / "_manifest.json").write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")

        for q in queries:
            target = out_dir / f"{q['qid']}.json"
            if target.exists():
                print(f"skip {q['qid']} (already logged)")
                continue
            print(f"[round {rnd}] {q['qid']}: {q['question']}")
            rec = {
                "run_id": run_id, "config": args.config, "queryset": args.queries, "round": rnd,
                "qid": q["qid"], "category": q.get("category", ""), "query": q["question"],
                "model_configured": settings.get("model"),
                "started": now(), "error": "", "error_type": "",
            }
            t0 = time.perf_counter()
            try:
                res = ask(q["question"], return_trace=True)
                rec["answer_text"] = res.get("answer", "")
                rec["structured_output"] = res.get("structured_output", {})
                trace = res.get("trace", {}) or {}
                # NOTE: legacy code infers these labels from the output type (it does not
                # record real handoffs). Real logging is added in step 2.
                rec["routed_agents_legacy_inferred"] = trace.get("routed_agents", [])
                rec["functions_called_legacy_inferred"] = trace.get("functions_called", [])
                rec["trace"] = trace
                rec["fallback_llm_used"] = any("Fallback LLM" in n for n in trace.get("notes", []))
                log = res.get("log")
                if log is not None:   # real log (m1_v2 backend)
                    rec["log"] = log
                    rec["fallback_llm_used"] = any(p["path"] == "llm_supervisor" for p in log["parts"])
                    rec["cypher_calls"] = log["cypher_calls"]
                    rec["cypher_s"] = round(log["cypher_seconds"], 4)
                    rec["max_turns_reached"] = log["max_turns_reached"]
            except Exception as e:  # keep going; the error is part of the log
                rec["answer_text"] = ""
                rec["structured_output"] = {}
                rec["routed_agents_legacy_inferred"] = []
                rec["functions_called_legacy_inferred"] = []
                rec["trace"] = {}
                rec["fallback_llm_used"] = False
                rec["max_turns_reached"] = type(e).__name__ == "MaxTurnsExceeded"
                rec["output_limit_reached"] = "max_output_tokens" in str(e) or "length" in str(e).lower()
                rec["error"] = str(e)
                rec["error_type"] = type(e).__name__
            rec["latency_s"] = round(time.perf_counter() - t0, 4)
            if "cypher_s" in rec:
                rec["non_db_s"] = round(rec["latency_s"] - rec["cypher_s"], 4)
            rec["ended"] = now()
            target.write_text(json.dumps(rec, indent=2, ensure_ascii=False, default=str), encoding="utf-8")

        manifest["ended"] = now()
        (out_dir / "_manifest.json").write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    print("Done. Logs are in results/raw_logs/")


if __name__ == "__main__":
    main()
