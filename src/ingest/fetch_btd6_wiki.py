"""Fetch exact BTD6 Banana Farm stats from the Bloons Wiki MediaWiki API.

Caches raw API JSON snapshots in data/raw/btd6_wiki/ so every stat in
data/btd6_hard.json is traceable to a primary wiki revision.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = ROOT / "data" / "raw" / "btd6_wiki"

PAGES = [
    "Banana Farm (BTD6)",
    "Increased Production (BTD6)",
    "Greater Production (BTD6)",
    "Banana Plantation (BTD6)",
    "Banana Research Facility (BTD6)",
    "Banana Central (BTD6)",
    "Long Life Bananas (BTD6)",
    "Valuable Bananas (BTD6)",
    "Monkey Bank (BTD6)",
    "IMF Loan (BTD6)",
    "Monkey-Nomics (BTD6)",
    "EZ Collect (BTD6)",
    "Banana Salvage (BTD6)",
    "Marketplace (BTD6)",
    "Central Market (BTD6)",
    "Monkey Wall Street (BTD6)",
    "Banana Farmer",
]

ENDPOINTS = [
    "https://www.bloonswiki.com/api.php",
    "https://bloons.fandom.com/api.php",
]


def fetch_page(client: httpx.Client, title: str) -> tuple[str, dict]:
    params = {
        "action": "query",
        "prop": "revisions",
        "rvprop": "ids|timestamp|content",
        "rvslots": "main",
        "titles": title,
        "redirects": 1,
        "format": "json",
    }
    last_err: Exception | None = None
    for endpoint in ENDPOINTS:
        try:
            resp = client.get(endpoint, params=params, timeout=30.0)
            resp.raise_for_status()
            data = resp.json()
            pages = data.get("query", {}).get("pages", {})
            if pages and not any("missing" in p for p in pages.values()):
                return endpoint, data
        except Exception as exc:  # noqa: BLE001
            last_err = exc
    raise RuntimeError(f"Failed to fetch {title!r}: {last_err}")


def main() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    records = []
    with httpx.Client(
        headers={"User-Agent": "banana-economics/0.1 (research dataset builder)"},
        follow_redirects=True,
    ) as client:
        for title in PAGES:
            endpoint, data = fetch_page(client, title)
            slug = title.lower().replace(" ", "_").replace("(", "").replace(")", "")
            out_path = RAW_DIR / f"{slug}.json"
            payload = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
            out_path.write_bytes(payload)
            page_obj = next(iter(data["query"]["pages"].values()))
            rev = page_obj["revisions"][0]
            records.append(
                {
                    "title": title,
                    "resolved_title": page_obj.get("title"),
                    "source": endpoint,
                    "revid": rev.get("revid"),
                    "rev_timestamp": rev.get("timestamp"),
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                    "file": str(out_path.relative_to(ROOT)),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                }
            )
            print(f"OK  {title} -> {endpoint} (rev {rev.get('revid')})")

    index_path = RAW_DIR / "index.json"
    index_path.write_text(json.dumps(records, indent=2), encoding="utf-8")
    print(f"Wrote {index_path} ({len(records)} pages)")


if __name__ == "__main__":
    main()
