"""Asked-quantity ("key-field") score.

For each numeric query, KEY lists the reference fields that answer the question as worded.
Other reference fields (base/new values, extra fuel or CO2 columns, totals not asked for) are dropped.
The list is written from the question wording only, never from any model's answer.
Rules: every key field must be matched (same matcher as the strict score); kg values may be
given in tonnes (value x1000); queries not listed here use all fields (same as strict).
Status queries (Q56-Q62) are not changed.
"""
import copy
from evaluation.score_runs import leaves, numbers, match_number, haystack, IGNORE_KEYS, STRING_KEYS

SENS2 = ["delta_CO2_kg", "impact_pct"]
KEY = {
 "Q1": ["total_CO2_kg"],
 "Q2": ["total_CO2_kg", "Stage", "CO2_kg"],
 "Q11": ["RoadPart", "CO2_kg"], "Q13": ["RoadPart", "CO2_kg"], "Q15": ["RoadPart", "CO2_kg"],
 "Q17": ["Fuel_Idle_L", "Fuel_Move_L", "Fuel_Work_L"],
 "Q20": ["RoadPart", "TransportCO2_kg", "CompactionCO2_kg", "ExcavationCO2_kg"],
 "Q21": ["RoadPart", "CO2_kg"], "Q23": ["RoadPart", "CO2_kg"], "Q25": ["RoadPart", "CO2_kg"],
 "Q22": ["TransportType", "CO2_kg"], "Q24": ["CompactionType", "CO2_kg"],
 "Q27": ["RoadPart", "TotalCO2_kg"],
 "Q28": ["TransportType", "Fuel_L"],
 **{q: SENS2 for q in ["Q31","Q32","Q33","Q34","Q35","Q36","Q37","Q39","Q40","Q44"]},
 "Q38": ["delta_fuel_L", "delta_CO2_kg", "impact_pct"],
 "Q41": ["impact_pct"],
 "Q42": ("TOP1", SENS2), "Q43": ("TOP1", SENS2), "Q45": ("TOP1", SENS2),
}

# Queries that ask "which parameter": the best parameter must be named (any alias below).
# Aliases come from the reference parameter name, not from any model answer.
PARAM = {
    "Q42": ["fuel rate", "fuelrate", "fuel consumption"],
    "Q43": ["bucket"],
    "Q45": ["fuel rate", "fuelrate", "fuel consumption"],
}

def key_ref(qid, ref):
    spec = KEY.get(qid)
    if spec is None:
        return ref
    top1 = isinstance(spec, tuple)
    keep = set(spec[1] if top1 else spec)
    def walk(o, in_top_ok=True):
        if isinstance(o, dict):
            if top1 and "impact_rank" in o and o.get("impact_rank") != 1:
                return None
            out = {}
            for k, v in o.items():
                if isinstance(v, (dict, list)):
                    w = walk(v)
                    if w not in (None, {}, []):
                        out[k] = w
                elif k in keep:
                    out[k] = v
            return out
        if isinstance(o, list):
            r = [walk(x) for x in o]
            return [x for x in r if x not in (None, {}, [])]
        return o
    return walk(copy.deepcopy(ref))

def score_key(rec, ref, qid=None):
    total = matched = 0
    nums = numbers(haystack(rec)); low = haystack(rec).lower()
    nums_t = nums + [n * 1000 for n in nums]
    ls = [(k, v) for k, v in leaves(ref) if k not in IGNORE_KEYS]
    nl = [v for _, v in ls if isinstance(v, (int, float))]
    only_zero = bool(nl) and all(v == 0 for v in nl)      # same rule as the strict score
    for k, v in ls:
        if isinstance(v, (int, float)):
            if v == 0 and not only_zero: continue
            total += 1
            if match_number(v, nums_t if k.endswith("_kg") else nums, k): matched += 1
        elif k in STRING_KEYS:
            total += 1
            if str(v).lower() in low: matched += 1
    if qid in PARAM:
        total += 1
        if any(a in low for a in PARAM[qid]): matched += 1
    if only_zero and "not_found" in low: matched = 0
    return total, matched
