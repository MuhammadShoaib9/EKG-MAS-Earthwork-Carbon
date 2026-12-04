"""Run every configuration on every query set, round by round. Safe to stop and restart:
finished queries are skipped (run_experiment.py never overwrites a log).

Usage (project folder):
    python run_all.py                          # DRY RUN: shows the plan, runs nothing, costs nothing
    python run_all.py --go --rounds 1          # run round 1 of everything (do this first)
    python run_all.py --report                 # tokens and cost so far + projection to 5 rounds
    python run_all.py --go --rounds 2-5        # then the remaining rounds
    python run_all.py --go --rounds 1 --configs M1,M5     # only some configurations

Plan (TRENCH COPY): M1 on trench_22 only. The independent 20-query set was run once and is kept in supplementary_independent_set/.
M1c is run on the compound queries only. Query files that do not exist yet are skipped with a note.
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
QDIR = ROOT / "data" / "queries"
LOGS = ROOT / "results" / "raw_logs"
ALL = ["M1", "M1b", "M1c", "M2", "M2b", "M3", "M4", "M5"]
COMPOUND = "Q50,Q51,Q52,Q53,Q54,Q55"
PRICE_IN, PRICE_OUT = 2.50, 10.00        # USD per 1M tokens, gpt-4o-2024-08-06 (check the OpenAI price page)


def parse_rounds(s):
    a, _, b = s.partition("-")
    return list(range(int(a), int(b or a) + 1))


def plan_for(cfg):
    sets = [("trench_22", "")] if cfg == "M1" else []   # TRENCH COPY: M1 only, trench queries only
    if cfg == "M1c":
        sets = [("dev_62", COMPOUND)]
    out = []
    for qs, only in sets:
        f = QDIR / f"{qs}.json"
        if not f.exists():
            out.append((qs, only, None))
            continue
        n = len(json.loads(f.read_text(encoding="utf-8")))
        out.append((qs, only, len(only.split(",")) if only else n))
    return out


def usage(cfg):
    """Tokens and time from the raw logs of one configuration."""
    tin = tout = runs = 0
    lat = 0.0
    rounds = set()
    for p in (LOGS / cfg).glob("*/round*/[QHT]*.json"):
        try:
            r = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        runs += 1
        rounds.add((p.parent.parent.name, p.parent.name))
        lat += float(r.get("latency_s") or 0)
        log = r.get("log") or {}
        for x in (log.get("llm_runs") or []) + (log.get("splitter_runs") or []):
            tin += x.get("input_tokens") or 0
            tout += x.get("output_tokens") or 0
    return runs, tin, tout, lat


def report():
    print(f"{'config':6s} {'runs':>6s} {'in tok':>11s} {'out tok':>10s} {'cost $':>8s} {'hours':>6s}")
    total = 0.0
    for cfg in ALL:
        runs, tin, tout, lat = usage(cfg)
        cost = tin / 1e6 * PRICE_IN + tout / 1e6 * PRICE_OUT
        total += cost
        print(f"{cfg:6s} {runs:6d} {tin:11,d} {tout:10,d} {cost:8.2f} {lat/3600:6.2f}")
    print(f"Total so far: ${total:.2f}  (prices assumed: ${PRICE_IN}/M input, ${PRICE_OUT}/M output)")
    print("If this is after round 1 only, the full 5-round cost is about 5 x this total.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--go", action="store_true", help="really run (otherwise dry run)")
    ap.add_argument("--rounds", default="1", help="e.g. 1 or 2-5")
    ap.add_argument("--configs", default=",".join(ALL))
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--force", action="store_true", help="run even if the freeze check fails")
    args = ap.parse_args()
    if args.report:
        report()
        return
    configs = [c.strip() for c in args.configs.split(",") if c.strip()]
    rounds = parse_rounds(args.rounds)

    print("PLAN" + ("" if args.go else "  (dry run: nothing is executed)"))
    total = 0
    for cfg in configs:
        for qs, only, n in plan_for(cfg):
            if n is None:
                print(f"  {cfg:4s} {qs:12s} file not found yet -> skipped")
            else:
                total += n * len(rounds)
                print(f"  {cfg:4s} {qs:12s} {n:3d} queries x {len(rounds)} round(s)")
    print(f"Total runs in this call: {total}")
    if not args.go:
        print("\nNothing was run. Add --go to start. Cost is known only from real tokens: run round 1, then --report.")
        return

    sys.path.insert(0, str(ROOT))
    import freeze
    if not freeze.verify(quiet=True) and not args.force:
        raise SystemExit("Stopped: the freeze check failed (or no freeze yet). Run  python freeze.py  after a decided change, or use --force.")
    failed = []
    t0 = time.time()
    for r in rounds:
        for cfg in configs:
            for qs, only, n in plan_for(cfg):
                if n is None:
                    continue
                cmd = [sys.executable, str(ROOT / "run_experiment.py"), "--config", cfg, "--queries", qs,
                       "--repeats", "1", "--first-round", str(r)]
                if only:
                    cmd += ["--only", only]
                print(f"\n=== round {r} | {cfg} | {qs} ===", flush=True)
                rc = subprocess.call(cmd, cwd=str(ROOT))
                if rc != 0:
                    failed.append((r, cfg, qs, rc))
                    print(f"!!! failed (exit {rc}); continuing with the next one", flush=True)
    print(f"\nFinished in {(time.time()-t0)/3600:.2f} h. Failed jobs: {failed or 'none'}")
    print("Re-run the same command to retry failed jobs (finished queries are skipped).")
    report()


if __name__ == "__main__":
    main()
