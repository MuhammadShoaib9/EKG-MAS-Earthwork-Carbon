"""Score the trench demonstration (22 queries) against the independent M0 reference.  No LLM, no database, no cost.

Usage (from the project folder):
    python evaluation\\score_trench.py --config M1                      # logs in results/raw_logs/M1/trench_22
    python evaluation\\score_trench.py --config M1 --logs <folder> --out-dir <folder>

Reads: data/ground_truth/gt_trench_22.json (written by m0_reference/m0_trench_22.py from the IFC),
       the raw logs, and evaluation/manual_judgements_trench.json (only for queries that need reading).
Writes (results/tables/): trench_per_run.csv, trench_per_query.csv, trench_by_category.csv,
       trench_mae_per_unit.csv, trench_summary.txt.   Raw logs are never edited.

Rules (same for every run; fixed before the formal run):
  * Every reference field has a unit (kg, L, pct) or is a name (trench, stage, driver).
  * STRICT = every reference field is in the answer.  KEY = only the fields the question asks for.
  * A number is matched within 0.1 % (or 0.01; 0.05 for percentages). kg may be given in tonnes (x 1000).
    Change/impact fields are compared without sign.
  * Names are matched by text.  Stage winner (T9) and trench winner (T11): the first stage / trench named in
    the answer text must be the correct one.
  * T11 (higher carbon, S4-308 or S4-320): the winner must be named; if the answer gives any value, both values
    must be the totals (excavation + transport).  Decided 18 Nov before the runs.
  * Status queries (not found, invalid input, out of scope): the label must be in the answer and the answer must
    not give a decimal result number.  Wording accepted as a label is listed in LABELS below.
  * T21 (decision): the answer must say that nothing changes in the model.  Judged by reading each run;
    runs without a judgement are listed as needs_review and count as 0.
  * MAE per unit: key fields only, nearest number in the answer, runs with errors excluded.
"""
import argparse
import csv
import json
import math
import re
import statistics as st
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evaluation.score_runs import haystack, route_path  # noqa: E402

GT_FILE = ROOT / "data" / "ground_truth" / "gt_trench_22.json"
JUDGE_FILE = ROOT / "evaluation" / "manual_judgements_trench.json"
EXPECTED_PARTS = {"T6": 2, "T20": 2, "T22": 2}
LABELS = {
    "out_of_scope": ["out_of_scope", "out of scope", "not in the model", "not covered", "outside the scope"],
    "not_found": ["not_found", "not found", "does not exist", "no such", "no data", "not in the model", "not present",
                  "not listed", "not available"],
    "invalid_input": ["invalid_input", "invalid", "not possible", "impossible", "cannot be reduced", "more than 100"],
}
TRENCH_ID = re.compile(r"S4-\d+(?:-\d+|_[A-Z])?")


def load_judgements():
    try:
        return json.loads(JUDGE_FILE.read_text(encoding="utf-8"))["judgements"]
    except Exception:
        return {}


def clean_text(text):
    t = TRENCH_ID.sub(" ", text)
    return re.sub(r"(?<=\d),(?=\d{3})", "", t)


def numbers(text):
    return [float(m.group()) for m in re.finditer(r"-?\d+(?:\.\d+)?", clean_text(text))]


def has_decimal_result(text):
    return bool(re.search(r"\d+\.\d+", clean_text(text)))


def candidates(nums, unit):
    return nums + [x * 1000 for x in nums] if unit == "kg" else nums


def tol_for(ref, unit):
    t = max(0.01, 1e-3 * abs(ref))
    return max(t, 0.05) if unit == "pct" else t


def match_num(f, nums):
    ref = f["value"]
    for x in candidates(nums, f["unit"]):
        a, b = (abs(x), abs(ref)) if f.get("signless") else (x, ref)
        if abs(a - b) <= tol_for(ref, f["unit"]):
            return True
    return False


def abs_err(f, nums):
    ref = f["value"]
    c = candidates(nums, f["unit"])
    if not c:
        return None
    r = abs(ref) if f.get("signless") else ref
    return min(abs((abs(x) if f.get("signless") else x) - r) for x in c)


def first_mention(text, words):
    low = text.lower()
    pos = [(low.find(w.lower()), w) for w in words if low.find(w.lower()) >= 0]
    return min(pos)[1] if pos else None


def match_str(qid, f, rec, hay):
    text = (rec.get("answer_text") or "") or hay
    if qid == "T9" and f["name"] == "stage":
        return first_mention(text, ["excavation", "transport", "compaction"]) == f["value"]
    if qid == "T11" and f["name"] == "winner":
        return first_mention(text, ["S4-308", "S4-320"]) == f["value"]
    low = hay.lower()
    return any(a.lower() in low for a in f["any_of"])


def score_one(rec, g, judge):
    qid = rec["qid"]
    row = dict(config=rec.get("config"), round=rec.get("round"), qid=qid, category=g["category"], type=g["type"],
               kind="", fields_total="", fields_matched="", key_total="", key_matched="",
               strict=0, key=0, status_label="", override="", needs_review=0)
    err = bool(rec.get("error"))
    hay = haystack(rec)
    low = hay.lower()
    nums = numbers(hay)
    st_ = g.get("status")
    if st_ == "decision":
        row["kind"] = "decision"
        row["needs_review"] = 1
    elif st_:
        row["kind"] = "status"
        lenient = (not err) and any(l in low for l in LABELS[st_])
        strict = lenient and not has_decimal_result(hay)
        row.update(status_label=int(lenient), strict=int(strict), key=int(strict))
    else:
        row["kind"] = "numeric"
        if err:
            row.update(fields_total=len(g["fields"]), fields_matched=0, key_total=sum(1 for f in g["fields"] if f["key"]), key_matched=0)
        else:
            decimals = has_decimal_result(hay)
            tot = mat = kt = km = 0
            for f in g["fields"]:
                ok = match_num(f, nums) if f["kind"] == "num" else match_str(qid, f, rec, hay)
                is_key = f["key"] or (f.get("key_if_given") and decimals)
                tot += 1
                mat += ok
                if is_key:
                    kt += 1
                    km += ok
            row.update(fields_total=tot, fields_matched=mat, key_total=kt, key_matched=km,
                       strict=int(tot > 0 and mat == tot), key=int(kt > 0 and km == kt))
    j = judge.get(f"{rec.get('config')}/{rec.get('round')}/{qid}")
    if j is not None:
        row.update(strict=int(j["success"]), key=int(j["success"]), override="manual", needs_review=0)
    path, nparts = route_path(rec)
    exp = EXPECTED_PARTS.get(qid)
    row.update(routing_path=path, n_parts=nparts if nparts is not None else "",
               split_ok=(int(nparts == exp) if (exp and nparts is not None) else ""),
               error=rec.get("error_type", ""), max_turns=int(bool(rec.get("max_turns_reached"))),
               latency_s=rec.get("latency_s", ""))
    # MAE per unit (key fields only; numeric queries; not for runs with errors)
    mae = []
    if row["kind"] == "numeric" and not err:
        decimals = has_decimal_result(hay)
        for f in g["fields"]:
            if f["kind"] == "num" and f["value"] != 0 and (f["key"] or (f.get("key_if_given") and decimals)):
                e = abs_err(f, nums)
                if e is not None:
                    mae.append((f["unit"], e))
    return row, mae, (rec.get("answer_text") or "")


def wilson(k, n, z=1.96):
    if n == 0:
        return ("", "")
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(c - h, 3), round(c + h, 3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="M1")
    ap.add_argument("--logs", default="")
    ap.add_argument("--out-dir", default="")
    args = ap.parse_args()
    gt = json.loads(GT_FILE.read_text(encoding="utf-8"))
    base = Path(args.logs) if args.logs else ROOT / "results" / "raw_logs" / args.config / "trench_22"
    files = sorted(base.glob("round*/T*.json"))
    if not files:
        raise SystemExit(f"No logs found under {base}")
    judge = load_judgements()
    rows, maes, texts = [], [], {}
    for p in files:
        rec = json.loads(p.read_text(encoding="utf-8"))
        if rec["qid"] not in gt:
            continue
        row, mae, text = score_one(rec, gt[rec["qid"]], judge)
        rows.append(row)
        maes += [(rec["qid"], u, e) for u, e in mae]
        texts.setdefault(rec["qid"], {})[rec["round"]] = text
    out = Path(args.out_dir) if args.out_dir else ROOT / "results" / "tables"
    out.mkdir(parents=True, exist_ok=True)

    def write(name, rs):
        with open(out / name, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(rs[0].keys()))
            w.writeheader()
            w.writerows(rs)

    write("trench_per_run.csv", rows)
    rounds = sorted({r["round"] for r in rows})
    need = max(1, math.ceil(len(rounds) / 2))        # a query passes if it passed in at least half of the rounds
    qrows = []
    for qid in sorted({r["qid"] for r in rows}, key=lambda s: int(s[1:])):
        rs = [r for r in rows if r["qid"] == qid]
        ts = list(texts.get(qid, {}).values())
        qrows.append(dict(qid=qid, category=rs[0]["category"], type=rs[0]["type"], runs=len(rs),
                          strict_rounds=sum(r["strict"] for r in rs), key_rounds=sum(r["key"] for r in rs),
                          strict_pass=int(sum(r["strict"] for r in rs) >= need), key_pass=int(sum(r["key"] for r in rs) >= need),
                          answer_text_differs_between_rounds=int(len(set(ts)) > 1),
                          pass_differs_between_rounds=int(0 < sum(r["key"] for r in rs) < len(rs)),
                          paths="/".join(sorted({r["routing_path"] for r in rs}))))
    write("trench_per_query.csv", qrows)
    crows = []
    for c in sorted({q["category"] for q in qrows}) + ["ALL"]:
        qs = [q for q in qrows if c == "ALL" or q["category"] == c]
        rs = [r for r in rows if c == "ALL" or r["category"] == c]
        ks, kk = sum(q["strict_pass"] for q in qs), sum(q["key_pass"] for q in qs)
        crows.append(dict(category=c, queries=len(qs), runs=len(rs),
                          strict_run_pct=round(100 * st.mean(r["strict"] for r in rs), 1),
                          key_run_pct=round(100 * st.mean(r["key"] for r in rs), 1),
                          strict_queries_passed=ks, key_queries_passed=kk,
                          key_ci95_low=wilson(kk, len(qs))[0], key_ci95_high=wilson(kk, len(qs))[1]))
    write("trench_by_category.csv", crows)
    mrows = []
    for u in ("kg", "L", "pct"):
        es = [e for _, uu, e in maes if uu == u]
        if es:
            mrows.append(dict(unit=u, fields=len(es), MAE=round(st.mean(es), 4), median=round(st.median(es), 4), max=round(max(es), 4)))
    if mrows:
        write("trench_mae_per_unit.csv", mrows)

    lines = [f"Config {args.config}; rounds {rounds}; runs {len(rows)}; queries {len(qrows)}"]
    for c in crows:
        lines.append(f"{c['category'][:30]:30s} queries {c['queries']:3d} key {c['key_run_pct']:5.1f}% strict {c['strict_run_pct']:5.1f}% "
                     f"key-pass {c['key_queries_passed']}/{c['queries']} CI {c['key_ci95_low']}-{c['key_ci95_high']}")
    lines.append("Per round key %: " + ", ".join(f"R{k}: {round(100*st.mean(r['key'] for r in rows if r['round']==k),1)}" for k in rounds))
    lines.append("MAE per unit: " + "; ".join(f"{m['unit']} {m['MAE']} (n={m['fields']})" for m in mrows))
    pc = {}
    for r in rows:
        pc[r["routing_path"]] = pc.get(r["routing_path"], 0) + 1
    lines.append(f"Routing path counts: {pc}")
    lines.append("Errors: %d  max_turns: %d" % (sum(1 for r in rows if r["error"]), sum(r["max_turns"] for r in rows)))
    d = [q["qid"] for q in qrows if q["answer_text_differs_between_rounds"]]
    pdif = [q["qid"] for q in qrows if q["pass_differs_between_rounds"]]
    lines.append("Queries with different answer text between rounds: " + (", ".join(d) or "none"))
    lines.append("Queries whose pass/fail differs between rounds: " + (", ".join(pdif) or "none"))
    nr = [f"{r['config']}/{r['round']}/{r['qid']}" for r in rows if r["needs_review"]]
    if nr:
        lines.append("NEEDS READING (no judgement yet, counted 0): " + ", ".join(nr))
    lines.append("Failed queries (key, query level): " + ", ".join(q["qid"] for q in qrows if not q["key_pass"]))
    (out / "trench_summary.txt").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print("Saved to", out)


if __name__ == "__main__":
    main()
