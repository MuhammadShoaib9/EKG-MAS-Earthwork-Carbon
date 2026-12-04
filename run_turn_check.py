"""Turn-limit sensitivity check (M2 and M2b only).

The main results use max_turns = 10 for every configuration. This re-runs, with max_turns = 20, only the dev_62
queries that hit the 10-turn limit in the main runs (any round). Logs go to results/raw_logs/M2_t20 and M2b_t20.
The main results are not changed.

    python run_turn_check.py            # show which queries would be re-run (dry run)
    python run_turn_check.py --go       # run them (one round; resumable)
Then score:  python evaluation\\score_runs.py --config M2_t20 --queries dev_62   (same for M2b_t20)
"""
import argparse
import csv
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def limited_queries(cfg):
    f = ROOT / "results" / "scores" / f"{cfg}_dev_62_per_run.csv"
    if not f.exists():
        raise SystemExit(f"Missing {f}. Score the main runs first: python evaluation\\score_runs.py --config {cfg} --queries dev_62")
    with open(f, encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    return sorted({r["qid"] for r in rows if str(r.get("max_turns", "0")).strip() in ("1", "True", "true")},
                  key=lambda q: int(q[1:]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--go", action="store_true")
    args = ap.parse_args()
    jobs = [(cfg, limited_queries(cfg)) for cfg in ("M2", "M2b")]
    for cfg, qids in jobs:
        print(f"{cfg}_t20: {len(qids)} queries hit the 10-turn limit: {','.join(qids)}")
    if not args.go:
        print("\nDry run. Add --go to run them with max_turns = 20.")
        return
    sys.path.insert(0, str(ROOT))
    import freeze
    if not freeze.verify(quiet=True):
        raise SystemExit("Stopped: freeze check failed. Run python freeze.py after this decided change.")
    for cfg, qids in jobs:
        if qids:
            rc = subprocess.call([sys.executable, str(ROOT / "run_experiment.py"), "--config", f"{cfg}_t20",
                                  "--queries", "dev_62", "--repeats", "1", "--first-round", "1", "--only", ",".join(qids)], cwd=str(ROOT))
            print(f"{cfg}_t20 finished (exit {rc})")


if __name__ == "__main__":
    main()
