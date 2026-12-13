"""Continuous crypto news watch for the paper desk. Read-only, never trades.

One web search per cycle, rotating across the market topics the desk cares
about, then a ScaleDown summary appended to `docs/research/scaledown-news.md`.
The 30-minute cadence keeps the free OpenRouter search budget sustainable.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import time
from pathlib import Path

import scaledown_client
from app import market, websearch

ROOT = Path(__file__).resolve().parent.parent
NOTES = Path(os.environ.get("SCALEDOWN_NEWS_NOTES", ROOT.parent / "docs" / "research" / "scaledown-news.md")).expanduser()
QUERIES = [
    "bitcoin BTC crypto market news today",
    "ethereum ETH crypto market news today",
    "solana SOL crypto market news today",
    "crypto regulation SEC ETF news today",
    "crypto funding rates liquidations market",
    "macro dollar interest rates bitcoin news",
]


def run_once(index: int) -> None:
    query = QUERIES[index % len(QUERIES)]
    found = websearch.search(query)
    if found.failure or not found.pages:
        items = market._fetch_top_news(query)[:6]
        body = "Google News RSS (headlines only)\n" + "\n".join(
            f"- {item['title']} ({item['publisher']}, {item['publishedAt']}) {item['link']}"
            for item in items
        ) if items else "search failed: no RSS headlines or web pages"
    else:
        pages = found.pages
        text = "\n\n".join(
            f"{page.title}\n{page.url}\n{page.excerpt}" for page in pages[:6]
        )
        body = (
            scaledown_client.summarize(
                "Summarize these crypto market news excerpts for a paper trading desk. "
                "Keep figures, dates, names and caveats; do not add claims the excerpts "
                "do not support. No advice, no profit promise.\n\n" + text
            )
            or text[:2000]
        )
    NOTES.parent.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with NOTES.open("a") as handle:
        handle.write(f"\n## {stamp} — news\n\n**{query}**\n\n{body}\n")
    print(f"{stamp} {query}: {len(body)} chars -> {NOTES}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="trading.scaledown_news_watch")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=1800)
    args = parser.parse_args()
    index = 0
    while True:
        try:
            run_once(index)
        except Exception as exc:  # the loop must survive one bad search
            print(f"cycle failed: {type(exc).__name__}: {exc}")
        if args.once:
            return
        index += 1
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
