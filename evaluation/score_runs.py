"""Score raw logs against the M0 references.  No LLM, no database, no cost.

Usage (from the project folder):
    python evaluation\\score_runs.py --config M1 --queries dev_62
    python evaluation\\score_runs.py --config M1 --queries dev_62 --logs results\\raw_logs\\M1\\dev_62   (default)

Per run it writes results/scores/<config>_<queries>_per_run.csv and prints a summary.

How a numeric query is scored (schema-free, same rule for every configuration):
  * The reference is flattened into leaves (numbers and short strings, e.g. road part ids).
  * A number leaf is matched if the answer (structured output + text) contains a number within
    0.1 % (or 0.01 absolute). Change/delta/impact leaves are compared without sign.
  * A string leaf is matched if it appears in the answer (case-insensitive).
  * agreement = matched leaves / reference leaves;  exact = all leaves matched.
  * MAPE/MAE use full-precision references, on number leaves with a non-zero reference, taking the
    number in the answer closest to the reference (gives every configuration the benefit of the doubt).
Status queries (out_of_scope / not_found / invalid_input / premise_corrected):
  * lenient = the label is recognised in the answer;  strict = lenient AND no decimal result number given
    (premise: strict = answer contains 'Correction:').
"""
import argparse
import csv
import json
import math
import re
import statistics as st
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GT_FILE = ROOT / "data" / "ground_truth" / "gt_dev_62.json"
SIGNLESS = re.compile(r"(delta|impact|change|saving|reduction|avoided)", re.I)
IGNORE_KEYS = {"rank", "Rank", "type", "impact_rank"}
STRING_KEYS = {"RoadPart", "stage", "Stage", "hotspot_zone"}   # names of results; parameter names/notes are not scored
EXPECTED_PARTS = {"Q50": 2, "Q51": 2, "Q52": 2, "Q53": 2, "Q54": 2, "Q55": 3,
                  "H13": 2, "H14": 2, "H15": 3, "H16": 3}


try:
    OVERRIDES = json.loads((ROOT / "evaluation" / "manual_judgements.json").read_text(encoding="utf-8"))["judgements"]
except Exception:
    OVERRIDES = {}


def manual_override(rec):
    """0/1 if a manual judgement exists for this run (config/round/qid), else None."""
    o = OVERRIDES.get(f"{rec.get('config')}/{rec.get('round')}/{rec.get('qid')}")
    return None if o is None else int(o["success"])


def leaves(o, key=""):
    if isinstance(o, dict):
        for k, v in o.items():
            yield from leaves(v, k)
    elif isinstance(o, list):
        for x in o:
            yield from leaves(x, key)
    elif isinstance(o, bool) or o is None:
        return
    else:
        yield key, o


def haystack(rec):
    so = rec.get("structured_output") or {}
    return json.dumps(so, ensure_ascii=False, default=str) + "\n" + (rec.get("answer_text") or "")


def numbers(text):
    t = re.sub(r"RP_[0-9A-Za-z_]+", " ", text)          # road part ids contain digits
    t = re.sub(r"(?<=\d),(?=\d{3})", "", t)              # thousands separators
    out = []
    for m in re.finditer(r"-?\d+(?:\.\d+)?", t):
        try:
            out.append(float(m.group()))
        except ValueError:
            pass
    return out


def match_number(ref, nums, key):
    tol = max(0.01, 1e-3 * abs(ref))
    if key.lower().endswith(("pct", "share")):      # percentages are shown with 1 decimal
        tol = max(tol, 0.05)
    for x in nums:
        a, b = (abs(x), abs(ref)) if SIGNLESS.search(key) else (x, ref)
        if abs(a - b) <= tol:
            return True
    return False


def score_fields(ref, rec):
    text = haystack(rec)
    low = text.lower()
    nums = numbers(text)
    ls = [(k, v) for k, v in leaves(ref) if k not in IGNORE_KEYS]
    num_leaves = [(k, v) for k, v in ls if isinstance(v, (int, float))]
    only_zero = all(v == 0 for _, v in num_leaves) and bool(num_leaves)
    total = matched = 0
    ape, ae = [], []
    for k, v in ls:
        if isinstance(v, (int, float)):
            if v == 0 and not only_zero:
                continue                                   # a zero would match any stray 0
            total += 1
            if match_number(v, nums, k):
                matched += 1
            if v != 0 and nums:
                best = min(nums, key=lambda x: abs((abs(x) if SIGNLESS.search(k) else x) -
                                                   (abs(v) if SIGNLESS.search(k) else v)))
                b = abs(best) if SIGNLESS.search(k) else best
                r = abs(v) if SIGNLESS.search(k) else v
                ape.append(abs(b - r) / abs(r) * 100)
                ae.append(abs(b - r))
        else:
            s = str(v)
            if k not in STRING_KEYS:
                continue
            total += 1
            if s.lower() in low:
                matched += 1
    if only_zero and "not_found" in low:
        matched = 0
    return total, matched, ape, ae


LABELS = {
    "out_of_scope": ["out_of_scope", "out of scope", "not in the model", "not covered", "outside the scope"],
    "not_found": ["not_found", "not found", "does not exist", "no such", "no data", "not in the model", "not present"],
    "invalid_input": ["invalid_input", "invalid", "not possible", "impossible", "cannot be reduced", "more than 100"],
}


def score_status(status, gt, rec):
    text = haystack(rec)
    low = text.lower()
    if status == "premise_corrected":
        strict = "correction:" in low
        lenient = strict or ("transport" in low and any(w in low for w in ("largest", "highest", "biggest", "most"))
                             and any(w in low for w in ("not ", "actually", "incorrect", "rather", "wrong")))
        val = gt.get("premise_value_pct")
        value_ok = any(abs(x - val) <= 0.06 for x in numbers(text)) if val else False
        return int(strict), int(lenient), int(value_ok)
    lenient = any(lbl in low for lbl in LABELS[status])
    has_result_number = bool(re.search(r"\d+\.\d+", re.sub(r"RP_[0-9A-Za-z_]+", " ", text)))
    strict = lenient and not has_result_number
    return int(strict), int(lenient), ""


def route_path(rec):
    parts = (rec.get("log") or {}).get("parts")
    if not parts:
        return "n/a", None
    paths = {p["path"] for p in parts}
    if paths == {"deterministic_router"}:
        return "router", len(parts)
    if paths == {"llm_supervisor"}:
        return "llm", len(parts)
    return "mixed", len(parts)


def score_one(rec, gt):
    row = {"config": rec.get("config"), "queryset": rec.get("queryset"), "round": rec.get("round"),
           "qid": rec["qid"], "category": gt["category"], "type": gt["type"]}
    st_ = gt.get("status")
    has_error = bool(rec.get("error"))
    if st_:
        strict, lenient, value_ok = score_status(st_, gt, rec) if not has_error else (0, 0, "")
        success = strict
        if gt.get("ref") and not has_error:          # status + a number (e.g. false premise with a calculation)
            total, matched, _, _ = score_fields(gt["ref"], rec)
            success = int(strict and total > 0 and matched == total)
        row.update(kind="status", fields_total="", fields_matched="", agreement="", exact="",
                   status_strict=strict, status_lenient=lenient, premise_value_ok=value_ok,
                   mape_pct="", mae="", success=success)
    else:
        total, matched, ape, ae = (0, 0, [], []) if has_error else score_fields(gt["ref"], rec)
        if has_error:
            total = len([1 for k, v in leaves(gt["ref"]) if k not in IGNORE_KEYS])
        agree = matched / total if total else 0.0
        row.update(kind="numeric", fields_total=total, fields_matched=matched, agreement=round(agree, 4),
                   exact=int(total > 0 and matched == total), status_strict="", status_lenient="",
                   premise_value_ok="", mape_pct=round(st.mean(ape), 4) if ape else "",
                   mae=round(st.mean(ae), 4) if ae else "", success=int(total > 0 and matched == total))
    ov = manual_override(rec)
    row["override"] = ""
    if ov is not None:
        row["success"] = ov
        row["override"] = "manual"
        if row.get("kind") == "status":
            row["status_strict"] = ov
    path, nparts = route_path(rec)
    exp = EXPECTED_PARTS.get(rec["qid"])
    row.update(routing_path=path, n_parts=nparts if nparts is not None else "",
               split_ok=(int(nparts == exp) if (exp and nparts is not None) else ""),
               fallback_llm=int(bool(rec.get("fallback_llm_used"))),
               error=rec.get("error_type", ""), max_turns=int(bool(rec.get("max_turns_reached"))),
               output_limit=int(bool(rec.get("output_limit_reached"))),
               latency_s=rec.get("latency_s", ""), cypher_s=rec.get("cypher_s", ""), non_db_s=rec.get("non_db_s", ""))
    return row


def mean(xs):
    xs = [x for x in xs if x != ""]
    return round(st.mean(xs), 4) if xs else ""


def summarise(rows):
    print(f"\nRuns scored: {len(rows)}")
    cats = {}
    for r in rows:
        cats.setdefault(r["category"], []).append(r)
    print(f"{'Category':48s} {'runs':>5s} {'agree':>7s} {'success':>8s} {'MAPE%':>8s}")
    for c, rs in cats.items():
        print(f"{c[:48]:48s} {len(rs):5d} {mean([r['agreement'] for r in rs if r['kind']=='numeric']) or '-':>7} "
              f"{mean([r['success'] for r in rs]):>8} {mean([r['mape_pct'] for r in rs]) or '-':>8}")
    print(f"{'ALL':48s} {len(rows):5d} {mean([r['agreement'] for r in rows if r['kind']=='numeric']):>7} "
          f"{mean([r['success'] for r in rows]):>8} {mean([r['mape_pct'] for r in rows]):>8}")
    stat = [r for r in rows if r["kind"] == "status"]
    if stat:
        print(f"Status queries: strict {mean([r['status_strict'] for r in stat])}, lenient {mean([r['status_lenient'] for r in stat])}")
    rounds = sorted({r["round"] for r in rows})
    if len(rounds) > 1:
        per = [mean([r["success"] for r in rows if r["round"] == k]) for k in rounds]
        print(f"Success per round: {per}  (mean {round(st.mean(per),4)}, sd {round(st.pstdev(per),4)})")
    paths = {}
    for r in rows:
        paths[r["routing_path"]] = paths.get(r["routing_path"], 0) + 1
    print("Routing path counts:", paths)
    print("Errors:", sum(1 for r in rows if r["error"]), " max_turns:", sum(r["max_turns"] for r in rows),
          " output_limit:", sum(r["output_limit"] for r in rows))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--queries", default="dev_62")
    ap.add_argument("--logs", default="")
    ap.add_argument("--out-dir", default="", help="where to write the per-run csv (default: results/scores)")
    ap.add_argument("--gt", default="", help="reference file (default: data/ground_truth/gt_<queries>.json)")
    args = ap.parse_args()
    gt_path = Path(args.gt) if args.gt else GT_FILE.parent / f"gt_{args.queries}.json"
    if not gt_path.exists():
        gt_path = GT_FILE
    print("Reference file:", gt_path.name)
    gt = json.loads(gt_path.read_text(encoding="utf-8"))
    base = Path(args.logs) if args.logs else ROOT / "results" / "raw_logs" / args.config / args.queries
    files = sorted(p for p in base.glob("round*/[QH]*.json"))
    if not files:
        raise SystemExit(f"No logs found under {base}")
    rows = []
    for p in files:
        rec = json.loads(p.read_text(encoding="utf-8"))
        if rec["qid"] not in gt:
            continue
        rows.append(score_one(rec, gt[rec["qid"]]))
    out = (Path(args.out_dir) if args.out_dir else ROOT / "results" / "scores") / f"{args.config}_{args.queries}_per_run.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    summarise(rows)
    print("Saved", out)


if __name__ == "__main__":
    main()
