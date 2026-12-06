"""Summarise Vaani's latency log: where the time in slow replies goes.

Usage:
    .venv\\Scripts\\python.exe -m scripts.vaani_latency_report [--log PATH] [--last N]
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from services.vaani_agent.latency import DEFAULT_LOG_PATH


def _pct(values: list[int], q: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def _secs(ms: int) -> str:
    return f"{ms / 1000:.1f}s"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG_PATH)
    parser.add_argument("--last", type=int, default=0, help="only the last N turns (0 = all)")
    args = parser.parse_args()
    if not args.log.exists():
        raise SystemExit(f"No latency log yet at {args.log}. Chat with Vaani first.")

    turns, calls, tts = [], [], []
    for line in args.log.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        {"turn": turns, "llm_call": calls, "tts": tts}.get(row.get("event"), []).append(row)
    if args.last:
        turns = turns[-args.last:]
        first_ts = turns[0]["ts"] if turns else ""
        calls = [c for c in calls if c.get("ts", "") >= first_ts]

    print(f"Turns: {len(turns)}   Model calls: {len(calls)}\n")
    by_kind: dict[str, list[dict]] = defaultdict(list)
    for t in turns:
        by_kind[t.get("kind", "?")].append(t)
    for kind, rows in sorted(by_kind.items()):
        totals = [int(r.get("total_ms") or 0) for r in rows]
        print(f"{kind} turns ({len(rows)}): median {_secs(_pct(totals, .5))}, "
              f"p90 {_secs(_pct(totals, .9))}, slowest {_secs(max(totals))}")
        n = len(rows)
        print(f"  per turn on average: {sum(int(r.get('llm_calls') or 0) for r in rows) / n:.1f} model calls, "
              f"{sum(int(r.get('rounds') or 0) for r in rows) / n:.1f} rounds, "
              f"model {_secs(sum(int(r.get('llm_ms') or 0) for r in rows) // n)}, "
              f"tools {_secs(sum(int(r.get('tool_ms') or 0) for r in rows) // n)}, "
              f"spoken rewrite {_secs(sum(int(r.get('speech_ms') or 0) for r in rows) // n)}")
        with_fallback = sum(1 for r in rows if r.get("fallbacks"))
        instant = sum(1 for r in rows if r.get("instant"))
        print(f"  turns that hit a fallback: {with_fallback} of {n}; answered instantly without a model: {instant}\n")

    if args.last and turns:
        tts = [t for t in tts if t.get("ts", "") >= turns[0]["ts"]]
    if tts:
        values = [int(t.get("ms") or 0) for t in tts]
        print(f"Voice audio (text-to-speech) ({len(values)}): median {_secs(_pct(values, .5))}, "
              f"p90 {_secs(_pct(values, .9))}, failed {sum(1 for t in tts if not t.get('ok'))}\n")

    print("Model calls by model (answered):")
    per_model: dict[str, list[int]] = defaultdict(list)
    for c in calls:
        if c.get("ok"):
            per_model[c["model"]].append(int(c.get("model_ms") or c.get("ms") or 0))
    for model, values in sorted(per_model.items(), key=lambda kv: -len(kv[1])):
        print(f"  {model:34} {len(values):4} calls, median {_secs(_pct(values, .5))}, p90 {_secs(_pct(values, .9))}")

    failures = Counter((f["model"], f["kind"]) for c in calls for f in c.get("failed") or [])
    skipped = Counter(m for c in calls for m in c.get("skipped") or [])
    if failures:
        print("\nFailed attempts (model, reason):")
        for (model, kind), count in failures.most_common():
            print(f"  {model:34} {kind:13} {count}")
    if skipped:
        print("\nSkipped before calling (cooling down or out of token budget):")
        for model, count in skipped.most_common():
            print(f"  {model:34} {count}")

    slow = sorted(turns, key=lambda r: -int(r.get("total_ms") or 0))[:5]
    if slow:
        print("\nSlowest turns:")
        for r in slow:
            print(f"  {r['ts'][:19]} {r.get('kind')}: {_secs(int(r.get('total_ms') or 0))} | "
                  f"{r.get('llm_calls')} calls, {r.get('fallbacks')} fallbacks, models {', '.join(r.get('models') or [])}"
                  f" | tools {', '.join(t for t in r.get('tools_used') or [] if t) or '-'}")


if __name__ == "__main__":
    main()
