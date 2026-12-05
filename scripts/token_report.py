#!/usr/bin/env python3
"""Summarize Claude Code token usage from local transcripts without reading message text.

Usage: python3 scripts/token_report.py [--compare YYYY-MM-DDTHH:MM:SSZ] [--json]
Only top-level sessions for this workspace are counted. Assistant message IDs are
deduplicated because a single API response appears in several transcript rows.
"""
import argparse
import datetime as dt
import json
from pathlib import Path
import re
import statistics

ROOT = Path(__file__).resolve().parents[1]
TRANSCRIPTS = Path.home() / ".claude" / "projects" / ("-" + str(ROOT).strip("/").replace("/", "-"))
FIELDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
TICKET = re.compile(r"\bMSOF-\d+\b", re.I)


def session(path):
    seen = set()
    totals = {key: 0 for key in FIELDS}
    contexts = []
    thinking = 0
    models = {}
    ticket_chunks = {}
    active_ticket = None
    first = None
    try:
        with path.open(encoding="utf-8", errors="replace") as source:
            for line in source:
                if '"usage"' not in line and '"user"' not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("type") == "user" and not event.get("isMeta") and not event.get("isCompactSummary"):
                    content = (event.get("message") or {}).get("content")
                    if isinstance(content, str):
                        found = {t.upper() for t in TICKET.findall(content)}
                        active_ticket = next(iter(found)) if len(found) == 1 else None
                    continue
                if event.get("type") != "assistant":
                    continue
                message = event.get("message")
                if not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
                    continue
                mid = message.get("id")
                if not mid or mid in seen:
                    continue
                seen.add(mid)
                stamp = event.get("timestamp", "")
                if stamp and (first is None or stamp < first):
                    first = stamp
                usage = message["usage"]
                for key in FIELDS:
                    totals[key] += usage.get(key, 0) or 0
                thought = (usage.get("output_tokens_details") or {}).get("thinking_tokens", 0) or 0
                thinking += thought
                model = message.get("model") or "unknown"
                model_totals = models.setdefault(model, {key: 0 for key in FIELDS})
                for key in FIELDS:
                    model_totals[key] += usage.get(key, 0) or 0
                context = sum(usage.get(key, 0) or 0 for key in FIELDS[:3])
                contexts.append(context)
                if active_ticket:
                    chunk = ticket_chunks.setdefault(active_ticket, {"totals": {key: 0 for key in FIELDS},
                                                               "contexts": [], "thinking_tokens": 0, "models": {}})
                    for key in FIELDS:
                        chunk["totals"][key] += usage.get(key, 0) or 0
                    chunk["contexts"].append(context)
                    chunk["thinking_tokens"] += thought
                    by_model = chunk["models"].setdefault(model, {key: 0 for key in FIELDS})
                    for key in FIELDS:
                        by_model[key] += usage.get(key, 0) or 0
    except OSError:
        return None
    if not contexts or not first:
        return None
    return {"started_at": first, "requests": len(contexts), "totals": totals, "contexts": contexts,
            "thinking_tokens": thinking, "models": models, "ticket_chunks": ticket_chunks}


def summarize(sessions):
    contexts = [n for s in sessions for n in s["contexts"]]
    totals = {key: sum(s["totals"][key] for s in sessions) for key in FIELDS}
    inputs = sum(totals[key] for key in FIELDS[:3])
    return {
        "sessions": len(sessions),
        "requests": len(contexts),
        "tokens": totals,
        "total_input_tokens": inputs,
        "total_tokens": inputs + totals["output_tokens"],
        "cached_input_share_pct": round(100 * totals["cache_read_input_tokens"] / inputs, 1) if inputs else 0,
        "median_context_tokens": round(statistics.median(contexts)) if contexts else 0,
        "requests_over_160k_pct": round(100 * sum(n >= 160000 for n in contexts) / len(contexts), 1) if contexts else 0,
        "input_tokens_per_request": round(inputs / len(contexts)) if contexts else 0,
        "thinking_tokens": sum(s.get("thinking_tokens", 0) for s in sessions),
        "models": {model: {key: sum(s.get("models", {}).get(model, {}).get(key, 0) for s in sessions)
                           for key in FIELDS}
                   for model in sorted({m for s in sessions for m in s.get("models", {})})},
    }


def ticket_summary(sessions):
    """Attribute requests only after a user prompt containing exactly one MSOF ticket."""
    grouped = {}
    unattributed = 0
    for s in sessions:
        chunks = s.get("ticket_chunks", {})
        unattributed += s["requests"] - sum(len(x["contexts"]) for x in chunks.values())
        for ticket, chunk in chunks.items():
            grouped.setdefault(ticket, []).append(chunk)
    snapshots = ROOT / "memory" / "snapshots"
    result = {}
    for ticket, items in sorted(grouped.items()):
        summary = summarize(items)
        try:
            snapshot = json.loads((snapshots / f"{ticket}.json").read_text())
            summary["closed_snapshot"] = snapshot.get("mode") == "closing"
        except (OSError, ValueError):
            summary["closed_snapshot"] = False
        result[ticket] = summary
    return {"tickets": result, "unattributed_requests": unattributed}


def utc_time(value):
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare", metavar="ISO-TIME", help="compare sessions started before/after this UTC date or timestamp")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--tickets", action="store_true", help="show conservative per-ticket totals and closed snapshots")
    parser.add_argument("--transcripts", type=Path, default=TRANSCRIPTS, help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        cutoff = utc_time(args.compare) if args.compare else None
    except ValueError:
        parser.error("--compare requires an ISO date or timestamp")
    sessions = [s for path in sorted(args.transcripts.glob("*.jsonl")) if (s := session(path))]
    report = {"all": summarize(sessions)}
    if args.tickets:
        report["by_ticket"] = ticket_summary(sessions)
    if cutoff:
        report["before"] = summarize([s for s in sessions if utc_time(s["started_at"]) < cutoff])
        report["after"] = summarize([s for s in sessions if utc_time(s["started_at"]) >= cutoff])
        report["cutoff"] = cutoff.isoformat()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for label in ("before", "after") if cutoff else ("all",):
            r = report[label]
            print(f"{label}: {r['sessions']} sesiones, {r['requests']} requests, "
                  f"{r['total_tokens']:,} tokens totales, {r['input_tokens_per_request']:,} input/request, "
                  f"{r['cached_input_share_pct']}% input cacheado, "
                  f"{r['requests_over_160k_pct']}% requests >=160k contexto")
        if args.tickets:
            for ticket, r in sorted(report["by_ticket"]["tickets"].items(),
                                    key=lambda item: -item[1]["total_tokens"]):
                print(f"{ticket}: {r['sessions']} sesiones, {r['total_tokens']:,} tokens, "
                      f"{r['thinking_tokens']:,} thinking, cierre={r['closed_snapshot']}")
            print(f"Sin atribuir: {report['by_ticket']['unattributed_requests']} requests")


if __name__ == "__main__":
    main()
