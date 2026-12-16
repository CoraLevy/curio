"""Command line: channels / fetch / serve / why."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone

from . import fetch, rank, serve, store


def cmd_channels(_args) -> int:
    cfg = store.config()
    resolved = []
    for url in cfg["sources"].get("youtube", []):
        print(f"· {url}")
        ch = fetch.resolve_channel(url)
        if ch:
            resolved.append(ch)
            print(f"  -> {ch['name']} ({ch['id']})")
    store.save_channels(resolved)
    print(f"\n{len(resolved)} channels saved to data/channels.json")
    return 0 if resolved else 1


def cmd_fetch(args) -> int:
    cfg = store.config()
    channels = store.channels()
    if not channels and cfg["sources"].get("youtube"):
        print("No channels resolved yet — running `channels` first.\n")
        cmd_channels(args)
        channels = store.channels()

    raw, report = fetch.fetch_all(cfg, channels)
    if not raw:
        print("Nothing fetched. Check your network and the feeds in config.json.")
        return 1

    candidates = rank.prepare(raw, cfg)
    store.save_pool(
        {
            "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "raw_count": len(raw),
            "sources": report,
            "candidates": candidates,
            "topics": cfg["topics"],
            "weights": cfg["weights"],
            "limits": cfg["limits"],
        },
        publish=args.publish,
    )
    feed = rank.build_feed(candidates, cfg, store.interests(), seed=args.seed, muted=store.muted())
    kept = {}
    for it in feed:
        kept[it["topic_name"]] = kept.get(it["topic_name"], 0) + 1
    print(f"\n{len(raw)} fetched -> {len(candidates)} candidates -> {len(feed)} in today's feed")
    for name, n in sorted(kept.items(), key=lambda x: -x[1]):
        print(f"  {n:>3}  {name}")
    dead = [r for r in report if not r["ok"]]
    newest = max((r["newest"] for r in report if r["newest"]), default=None)
    print(f"\nnewest item in the pool: {newest or 'unknown'}")
    if dead:
        print(f"{len(dead)} source(s) returned nothing:")
        for r in dead:
            print(f"  - {r['name']}: {r['error'] or 'empty'}")
    else:
        print(f"all {len(report)} sources answered")
    print("\nRun: python -m curio serve")
    return 0


def cmd_verify(args) -> int:
    """Check every configured feed before trusting it. A dead feed is silent otherwise."""
    cfg = store.config()
    urls = list(cfg["sources"].get("rss", []))
    if args.candidates:
        urls += cfg["sources"].get("rss_candidates", [])
    bad = 0
    print(f"checking {len(urls)} feeds\n")
    for url in urls:
        r = fetch.check_feed(url)
        mark = "ok  " if r["ok"] else "DEAD"
        extra = f"{r['items']:>3} items, newest {r['newest']}" if r["ok"] else r["why"]
        print(f"{mark}  {url}\n      {extra}")
        bad += 0 if r["ok"] else 1
    print(f"\n{len(urls) - bad}/{len(urls)} feeds answered")
    if bad:
        print("Remove the dead ones from config.json, or replace them.")
    return 1 if bad else 0


def cmd_sources(_args) -> int:
    """Health check: what each source returned, and how fresh it is."""
    pool = store.pool()
    report = pool.get("sources", [])
    if not report:
        print("No fetch recorded yet. Run: python -m curio fetch")
        return 1
    built = pool.get("built_at", "?")
    print(f"last fetch: {built}\n")
    print(f"{'source':<34}{'items':>6}{'newest':>13}   status")
    for r in sorted(report, key=lambda x: (x["ok"], x["count"])):
        status = "ok" if r["ok"] else f"FAILED — {r['error'] or 'empty'}"
        print(f"{r['name'][:33]:<34}{r['count']:>6}{str(r['newest'] or '-'):>13}   {status}")
    return 0


def cmd_serve(args) -> int:
    serve.run(port=args.port, open_browser=not args.no_browser, host=args.host)
    return 0


def cmd_why(args) -> int:
    pool = store.pool()
    for it in rank.build_feed(pool["candidates"], store.config(), store.interests(), muted=store.muted()):
        if it["id"].startswith(args.item_id):
            print(json.dumps(
                {"title": it["title"], "topic": it["topic_name"], "score": it["final_score"],
                 "parts": it["parts"], "reason": it["reason"]},
                ensure_ascii=False, indent=2))
            return 0
    print("item not found")
    return 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="curio", description="A personal learning feed from real sources.")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("channels", help="resolve the YouTube channels in config.json").set_defaults(fn=cmd_channels)

    f = sub.add_parser("fetch", help="fetch every source and rebuild today's feed")
    f.add_argument("--seed", type=int, default=None, help="fix the exploration noise, for reproducible runs")
    f.add_argument("--publish", action="store_true", help="also write docs/items.json for the static phone site")
    f.set_defaults(fn=cmd_fetch)

    v = sub.add_parser("verify", help="check every configured feed actually serves a feed")
    v.add_argument("--candidates", action="store_true", help="also check sources.rss_candidates")
    v.set_defaults(fn=cmd_verify)

    sub.add_parser("sources", help="per-source health and freshness from the last fetch").set_defaults(fn=cmd_sources)

    s = sub.add_parser("serve", help="serve the reader on localhost")
    s.add_argument("--port", type=int, default=8731)
    s.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to reach it from your phone on the same Wi-Fi")
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(fn=cmd_serve)

    w = sub.add_parser("why", help="print the score breakdown for one item id")
    w.add_argument("item_id")
    w.set_defaults(fn=cmd_why)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
