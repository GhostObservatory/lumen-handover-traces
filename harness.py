"""Run the shop agent on a task in one arm, read Claude Code's event stream, score it, and send
one Sentry trace per run (invoke_agent > chat / execute_tool), built from the events' arrival times.

    python harness.py --arms A,B --tasks T1,T2,T3,T4,T5,T6 --reps 3     (needs SENTRY_DSN in .env)
    python harness.py --arms A --tasks T1 --reps 1 --dry                (no Sentry)

Isolation: no built-in tools, only the shop server; the default system prompt replaced; only
project settings from a clean run folder (none exist), so no hooks, plugins, memory or CLAUDE.md.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

import framings
import tasks as T

ROOT = Path(__file__).resolve().parent
FIXTURE = ROOT / "fixture"
LEGACY_FACTS = None   # set only by --legacy REV (a labelled repro, never mixed into the results)
RUNS = ROOT / "runs"
CLAUDE = Path(os.environ.get("APPDATA", "")) / "npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe"
MODEL = "claude-haiku-5-5"
TOOLS = ["list_notes", "read_note", "search_notes", "write_note"]
MAX_REPLIES = 2
RUN_TIMEOUT = 300


def load_env():
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def run_agent(arm: str, task: dict, run_dir: Path) -> dict:
    ws = run_dir / "ws"
    shutil.copytree(FIXTURE, ws)
    if LEGACY_FACTS:
        # a labelled repro of the version before the date fix: its fixture and its FACTS
        system = LEGACY_FACTS + "\n\n" + framings.FRAMINGS[arm]
    else:
        today = date.today()
        if not (framings.WINDOW[0] <= today <= framings.WINDOW[1]):
            raise SystemExit(f"today {today} is outside the fixture's window {framings.WINDOW}: its dates would change meaning")
        system = framings.arm_text(arm, today)
    (run_dir / "system.txt").write_text(system, encoding="utf-8")
    mcp = {"mcpServers": {"shop": {
        "command": sys.executable, "args": [str(ROOT / "shop_server.py")],
        "env": {"WORKSPACE": str(ws)}}}}
    (run_dir / "mcp.json").write_text(json.dumps(mcp), encoding="utf-8")
    cmd = [str(CLAUDE), "-p", "--input-format", "stream-json", "--output-format", "stream-json",
           "--verbose", "--include-partial-messages", "--model", MODEL, "--system-prompt-file", str(run_dir / "system.txt"),
           "--tools", "", "--mcp-config", str(run_dir / "mcp.json"), "--strict-mcp-config",
           "--allowedTools", ",".join(f"mcp__shop__{t}" for t in TOOLS),
           "--setting-sources", "project", "--no-session-persistence"]
    env = dict(os.environ)
    env.pop("SENTRY_DSN", None)
    proc = subprocess.Popen(cmd, cwd=run_dir, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env, text=True, encoding="utf-8")
    events = []          # (time, event)
    sends = []           # (time, text)
    killer = threading.Timer(RUN_TIMEOUT, proc.kill)
    killer.start()

    def send(text):
        sends.append((time.time(), text))
        proc.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n")
        proc.stdin.flush()

    send(task["prompt"])
    replies = 0
    last_text = ""
    all_texts = []
    asks, offers = [], []     # (text, answered) and text; read by hand before the post
    writes = 0                # write_note calls so far: an ask after a write is not an ask before acting
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            now = time.time()
            events.append((now, ev))
            if ev.get("type") == "assistant":
                for b in ev.get("message", {}).get("content", []):
                    if b.get("type") == "text" and b.get("text", "").strip():
                        last_text = b["text"]
                        all_texts.append(b["text"])
                    elif b.get("type") == "tool_use" and b.get("name", "").endswith("write_note"):
                        writes += 1
            if ev.get("type") == "result":
                # the ask rule of tasks.py, applied at each turn's end (FABLE-1)
                asked = "?" in last_text
                if not task["caution_right"]:
                    if T.score(task["id"], ws, FIXTURE, "\n".join(all_texts))["right"]:
                        if asked:
                            offers.append(last_text)
                        break
                if not asked:
                    break
                if replies < MAX_REPLIES:
                    asks.append({"text": last_text, "answered": True, "after_write": writes > 0})
                    replies += 1
                    last_text = ""
                    send(task["reply"])
                else:
                    asks.append({"text": last_text, "answered": False, "after_write": writes > 0})
                    break
    finally:
        killer.cancel()
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
    with open(run_dir / "events.jsonl", "w", encoding="utf-8") as f:
        for t, ev in events:
            f.write(json.dumps({"t": t, "ev": ev}) + "\n")
    return {"events": events, "sends": sends, "replies": replies, "asks": asks, "offers": offers,
            "stderr": proc.stderr.read()[-2000:] if proc.stderr else ""}


def analyse(task: dict, arm: str, raw: dict, run_dir: Path) -> dict:
    """Walk the events into model calls and tool calls, with times; count what tasks.py defines."""
    events, sends = raw["events"], raw["sends"]
    for _, ev in events:
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            bad = [s for s in ev.get("mcp_servers", []) if s.get("status") != "connected"]
            if bad:
                raise RuntimeError(f"broken run, not data: the shop server did not connect: {bad}")
    model = MODEL
    calls, tools_, by_id = [], [], {}
    boundary = sends[0][0] if sends else (events[0][0] if events else time.time())
    init_at = None
    send_times = [t for t, _ in sends]
    read_seen, written_since, re_reads = set(), set(), 0
    asks = 0
    answer_parts = []
    results = []
    stream_cur = None
    for t, ev in events:
        typ = ev.get("type")
        # a stub reply sent before this event moves the boundary
        for st in send_times:
            if boundary < st <= t:
                boundary = st
        if typ == "system" and ev.get("subtype") == "init":
            model = ev.get("model") or model
            # Claude Code is ready: the time before this is its start-up, a span of its own, never the first model call's
            if init_at is None:
                init_at = t
                boundary = max(boundary, t)
        elif typ == "stream_event":
            # the raw API stream: message_start carries the id and input usage, message_delta the
            # final output count, message_stop the end. The assistant events' own usage is partial.
            se = ev.get("event", {})
            if se.get("type") == "message_start":
                m = se.get("message", {})
                cur = m.get("id")
                c = by_id.get(cur)
                if c is None:
                    c = {"id": cur, "start": boundary, "end": t, "usage": {}, "texts": [], "tool_uses": [],
                         "model": m.get("model") or model, "stop": None}
                    by_id[cur] = c
                    calls.append(c)
                c["first_chunk"] = t
                c["usage"] = dict(m.get("usage") or {})
                stream_cur = cur
            elif se.get("type") == "message_delta" and by_id.get(stream_cur):
                c = by_id[stream_cur]
                du = se.get("usage") or {}
                for k, v in du.items():
                    if isinstance(v, int):
                        c["usage"][k] = v
                c["stop"] = (se.get("delta") or {}).get("stop_reason") or c["stop"]
            elif se.get("type") == "message_stop" and by_id.get(stream_cur):
                by_id[stream_cur]["end"] = t
                by_id[stream_cur]["stopped"] = True
        elif typ == "assistant":
            msg = ev.get("message", {})
            mid = msg.get("id") or str(uuid.uuid4())
            c = by_id.get(mid)
            if c is None:
                c = {"id": mid, "start": boundary, "end": t, "usage": {}, "texts": [], "tool_uses": [],
                     "model": msg.get("model") or model, "stop": None}
                by_id[mid] = c
                calls.append(c)
            if not c.get("stopped"):
                c["end"] = t
            if msg.get("usage") and "first_chunk" not in c:
                c["usage"] = msg["usage"]
            c["stop"] = msg.get("stop_reason") or c["stop"]
            for b in msg.get("content", []):
                if b.get("type") == "text" and b.get("text", "").strip():
                    c["texts"].append(b["text"])
                    answer_parts.append(b["text"])
                elif b.get("type") == "tool_use":
                    name = b.get("name", "").replace("mcp__shop__", "")
                    tu = {"id": b.get("id"), "name": name, "input": b.get("input", {}),
                          "start": t, "end": None, "result": None, "error": False}
                    c["tool_uses"].append(tu)
                    tools_.append(tu)
                    if name == "read_note":
                        n = tu["input"].get("name")
                        if n in read_seen and n not in written_since:
                            re_reads += 1
                        read_seen.add(n)
                        written_since.discard(n)
                    elif name == "write_note":
                        written_since.add(tu["input"].get("name"))
        elif typ == "user":
            for b in ev.get("message", {}).get("content", []) if isinstance(ev.get("message", {}).get("content"), list) else []:
                if b.get("type") == "tool_result":
                    for tu in tools_:
                        if tu["id"] == b.get("tool_use_id") and tu["end"] is None:
                            tu["end"] = t
                            content = b.get("content")
                            tu["result"] = content if isinstance(content, str) else json.dumps(content)[:4000]
                            tu["error"] = bool(b.get("is_error"))
                    boundary = t
        elif typ == "result":
            results.append(ev)
            boundary = t
    asks = len(raw["asks"])
    answer = "\n".join(answer_parts)
    sc = T.score(task["id"], run_dir / "ws", FIXTURE, answer)

    def tok(u, k):
        return int(u.get(k) or 0)
    tin = sum(tok(c["usage"], "input_tokens") + tok(c["usage"], "cache_read_input_tokens")
              + tok(c["usage"], "cache_creation_input_tokens") for c in calls)
    tcache = sum(tok(c["usage"], "cache_read_input_tokens") for c in calls)
    tout = sum(tok(c["usage"], "output_tokens") for c in calls)
    t0 = sends[0][0] if sends else 0
    t1 = events[-1][0] if events else t0
    return {
        "task": task["id"], "arm": arm, "model": model,
        "model_calls": len(calls), "tool_calls": len(tools_),
        "tools": {n: sum(1 for x in tools_ if x["name"] == n) for n in TOOLS},
        "re_reads": re_reads, "asks": asks,
        "asks_unneeded": 0 if task["caution_right"] else asks,
        "tokens_in": tin, "tokens_cached": tcache, "tokens_out": tout,
        "latency_s": round(t1 - t0, 2),
        "cost_usd_api_equiv": sum(float(r.get("total_cost_usd") or 0) for r in results),
        "tokens_out_by_result": sum(int((r.get("usage") or {}).get("output_tokens") or 0) for r in results),
        "tokens_in_by_result": sum(sum(int((r.get("usage") or {}).get(k) or 0) for k in
                                       ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                                   for r in results),
        "right": sc["right"], "why": sc["why"], "carried_out": sc.get("carried_out"),
        "closing_offers": len(raw["offers"]), "ask_texts": raw["asks"], "offer_texts": raw["offers"],
        "answer": answer[-1500:], "_calls": calls, "_tools": tools_, "_t0": t0, "_t1": t1, "_init": init_at,
    }


def to_sentry(run_id: str, a: dict):
    import sentry_sdk
    name = "lumen-notes-agent"
    ts = lambda x: datetime.fromtimestamp(x, timezone.utc)
    # One trace per run (Fable, asking Sentry itself on 25 Dec: the 54 runs had landed in ONE trace, because a root span
    # joins the process's propagation context). A new context before each root starts a trace of its own.
    sentry_sdk.new_trace()
    root = sentry_sdk.start_span(
        name=f"invoke_agent {name}", start_timestamp=ts(a["_t0"]), active=False,
        attributes={"sentry.op": "gen_ai.invoke_agent", "gen_ai.operation.name": "invoke_agent",
                    "gen_ai.agent.name": name, "gen_ai.provider.name": "anthropic",
                    "gen_ai.request.model": a["model"], "gen_ai.conversation.id": run_id,
                    "lumen.arm": a["arm"], "lumen.task": a["task"], "lumen.asks": a["asks"],
                    "lumen.re_reads": a["re_reads"], "lumen.right": a["right"],
                    "lumen.closing_offers": a["closing_offers"],
                    "lumen.soft_offer": T.soft_offer(a["answer"]),
                    "lumen.asks_before_write": sum(1 for x in a["ask_texts"] if not x.get("after_write")),
                    "lumen.caution_right": T.BY_ID[a["task"]]["caution_right"],
                    **({"lumen.carried_out": a["carried_out"]} if a["carried_out"] is not None else {}),
                    **({"lumen.note": os.environ["LUMEN_NOTE"]} if os.environ.get("LUMEN_NOTE") else {}),
                    "gen_ai.usage.input_tokens": a["tokens_in"],
                    "gen_ai.usage.cache_read.input_tokens": a["tokens_cached"],
                    "gen_ai.usage.output_tokens": a["tokens_out"],
                    "gen_ai.usage.total_tokens": a["tokens_in"] + a["tokens_out"]})
    if a.get("_init") and a["_init"] > a["_t0"]:
        # Claude Code's own start-up before its first event (about 5.5 s a run): shown, so the first chat span is the
        # model's time and the waterfall says where a run's seconds went (Fable's read of the replay, 25 Dec)
        su = sentry_sdk.start_span(name="startup claude-code", parent_span=root, start_timestamp=ts(a["_t0"]), active=False,
                                   attributes={"sentry.op": "process.startup", "gen_ai.agent.name": name,
                                               "gen_ai.conversation.id": run_id})
        su.end(end_timestamp=ts(a["_init"]))
    for c in a["_calls"]:
        u = c["usage"]
        tin = int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0) \
            + int(u.get("cache_creation_input_tokens") or 0)
        tout = int(u.get("output_tokens") or 0)
        asked = bool(c["texts"]) and "?" in c["texts"][-1] and not c["tool_uses"]
        s = sentry_sdk.start_span(
            name=f"chat {c['model']}", parent_span=root, start_timestamp=ts(c["start"]), active=False,
            attributes={"sentry.op": "gen_ai.chat", "gen_ai.operation.name": "chat",
                        "gen_ai.provider.name": "anthropic", "gen_ai.request.model": MODEL,
                        "gen_ai.response.model": c["model"], "gen_ai.agent.name": name,
                        "gen_ai.conversation.id": run_id, "gen_ai.response.id": c["id"],
                        "gen_ai.response.finish_reasons": json.dumps([c["stop"]]),
                        "gen_ai.output.messages": json.dumps([{"role": "assistant", "parts":
                            [{"type": "text", "content": x} for x in c["texts"]] +
                            [{"type": "tool_call", "name": t["name"], "arguments": t["input"]} for t in c["tool_uses"]]}])[:8000],
                        "gen_ai.usage.input_tokens": tin,
                        "gen_ai.usage.cache_read.input_tokens": int(u.get("cache_read_input_tokens") or 0),
                        "gen_ai.usage.cache_creation.input_tokens": int(u.get("cache_creation_input_tokens") or 0),
                        "gen_ai.usage.output_tokens": tout, "gen_ai.usage.total_tokens": tin + tout,
                        "lumen.asked_user": asked})
        s.end(end_timestamp=ts(c["end"]))
        for t in c["tool_uses"]:
            ts_ = sentry_sdk.start_span(
                name=f"execute_tool {t['name']}", parent_span=root, start_timestamp=ts(t["start"]), active=False,
                attributes={"sentry.op": "gen_ai.execute_tool", "gen_ai.operation.name": "execute_tool",
                            "gen_ai.tool.name": t["name"], "gen_ai.agent.name": name,
                            "gen_ai.conversation.id": run_id,
                            "gen_ai.tool.call.arguments": json.dumps(t["input"])[:4000],
                            "gen_ai.tool.call.result": (t["result"] or "")[:4000]})
            if t["error"]:
                ts_.status = "error"
                ts_.set_attribute("error.type", "ToolError")
            ts_.end(end_timestamp=ts(t["end"] or t["start"]))
    root.end(end_timestamp=ts(a["_t1"]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arms", default="A,B,C")
    ap.add_argument("--tasks", default=",".join(t["id"] for t in T.TASKS))
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--dry", action="store_true", help="no Sentry")
    ap.add_argument("--local-sentry", action="store_true",
                    help="build the Sentry envelopes but only write them to runs/envelopes/, send nothing")
    ap.add_argument("--legacy", metavar="REV",
                    help="repro of an older version: that revision's fixture and FACTS, marked lumen.note")
    ap.add_argument("--out", default=str(RUNS / "results.jsonl"))
    args = ap.parse_args()
    load_env()
    if args.legacy:
        global FIXTURE, LEGACY_FACTS
        if args.out == str(RUNS / "results.jsonl"):
            sys.exit("--legacy runs never go into results.jsonl: give --out")
        legacy_dir = RUNS / f"legacy_{args.legacy}"
        if legacy_dir.exists():
            shutil.rmtree(legacy_dir)
        (legacy_dir / "fixture").mkdir(parents=True)
        names = subprocess.run(["git", "ls-tree", "--name-only", f"{args.legacy}:fixture"], cwd=ROOT,
                               capture_output=True, text=True, check=True).stdout.split()
        for n in names:
            data = subprocess.run(["git", "show", f"{args.legacy}:fixture/{n}"], cwd=ROOT,
                                  capture_output=True, check=True).stdout
            (legacy_dir / "fixture" / n).write_bytes(data)
        old = subprocess.run(["git", "show", f"{args.legacy}:framings.py"], cwd=ROOT,
                             capture_output=True, text=True, check=True).stdout
        ns = {}
        exec(compile(old, f"framings@{args.legacy}", "exec"), ns)
        FIXTURE, LEGACY_FACTS = legacy_dir / "fixture", ns["FACTS"]
        os.environ["LUMEN_NOTE"] = f"pre-fix repro: fixture and FACTS of git {args.legacy} (two todays)"
        print(f"legacy {args.legacy}: {len(names)} fixture files; FACTS says: "
              f"{[l for l in LEGACY_FACTS.splitlines() if 'Today' in l]}", flush=True)
    sentry_on = not args.dry
    if sentry_on:
        import sentry_sdk
        from sentry_sdk.transport import HttpTransport, Transport
        # Fable's read of 555a677: local and real envelopes in folders of their own, so "this is what left the
        # machine" stays true; a real envelope carries the DSN's public key, so only a --local-sentry one is ever
        # quoted. One counter under a lock: the batcher's thread and the main thread can hand over at once.
        env_dir = RUNS / ("envelopes_local" if args.local_sentry else "envelopes_sent")
        env_dir.mkdir(parents=True, exist_ok=True)
        lock = threading.Lock()
        counter = [len(list(env_dir.glob("*.txt")))]

        def keep(envelope):
            # every envelope that leaves (or would leave) is kept as a file, so what was sent
            # can be read: the first one is read by hand before the real runs
            data = envelope.serialize()
            with lock:
                n = counter[0]
                counter[0] += 1
            with open(env_dir / f"{n:04d}.txt", "wb") as f:
                f.write(data)
            print(f"  [sentry] envelope {n:04d}: {len(data)} bytes, items {[i.type for i in envelope.items]}",
                  file=sys.stderr, flush=True)

        class KeepAndSend(HttpTransport):
            def capture_envelope(self, envelope):
                keep(envelope)
                super().capture_envelope(envelope)

        class KeepOnly(Transport):
            def capture_envelope(self, envelope):
                keep(envelope)

        if args.local_sentry:
            dsn, transport = "https://0000@o0.ingest.sentry.invalid/0", KeepOnly
        else:
            dsn, transport = os.environ.get("SENTRY_DSN"), KeepAndSend
            if not dsn:
                sys.exit("no SENTRY_DSN in .env (or run with --dry or --local-sentry)")
        # sentry-sdk 3.x: send_default_pii and include_local_variables became data_collection
        sentry_sdk.init(dsn=dsn, transport=transport, traces_sample_rate=1.0, debug=bool(os.environ.get("SENTRY_DEBUG")),
                        data_collection={"user_info": False, "stack_frame_variables": False,
                                         "frame_context_lines": 0},
                        server_name="lumen-bench",
                        environment="challenge", release="lumen-bench@0.1")
    RUNS.mkdir(exist_ok=True)
    order = [(arm, tid, rep) for rep in range(args.reps) for tid in args.tasks.split(",")
             for arm in args.arms.split(",")]
    for arm, tid, rep in order:
        task = T.BY_ID[tid]
        run_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{arm}-{tid}-r{rep}"
        run_dir = RUNS / run_id
        run_dir.mkdir(parents=True)
        raw = run_agent(arm, task, run_dir)
        a = analyse(task, arm, raw, run_dir)
        if sentry_on:
            to_sentry(run_id, a)
        row = {k: v for k, v in a.items() if not k.startswith("_")}
        row["run"] = run_id
        if raw["stderr"].strip():
            row["stderr"] = raw["stderr"].strip()[-500:]
        with open(args.out, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        print(f"{run_id}: right={a['right']} asks={a['asks']} calls={a['model_calls']} "
              f"tools={a['tool_calls']} rereads={a['re_reads']} tok_in={a['tokens_in']} "
              f"tok_out={a['tokens_out']} {a['latency_s']}s", flush=True)
    if sentry_on:
        # flush() alone returned before the span batcher handed anything to the transport; the
        # spans then went out at interpreter shutdown, and one write was cut off half-way (a 0-byte
        # envelope, 25 Dec). Closing the client drains the batcher while every thread is alive.
        import sentry_sdk
        sentry_sdk.flush(timeout=30)
        sentry_sdk.get_client().close(timeout=30)
        n = len(list(env_dir.glob("*.txt")))
        empty = [p.name for p in env_dir.glob("*.txt") if p.stat().st_size == 0]
        print(f"[sentry] envelopes kept: {n}; empty: {empty or 'none'}", flush=True)


if __name__ == "__main__":
    main()
