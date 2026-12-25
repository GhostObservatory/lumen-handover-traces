"""Send saved runs to Sentry again from their own events, one trace per run, without calling any model.

    python replay.py --results runs/results.jsonl [--note TEXT] [--local-sentry]

Why (25 Dec 2026, Fable): the 54 real runs had been sent into one trace. results.jsonl stays the record; this rebuilds
each run's analysis from its saved events.jsonl and workspace exactly as the harness did, and sends its spans with the
times they had. A run's own sends (the prompt, the stub's replies) are rebuilt from the run: the prompt at the last
event's time minus the run's latency_s (Claude Code's first event comes about 5.5 s after the prompt), and each ask's
reply at the result event that triggered it.
"""
import argparse
import json
import os
import sys
from pathlib import Path

import harness
import tasks as T


def rebuilt(run_dir: Path, row: dict) -> dict:
    events = [(json.loads(l)["t"], json.loads(l)["ev"]) for l in open(run_dir / "events.jsonl", encoding="utf-8")]
    task = T.BY_ID[row["task"]]
    # the prompt went out latency_s before the last event (latency_s is t1 - t0 in the harness), about 5.5 s before
    # Claude Code's first event (Fable's read: from the first event, a replayed run was half as long as it was);
    # each stub reply right after the result event of an ask
    sends = [(events[-1][0] - row["latency_s"], task["prompt"])]
    results = [t for t, ev in events if ev.get("type") == "result"]
    for i, ask in enumerate(row.get("ask_texts") or []):
        if ask.get("answered") and i < len(results):
            sends.append((results[i] + 0.001, task["reply"]))
    raw = {"events": events, "sends": sends, "replies": sum(1 for a in row.get("ask_texts") or [] if a.get("answered")),
           "asks": row.get("ask_texts") or [], "offers": row.get("offer_texts") or []}
    return harness.analyse(task, row["arm"], raw, run_dir)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="runs/results.jsonl")
    ap.add_argument("--note", help="lumen.note on every agent span (for runs that are not the experiment)")
    ap.add_argument("--local-sentry", action="store_true")
    ap.add_argument("--fixture", help="the fixture the runs were scored against (a --legacy repro's own)")
    args = ap.parse_args()
    harness.load_env()
    if args.fixture:
        harness.FIXTURE = Path(args.fixture)
    if args.note:
        os.environ["LUMEN_NOTE"] = args.note
    rows = [json.loads(l) for l in open(args.results, encoding="utf-8") if l.strip()]
    sys.argv = ["harness.py", "--dry"]  # the init below is the harness's own
    import sentry_sdk
    from sentry_sdk.transport import HttpTransport, Transport
    env_dir = harness.RUNS / ("envelopes_replay_local" if args.local_sentry else "envelopes_replay_sent")
    env_dir.mkdir(parents=True, exist_ok=True)
    count = [len(list(env_dir.glob("*.txt")))]

    def keep(envelope):
        n = count[0]
        count[0] += 1
        (env_dir / f"{n:04d}.txt").write_bytes(envelope.serialize())

    class KeepAndSend(HttpTransport):
        def capture_envelope(self, envelope):
            keep(envelope)
            super().capture_envelope(envelope)

    class KeepOnly(Transport):
        def capture_envelope(self, envelope):
            keep(envelope)
    dsn = "https://0000@o0.ingest.sentry.invalid/0" if args.local_sentry else os.environ.get("SENTRY_DSN")
    if not dsn:
        sys.exit("no SENTRY_DSN")
    sentry_sdk.init(dsn=dsn, transport=KeepOnly if args.local_sentry else KeepAndSend, traces_sample_rate=1.0,
                    data_collection={"user_info": False, "stack_frame_variables": False, "frame_context_lines": 0},
                    server_name="lumen-bench", environment="challenge", release="lumen-bench@0.1")
    mismatches = 0
    for row in rows:
        run_dir = harness.RUNS / row["run"]
        a = rebuilt(run_dir, row)
        same = (all(a[k] == row[k] for k in ("model_calls", "tool_calls", "tokens_in", "tokens_out", "right", "re_reads"))
                and abs(a["latency_s"] - row["latency_s"]) < 0.02)
        if not same:
            mismatches += 1
            print(f"MISMATCH {row['run']}: rebuilt {[a[k] for k in ('model_calls', 'tool_calls', 'tokens_in', 'tokens_out', 'right')]}"
                  f" vs record {[row[k] for k in ('model_calls', 'tool_calls', 'tokens_in', 'tokens_out', 'right')]}", flush=True)
            continue
        harness.to_sentry(row["run"], a)
        sentry_sdk.flush(timeout=10)
    sentry_sdk.flush(timeout=30)
    sentry_sdk.get_client().close(timeout=30)
    print(f"replayed {len(rows) - mismatches} of {len(rows)} runs; mismatches {mismatches}; envelopes {count[0]}", flush=True)


if __name__ == "__main__":
    main()
