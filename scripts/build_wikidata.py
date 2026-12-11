"""Link every destination to Wikidata, for two facts the pipeline lacks.

1. Is it a travel destination? A place with its own English Wikivoyage article
   is one somebody has written a travel guide for. That separates Hurghada
   from Bilbeis, which exonym counts (the "fame" field) cannot: both have about
   thirty foreign names, and only one has hotels.
2. What does it look like? Wikidata's "image" (P18) is the photo the Wikidata
   community chose to represent the place, on Wikimedia Commons, under a free
   licence that scripts/build_images.py reads and checks file by file.

The join is on GeoNames ID (Wikidata property P1566), the same key the
dataset uses, so no name matching is involved.

    python scripts/build_wikidata.py      # writes data/raw/wikidata/by_geonames.json

Wikidata is CC0. Nothing here is copied into a page except the file name of
an image, which build_images.py resolves to its licence and author.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "raw" / "wikidata" / "by_geonames.json"
SPARQL = "https://query.wikidata.org/sparql"
UA = {"User-Agent": "0xcarbon-dataset-builder/0.1 (+https://0xcarbon.com; hello@0xcarbon.com)",
      "Accept": "application/sparql-results+json"}

QUERY = """
SELECT ?gn ?item ?img WHERE {
  VALUES ?gn { %s }
  ?item wdt:P1566 ?gn .
  OPTIONAL { ?item wdt:P18 ?img . }
}"""
API = "https://www.wikidata.org/w/api.php"


def sitelinks(qids: list) -> dict:
    """English Wikipedia and Wikivoyage titles for up to 50 items."""
    r = requests.get(API, params={"action": "wbgetentities", "ids": "|".join(qids),
                                  "props": "sitelinks", "sitefilter": "enwiki|enwikivoyage",
                                  "format": "json"}, headers=UA, timeout=60)
    r.raise_for_status()
    out = {}
    for q, e in r.json().get("entities", {}).items():
        sl = e.get("sitelinks", {})
        out[q] = {"wiki": sl.get("enwiki", {}).get("title"),
                  "voyage": sl.get("enwikivoyage", {}).get("title")}
    return out


VOYAGE_API = "https://en.wikivoyage.org/w/api.php"


def norm(name: str) -> str:
    import re, unicodedata
    name = re.sub(r"\s*\(.*?\)", "", name).replace("_", " ")
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", name).strip()


def voyage_near(d: dict) -> str | None:
    """A Wikivoyage guide within 15 km whose title is this place's name.

    Fallback for GeoNames IDs that Wikidata attaches only to a statistical
    "population centre" item, which has no articles (Santa Cruz de Tenerife,
    Malaga, Funchal). Name and position must both agree.
    """
    r = requests.get(VOYAGE_API, params={"action": "query", "list": "geosearch", "format": "json",
                                          "gscoord": f"{d['lat']}|{d['lon']}", "gsradius": 15000,
                                          "gslimit": 10}, headers=UA, timeout=30)
    if r.status_code != 200:
        return None
    want = norm(d["name"])
    for g in r.json().get("query", {}).get("geosearch", []):
        # A "City/District" subpage is a district guide, not the place's own:
        # "Barcelona/Eixample" normalised to "barcelona eixample" and passed the
        # prefix test below, so Barcelona, Madrid and Venice linked to one
        # district each (fixed 2026-10-09).
        if "/" in g["title"]:
            continue
        t = norm(g["title"])
        if t == want or (len(want) >= 5 and (t.startswith(want + " ") or want.startswith(t + " "))):
            return g["title"]
    return None


def main() -> int:
    import sys
    dests = json.loads((ROOT / "data" / "dataset" / "destinations.json").read_text(encoding="utf-8"))
    ids = [d["id"] for d in dests]
    got: dict = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    # --refetch-unlinked: redo entries that ended up with no Wikipedia article,
    # which is where a GeoNames ID shared by two items picked the wrong one.
    redo = "--refetch-unlinked" in sys.argv
    todo = [i for i in ids if i not in got or (redo and not got[i].get("wiki"))]
    print(f"{len(ids):,} destinations, {len(got):,} cached, {len(todo):,} to fetch")
    for i in range(0, len(todo), 80):
        chunk = todo[i:i + 80]
        q = QUERY % " ".join(f'"{g}"' for g in chunk)
        for attempt in range(6):
            try:
                r = requests.post(SPARQL, data={"query": q}, headers=UA, timeout=120)
                if r.status_code == 200:
                    break
            except requests.exceptions.RequestException:
                pass
            time.sleep(15 * (attempt + 1))
        r.raise_for_status()
        # Every item that carries the GeoNames ID, with its image if any. A
        # town and its municipality often share one; the town is the item
        # with the travel guide and the encyclopedia article.
        cands: dict = {}
        for b in r.json()["results"]["bindings"]:
            qid = b["item"]["value"].rsplit("/", 1)[-1]
            img = requests.utils.unquote(b["img"]["value"].rsplit("/", 1)[-1]) if "img" in b else None
            c = cands.setdefault(b["gn"]["value"], {})
            if img or qid not in c:
                c[qid] = c.get(qid) or img
        qids = sorted({q for c in cands.values() for q in c})
        links: dict = {}
        for j in range(0, len(qids), 50):
            links.update(sitelinks(qids[j:j + 50]))
            time.sleep(0.5)
        for g in chunk:
            c = cands.get(g, {})
            if not c:
                got[g] = {"qid": None, "image": None, "wiki": None, "voyage": None}
                continue
            score = lambda q: (bool(links.get(q, {}).get("voyage")), bool(links.get(q, {}).get("wiki")), bool(c[q]))
            best = max(sorted(c), key=score)
            image = c[best] or next((c[q] for q in sorted(c) if c[q]), None)
            got[g] = {"qid": best, "image": image, **links.get(best, {"wiki": None, "voyage": None})}
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(got, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
        print(f"  {min(i + 80, len(todo)):,}/{len(todo):,}")
        time.sleep(1)
    # Second pass: a guide found by position and name, for the entries the
    # GeoNames join could not reach.
    if "--voyage-near" in sys.argv:
        by_id = {d["id"]: d for d in dests}
        miss = [g for g in ids if not got.get(g, {}).get("voyage") and not got.get(g, {}).get("voyage_near_checked")]
        print(f"  Wikivoyage geosearch for {len(miss):,} destinations")
        from concurrent.futures import ThreadPoolExecutor

        def one(g):
            try:
                return g, voyage_near(by_id[g]), True
            except requests.exceptions.RequestException:
                return g, None, False

        # Six at a time: a read-only API, well inside Wikimedia's etiquette.
        with ThreadPoolExecutor(max_workers=6) as pool:
            for n, (g, v, ok) in enumerate(pool.map(one, miss), 1):
                if not ok:
                    continue
                e = got.setdefault(g, {"qid": None, "image": None, "wiki": None, "voyage": None})
                e["voyage_near_checked"] = True
                if v:
                    e["voyage"] = v
                    e["voyage_by"] = "geosearch"
                if n % 200 == 0:
                    OUT.write_text(json.dumps(got, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
                    print(f"    {n:,}/{len(miss):,}")
        OUT.write_text(json.dumps(got, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
    linked = sum(1 for v in got.values() if v["qid"])
    print(f"linked {linked:,}; with image {sum(1 for v in got.values() if v['image']):,}; "
          f"with Wikivoyage {sum(1 for v in got.values() if v['voyage']):,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
