"""Typical afternoon high by month for the well-known places.

Why: every page that outranks ours for "where is hot in February" quotes the
afternoon high (Tenerife 21 C); our tables quote the 24-hour mean (17.6 C),
which reads as "not hot". The Open-Meteo pull dropped temperature_2m_max and
the free Open-Meteo API is non-commercial (see data/SOURCES.md), so the high
comes from a source that is open for any use.

Source: NASA POWER daily API (T2M_MAX: daily maximum air temperature at 2 m,
from NASA GMAO MERRA-2, about 0.5 x 0.625 degree). No account. NASA data are
open (CC0 by default); POWER asks to be cited with the service name and the
date accessed - done on /methodology/ and in data/SOURCES.md.

Same window as the air climate and the sea: 2023-2024. The figure is the mean
of the daily maxima in each calendar month over both years.

What is published, and why only that (measured 12 Nov 2026 against station
normals for 35 well-known places): a MERRA-2 cell is about 50 km wide, so it
is not the town. In January the cell agrees with the station to a median of
0.8 C (25 of 35 within 1.5 C; the Canaries, the Red Sea, Cyprus, Greece and
southern Spain all within 1.5 C). In July the median error is 3 C: a cell
that is partly sea misses the afternoon peak (Tenerife -4.7 C) and a cell
that is mostly inland overshoots a coast (Agadir +11 C). So:

  * only November to March is written (SHOW_MONTHS) - the months the grid can
    be trusted, and the months people ask where is hot;
  * a month is dropped where the high sits implausibly against the site's own
    daily mean for the place (GATE): under 1 C above it means a sea or
    mountain cell (Bolzano's cell is an Alp), over 7 C above it means a cell
    far drier than the town (Marrakech, Fes).

The site shows the figure with "about" and names the source and the grid.

Pool: places the plain rankings and the country pages can show - a Wikivoyage
guide and 40,000+ Wikipedia readers a year (rank_notable in build_dataset.py).

  python scripts/build_highs.py            # offline: use data/raw/nasa_power/
  python scripts/build_highs.py --fetch    # download missing places first

Output: data/cache/highs_v1.json  {id: {"high": {"1": 20.3, ...}}}  (only
the months that pass; a place with none is left out)
The high is never a frontier or ranking axis, so it cannot move the page set.
"""
import argparse
import json
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw" / "nasa_power"
OUT = ROOT / "data" / "cache" / "highs_v1.json"
DEST = ROOT / "data" / "dataset" / "destinations.json"
API = "https://power.larc.nasa.gov/api/temporal/daily/point"
START, END = "20230101", "20241231"
MIN_VIEWS = 40_000          # keep equal to RANK_MIN_VIEWS in build_dataset.py
MIN_DAYS = 50               # per calendar month over two years (of 56-62)
SHOW_MONTHS = (11, 12, 1, 2, 3)
GATE = (1.0, 7.0)           # high minus the site's daily mean, C
UA = {"User-Agent": "0xcarbon.com dataset build (open data)"}


def notable(d: dict) -> bool:
    return bool(d.get("wikivoyage")) and d.get("wiki_views", 0) >= MIN_VIEWS


def raw_file(did: str) -> Path:
    return RAW / f"{did}.json"


def fetch(d: dict) -> None:
    p = raw_file(d["id"])
    if p.exists() and p.stat().st_size > 0:
        return
    params = {"parameters": "T2M_MAX", "community": "AG", "format": "JSON",
              "latitude": d["lat"], "longitude": d["lon"], "start": START, "end": END}
    for attempt in range(6):
        try:
            r = requests.get(API, params=params, timeout=120, headers=UA)
            r.raise_for_status()
            j = r.json()
            series = j["properties"]["parameter"]["T2M_MAX"]
            RAW.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({
                "id": d["id"], "name": d["name"], "lat": d["lat"], "lon": d["lon"],
                "cell": j["geometry"]["coordinates"],
                "api_version": j.get("header", {}).get("api", {}).get("version"),
                "fetched": time.strftime("%Y-%m-%d", time.gmtime()),
                "T2M_MAX": series}), encoding="utf-8")
            return
        except (requests.exceptions.RequestException, KeyError, ValueError) as e:
            print(f"  {d['name']} attempt {attempt + 1}: {str(e)[:80]}", flush=True)
            time.sleep(20 * (attempt + 1))
    raise RuntimeError(f"could not fetch {d['name']} ({d['id']})")


def monthly(series: dict):
    by = {m: [] for m in range(1, 13)}
    for day, v in series.items():
        if v is None or v < -90 or v > 60:      # POWER's fill value is -999
            continue
        by[int(day[4:6])].append(v)
    if any(len(v) < MIN_DAYS for v in by.values()):
        return None
    return {str(m): round(sum(v) / len(v), 1) for m, v in by.items()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    args = ap.parse_args()
    dests = [d for d in json.loads(DEST.read_text(encoding="utf-8")) if notable(d)]
    if args.fetch:
        for n, d in enumerate(dests, 1):
            had = raw_file(d["id"]).exists()
            fetch(d)
            if not had:
                if n % 25 == 0:
                    print(f"  {n}/{len(dests)}", flush=True)
                time.sleep(1.0)
    missing = [d["name"] for d in dests if not raw_file(d["id"]).exists()]
    if missing:
        sys.exit(f"missing raw files ({len(missing)}): run with --fetch")
    out, dropped, gated = {}, [], 0
    for d in dests:
        raw = json.loads(raw_file(d["id"]).read_text(encoding="utf-8"))
        high = monthly(raw["T2M_MAX"])
        if high is None:
            dropped.append(d["name"])
            continue
        mean = d.get("climate", {}).get("temp", {})
        keep = {str(m): high[str(m)] for m in SHOW_MONTHS
                if mean.get(str(m)) is not None
                and GATE[0] <= high[str(m)] - mean[str(m)] <= GATE[1]}
        gated += len(SHOW_MONTHS) - len(keep)
        if keep:
            out[d["id"]] = {"high": keep}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"afternoon highs: {len(out):,} of {len(dests):,} well-known places, "
          f"{sum(len(v['high']) for v in out.values()):,} place-months kept, {gated:,} gated out "
          f"-> {OUT.relative_to(ROOT)}"
          + (f"; incomplete series dropped: {', '.join(dropped)}" if dropped else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
