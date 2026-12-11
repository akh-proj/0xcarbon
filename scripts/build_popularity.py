"""Yearly page views per destination: how many people look the place up.

Two counts, twelve complete months, user agents only:
  voyage_views.json  English Wikivoyage, the travel guide
  wiki_views.json    English Wikipedia, the encyclopedia article (the stronger,
                     steadier signal; the rankings use this one)


A guide existing says somebody wrote one; how often it is read says whether
travellers go. Used by compute_rankings to prefer the places people actually
visit (Maspalomas over Safaga) and, within one area, the town people know
(Barcelona over Mataro). Source: the Wikimedia pageviews API, user agents
only, twelve complete months. Writes data/raw/wikidata/voyage_views.json.

    python scripts/build_popularity.py
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parent.parent
WD = ROOT / "data" / "raw" / "wikidata"
OUT = WD / "voyage_views.json"
UA = {"User-Agent": "0xcarbon-dataset-builder/0.1 (+https://0xcarbon.com; hello@0xcarbon.com)"}
START, END = "2025090100", "2026083100"
API = ("https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/"
       "{p}/all-access/user/{t}/monthly/" + START + "/" + END)
WIKI_OUT = WD / "wiki_views.json"


def views(title: str, project: str = "en.wikivoyage"):
    for attempt in range(4):
        try:
            r = requests.get(API.format(p=project, t=quote(title.replace(" ", "_"), safe="")), headers=UA, timeout=30)
            if r.status_code == 404:
                return 0
            if r.status_code == 200:
                return sum(i["views"] for i in r.json().get("items", []))
        except requests.exceptions.RequestException:
            pass
        time.sleep(3 * (attempt + 1))
    return None


def main() -> int:
    wd = json.loads((WD / "by_geonames.json").read_text(encoding="utf-8"))
    have = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    titles = sorted({v["voyage"] for v in wd.values() if v.get("voyage")} - set(have))
    print(f"{len(titles):,} guides to count")
    with ThreadPoolExecutor(max_workers=6) as pool:
        for n, (t, v) in enumerate(zip(titles, pool.map(views, titles)), 1):
            if v is not None:
                have[t] = v
            if n % 300 == 0:
                OUT.write_text(json.dumps(have, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
                print(f"  {n:,}/{len(titles):,}")
    OUT.write_text(json.dumps(have, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
    print(f"counted {len(have):,} guides")

    # Wikipedia, keyed by GeoNames ID. Where the Wikidata join found no article
    # (a GeoNames ID on a statistical item), the guide's own title - before any
    # "/District" part - is usually the article's.
    wv = json.loads(WIKI_OUT.read_text(encoding="utf-8")) if WIKI_OUT.exists() else {}
    want = {g: (v.get("wiki") or v["voyage"].split("/")[0]) for g, v in wd.items()
            if v.get("voyage") and g not in wv}
    print(f"{len(want):,} Wikipedia articles to count")
    items = sorted(want.items())
    with ThreadPoolExecutor(max_workers=6) as pool:
        for n, ((g, t), v) in enumerate(zip(items, pool.map(lambda x: views(x[1], "en.wikipedia"), items)), 1):
            if v is not None:
                wv[g] = {"title": t, "views": v}
            if n % 300 == 0:
                WIKI_OUT.write_text(json.dumps(wv, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
                print(f"  {n:,}/{len(items):,}")
    WIKI_OUT.write_text(json.dumps(wv, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
    print(f"counted {len(wv):,} articles")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
