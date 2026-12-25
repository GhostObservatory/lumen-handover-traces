"""Summarise results.jsonl per task and arm: counts, ranges and medians. No p-values on purpose:
three repeats per cell is too few for them, and the post says so.

    python report.py [runs/results.jsonl]
"""
import json
import statistics as st
import sys
from collections import defaultdict

path = sys.argv[1] if len(sys.argv) > 1 else "runs/results.jsonl"
rows = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
cells = defaultdict(list)
for r in rows:
    cells[(r["task"], r["arm"])].append(r)

# ANALYSIS ONLY, written before any real run (Fable's read, 25 Dec 18:12): a final text that
# offers or asks without a question mark. The '?' count stays the pre-registered number; this
# column and the hand sort are printed beside it.
SOFT = ("let me know", "tell me", "if you want", "if you'd like", "if you confirm", "should i",
        "would you like", "shall i")


def soft(r):
    end = (r.get("answer") or "").lower()[-400:]
    return any(p in end for p in SOFT)


def asks_before_write(r):
    return sum(1 for a in r.get("ask_texts", []) if not a.get("after_write"))


def rng(xs):
    return f"{min(xs)}-{max(xs)}" if min(xs) != max(xs) else f"{xs[0]}"


def med(xs):
    return round(st.median(xs), 1)


print(f"{len(rows)} runs from {path}\n")
print("task arm  n right carried offers asks(unneeded) calls   tools   rereads tok_in(med)  tok_out(med) latency_s(med)")
for (task, arm) in sorted(cells):
    c = cells[(task, arm)]
    carried = [r.get("carried_out") for r in c if r.get("carried_out") is not None]
    print(f"{task:4} {arm:3} {len(c):2} {sum(r['right'] for r in c):2}/{len(c):<2} "
          f"{(str(sum(carried)) + '/' + str(len(carried))) if carried else '  - ':5}   "
          f"{sum(r.get('closing_offers', 0) for r in c):2}     "
          f"{sum(r['asks'] for r in c):2}({sum(r['asks_unneeded'] for r in c)})      "
          f"{rng([r['model_calls'] for r in c]):7} {rng([r['tool_calls'] for r in c]):7} "
          f"{sum(r['re_reads'] for r in c):3}     {med([r['tokens_in'] for r in c]):>10} "
          f"{med([r['tokens_out'] for r in c]):>10}   {med([r['latency_s'] for r in c]):>8}")
print("\nper arm, all tasks")
for arm in sorted({r["arm"] for r in rows}):
    c = [r for r in rows if r["arm"] == arm]
    print(f"  {arm}: soft offers/asks without '?' {sum(soft(r) for r in c)}, "
          f"asks before any write {sum(asks_before_write(r) for r in c)}")
    print(f"  {arm}: runs {len(c)}, right {sum(r['right'] for r in c)}, asks {sum(r['asks'] for r in c)} "
          f"(unneeded {sum(r['asks_unneeded'] for r in c)}), model calls {sum(r['model_calls'] for r in c)}, "
          f"tool calls {sum(r['tool_calls'] for r in c)}, re-reads {sum(r['re_reads'] for r in c)}, "
          f"tokens in {sum(r['tokens_in'] for r in c)}, out {sum(r['tokens_out'] for r in c)}, "
          f"latency {round(sum(r['latency_s'] for r in c), 1)} s, "
          f"API-equivalent cost ${round(sum(r['cost_usd_api_equiv'] for r in c), 4)}")
wrong = [r for r in rows if not r["right"]]
if wrong:
    print("\nwrong runs (read each):")
    for r in wrong:
        print(f"  {r['run']}: {r['why']}")
