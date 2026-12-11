"""Build the 0xcarbon destination dataset.

Stages:
  1. factors      DEFRA 2026 emission factors, read from the published flat file
  2. destinations GeoNames cities, filtered to a bookable European pool
  3. climate      Open-Meteo ERA5 monthly means (cached, resumable)
  4. journeys     distance, mode, carbon and time for every origin-destination pair
  5. frontiers    Pareto-optimal destinations per (origin, month)
  6. emit         static JSON for the site to consume

Run:
    python scripts/build_dataset.py --stage climate    # long, resumable
    python scripts/build_dataset.py                    # everything

Carbon is an OUTPUT of this model, never an input. See data/SOURCES.md for
licences and the attribution block the site must carry.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import statistics as st
import unicodedata
import sys
import time
from collections import defaultdict
from datetime import date
from pathlib import Path

import openpyxl
import requests

from rail_model import NETWORK as RAIL_NETWORK, RailModel

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
CACHE = ROOT / "data" / "cache"
OUT = ROOT / "data" / "dataset"

# --- model constants -------------------------------------------------------
# Rail distance, which prices rail carbon. Rail TIME is no longer derived from
# it: until 23 Sep 2026 it was this distance at a flat 95 km/h plus 2 h, which
# the route ledger showed overstating TGV journeys by half (London-Lyon 12.1 h
# modelled, 7.9 h timetabled). Time now comes from a network of timetabled
# hubs - see scripts/rail_model.py and data/rail_network.json.
RAIL_DETOUR = 1.30     # track distance vs great circle
FLY_KMH = 750.0        # incl. taxi/cruise average
FLY_OVERHEAD_H = 3.5   # airports, security, transfers both ends
LONGHAUL_KM = 3700     # DEFRA short/long-haul boundary

MIN_POP = 20_000
MIN_KM = 150           # below this it is a day trip, not a holiday

# How far a scheduled airport may be before a place with no railway counts as
# unreachable. The model quotes a flight to every destination; where there is
# neither a railway nor an airport within reach, that flight does not exist.
# At 86% climate coverage this began surfacing real absurdities on frontiers -
# Hala'ib on the Egypt-Sudan border, the Siwa and Dakhla oases, and Rukban,
# which is a refugee camp - all offered as the warmest place to fly to.
# 150 km keeps genuine long transfers (Ras Gharib to Hurghada is 136 km) and
# drops places no scheduled aircraft goes near.
AIRPORT_MAX_KM = 150.0

# Climate variables. All four arrive in one Open-Meteo call, so pulling only
# temperature (as the first version did) bought nothing and cost the site its
# whole second half of the year.
# Open-Meteo weights a request by locations x variables x days, so an unused
# variable is pure cost against the quota. temperature_2m_max was fetched for
# 527 destinations and read by nothing; dropping it makes each request a
# quarter cheaper and the remaining backfill affordable.
CLIMATE_VARS = {
    "temperature_2m_mean": "temp",     # degC
    "sunshine_duration": "sun",        # seconds/day -> hours/day on ingest
    "precipitation_sum": "rain",       # mm/day
}

# A lens is a question. Each pairs carbon against one destination quality, so
# the same frontier machinery answers "where is warm" and "where is sunny"
# without a second code path.
LENSES = {
    "warmest": {
        "axis": "temp", "unit": "°C", "quality": "warmth",
        "noun": "warmest", "verb": "warmer",
        "step": "degree", "adj": "warm",
        "epsilon": 0.75,
        "fmt": lambda v: f"{v:.1f} °C",
    },
    "sunniest": {
        "axis": "sun", "unit": "h", "quality": "sunshine",
        "noun": "sunniest", "verb": "sunnier",
        "step": "hour", "adj": "sunny",
        "epsilon": 0.5,
        "fmt": lambda v: f"{v:.1f} h",
    },
    # The summer question, and the reason the site is not only about January.
    #
    # Measured against the origin rather than in absolute degrees, because cool
    # is relative: 17 C is an escape from Madrid in August and a heatwave in
    # Oslo. Quality is therefore "degrees cooler than home", which is a positive
    # number to be maximised - so the Pareto engine, the chart and the
    # monotonicity checks all work unchanged.
    "coolest": {
        "axis": "temp", "unit": "°C cooler", "quality": "relief from the heat",
        "noun": "coolest", "verb": "cooler",
        "step": "degree", "adj": "cool",
        "relative": True,
        "epsilon": 0.75,
        "fmt": lambda v: f"{v:.1f} °C cooler",
    },
}

# Journey-time budgets the site can filter on. Rail is so clean per km that
# it beats flying on carbon almost everywhere; time is what makes the choice
# real, so frontiers are computed per budget rather than once.
TIME_BUDGETS = (6, 10, 15, 24)

# A relative lens has to clear a threshold before it is worth listing. Without
# it the coolest frontier opened with somewhere 0.1 C cooler than home, which is
# arithmetically an improvement and no use to anybody. Two degrees is about
# where a person notices.
MIN_RELIEF = 2.0

# A frontier over ~1000 candidates is dense with near-duplicates - Hartlepool
# at 14.4C beside Darlington at 14.5C. Nobody chooses a holiday on a tenth of
# a degree, so keep a step only if it is materially warmer than the last one.
TEMP_EPSILON = 0.75

# How much extra carbon a better-known destination may cost before the
# strictly-optimal obscure one wins anyway. 12% buys Valencia over Sagunto.
NOTABILITY_CARBON_TOLERANCE = 0.12

# What "better-known" means.
#
# Population was the first proxy and it is a poor one: Dubrovnik has 27,000
# residents and Cizre has 134,000, but only one of them is a place anyone
# travels to. GeoNames records how many languages have their own name for a
# place, which measures international recognition directly - Dubrovnik carries
# 24 exonyms, Cizre nine. Population is kept only to break exact ties.
#
# Eurostat's tourism statistics would be the ideal signal, but they stop at
# 2016 for the UK and only at NUTS 2, and cover none of North Africa or the
# Levant - a fifth of the pool, including the entire home market.

# Not bookable / conflict. Israel joined the list on 15 September 2026 on
# the same test, given FCDO advice against travel to parts of the country and
# the wider regional situation; it had been in EXTRA_CC below. Thirty
# destinations leave the pool, two of which (Eilat, Tiberias) had reached a
# frontier and a page. Remove "IL" here to restore them - the climate cache
# still holds them, so no API call is needed.
EXCLUDE_CC = {"RU", "UA", "BY", "IL"}

# Countries outside GeoNames' "EU" continent that are nonetheless mainstream
# destinations for European travellers, with the tourism infrastructure to be
# bookable. Their absence distorted the winter frontiers badly: without them
# the warmest January option from London was Las Palmas, when Marrakesh and
# Agadir are where people actually go.
#
# Deliberately omitted, on the same "bookable" test that excludes Russia,
# Ukraine and Belarus: Algeria, Libya, Syria, Iraq, Lebanon, the Palestinian
# Territories, Western Sahara, Saudi Arabia, Iran and Mauritania.
EXTRA_CC = {"MA", "TN", "TR", "EG", "IL", "JO"}

# GeoNames feature codes worth keeping. PPLX is "section of populated place"
# (Paris arrondissements, Vienna districts) and PPLA5 the same for Marseille;
# including them puts eight versions of Paris on a twelve-item frontier.
KEEP_FCODES = {"PPLC", "PPLA", "PPLA2", "PPLA3", "PPLA4", "PPL"}

# A city within this radius of a much larger one is treated as its suburb.
SUBURB_KM = 25.0
SUBURB_POP_RATIO = 3.0

# Rail from Great Britain reaches the continent only via the Channel Tunnel,
# so every non-GB rail journey is modelled as origin -> London -> destination.
LONDON = (51.5074, -0.1278)

# No fixed rail link to the continental network. The North African and Levant
# additions are here because the Strait of Gibraltar and the Sinai have no
# through rail: Turkey is the exception, since trains do run Istanbul-Sofia
# into the European network (a journey far beyond any budget here, but the
# model should still describe it correctly).
# The Crown Dependencies and Aland carry their own country codes, so neither
# the GB rules nor the admin1 list caught them: Douglas and Saint Helier were
# being routed by rail through London, which put rail above flying and tripped
# the cross-mode sanity check.
NO_RAIL_CC = {"IS", "MT", "CY", "IE", "FO", "SJ", "GL",
              "IM", "JE", "GG", "AX",
              "MA", "TN", "EG", "IL", "JO"}

# Offshore regions with no rail link to the continental network, identified by
# GeoNames admin1 code rather than by geometry. Coastline polygons proved
# unusable for this: at any practical resolution the shoreline cuts inside
# coastal cities, so Le Havre and Blackpool tested as "not on land" while
# Madeira tested as mainland. Administrative regions are unambiguous.
#
# Sicily (IT.15) is deliberately absent: through trains board the ferry at
# Villa San Giovanni, so it keeps its rail connection.
NO_RAIL_ADMIN1 = {
    "ES.53",      # Canary Islands
    "ES.07",      # Balearic Islands
    "ES.CE",      # Ceuta - North African enclave
    "ES.ML",      # Melilla - North African enclave
    "PT.10",      # Madeira
    "PT.20",      # Azores
    "FR.94",      # Corsica
    "IT.14",      # Sardinia
    "GR.ESYE42",  # South Aegean (Rhodes)
    "GR.ESYE43",  # Crete
    "GB.NIR",     # Northern Ireland - on the island of Ireland, no link to Britain
}

ORIGINS: dict = json.loads(
    (ROOT / "data" / "origins.json").read_text(encoding="utf-8"))
RAIL = RailModel(RAIL_DETOUR)

# Rail models, declared per origin in data/origins.json:
#   "gb"   Great Britain - reaches the continent only via the Channel Tunnel,
#          so continental journeys are routed origin -> London -> destination
#   "eu"   continental - direct international rail; GB destinations route via
#          London because the tunnel is still the only fixed link
#   "none" an island with no fixed rail link at all (Dublin)
#
# CAVEAT: DEFRA's flight factors are labelled "to/from UK". Applying them to,
# say, Milan-Athens is an approximation - they are distance-band averages for
# a typical short-haul aircraft and load factor, which travels reasonably, but
# it is an approximation and the methodology page says so.

UA = {"User-Agent": "0xcarbon-dataset-builder/0.1 (+https://0xcarbon.com)"}


# --- helpers ---------------------------------------------------------------
def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def in_box(lat, lon, box) -> bool:
    _, la0, la1, lo0, lo1 = box
    return la0 <= lat <= la1 and lo0 <= lon <= lo1


def rail_reachable(cc: str, admin1: str) -> bool:
    """Can a train from Great Britain reach here at all?"""
    if cc in NO_RAIL_CC:
        return False
    return f"{cc}.{admin1}" not in NO_RAIL_ADMIN1


# --- stage 1: factors ------------------------------------------------------
def load_factors() -> dict:
    path = RAW / "defra" / "ghg-conversion-factors-2026-flat-format-revised.xlsx"
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)

    # Which revision of the factor set this is, read from the workbook rather
    # than typed into a page. DEFRA reissues within a year - this is v1.2,
    # correcting factors that had been published as 0 instead of blank - and a
    # site that cites a factor should be able to say which revision it cites.
    version = updated = None
    for row in wb["Front page"].iter_rows(min_row=1, max_row=30, values_only=True):
        cells = [str(c).strip() for c in row if c not in (None, "")]
        for i, c in enumerate(cells[:-1]):
            if c.lower().startswith("version") and version is None:
                version = cells[i + 1]
            if c.lower().startswith("updated") and updated is None:
                updated = cells[i + 1][:10]

    ws = wb["Factors by Category"]
    it = ws.iter_rows(min_row=6, values_only=True)
    next(it)
    table = {}
    hotel = {}
    for r in it:
        if not r[2] or r[8] != "kg CO2e" or r[9] is None:
            continue
        key = " / ".join(str(x) for x in r[2:6] if x)
        if r[6] and str(r[6]) != "None":
            key += " | " + str(r[6])
        table[key] = r[9]
        # Hotel stay rows repeat "Hotel stay" in Level 2; the country is Level 3.
        if r[2] == "Hotel stay" and r[4]:
            hotel[str(r[4]).strip()] = r[9]

    def pick(sub: str) -> float:
        for k, v in table.items():
            if sub.lower() in k.lower():
                return v
        raise KeyError(sub)

    f = {
        "fly_short_economy": pick("Short-haul, to/from UK / Economy class | With RF"),
        "fly_long_economy": pick("Long-haul, to/from UK / Economy class | With RF"),
        "fly_domestic": pick("Domestic, to/from UK / Average passenger | With RF"),
        "rail_international": pick("Rail / International rail"),
        "rail_national": pick("Rail / National rail"),
        "ferry_foot": pick("Ferry / Foot passenger"),
        "hotel_by_country": hotel,
        "_version": version,
        "_updated": updated,
    }
    print(f"  factors: fly_short={f['fly_short_economy']} rail_intl={f['rail_international']} "
          f"rail_nat={f['rail_national']} hotels={len(hotel)} countries "
          f"(DEFRA 2026 v{version}, workbook revised {updated})")
    return f


# --- stage 2: destinations -------------------------------------------------
def load_english_names() -> dict:
    """GeoNames' English exonyms, keyed by geonameid.

    cities15000's `asciiname` is an ASCII transliteration of the local name,
    not English: it gives Koeln, Sevilla, Brugge, Zuerich. For an
    English-language site that is wrong for readers and wrong for search. The
    alternate-names file carries the real English form - Cologne, Seville,
    Bruges, Zurich - and the correctly accented Malmö and Düsseldorf.
    """
    path = RAW / "geonames" / "english_names.json"
    if not path.exists():
        print("  no english_names.json; falling back to ASCII transliterations")
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def scheduled_airports() -> list:
    """Airports with scheduled service, from OurAirports.

    Only large and medium fields with scheduled_service=yes: the file also
    carries 23,000 heliports and 42,000 airstrips, none of which you can fly
    to on a ticket.
    """
    path = RAW / "ourairports" / "airports.csv"
    if not path.exists():
        print("  airports: source missing, skipping reachability filter")
        return []
    out = []
    with path.open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            if (r.get("scheduled_service") == "yes"
                    and r.get("type") in ("large_airport", "medium_airport")
                    and r.get("latitude_deg") and r.get("longitude_deg")):
                out.append((float(r["latitude_deg"]), float(r["longitude_deg"])))
    return out


def nearest_airport_km(dests: list, airports: list) -> None:
    """Attach air_km: distance to the nearest airport you can buy a seat to.

    Bucketed by whole degree so this is ~30 lookups per destination rather
    than 3,269.
    """
    if not airports:
        for d in dests:
            d["air_km"] = None
        return
    grid: dict = {}
    for la, lo in airports:
        grid.setdefault((round(la), round(lo)), []).append((la, lo))
    for d in dests:
        best = 9e9
        for dla in range(-3, 4):
            for dlo in range(-4, 5):
                for a, b in grid.get((round(d["lat"]) + dla, round(d["lon"]) + dlo), ()):
                    v = haversine(d["lat"], d["lon"], a, b)
                    if v < best:
                        best = v
        d["air_km"] = round(best, 1) if best < 9e9 else None


def load_destinations() -> list:
    english = load_english_names()
    cinfo = {}
    text = (RAW / "geonames" / "countryInfo.txt").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        fl = line.split("\t")
        if len(fl) > 8:
            cinfo[fl[0]] = {"name": fl[4], "continent": fl[8]}

    cols = ["geonameid", "name", "asciiname", "alternatenames", "lat", "lon", "fclass",
            "fcode", "country", "cc2", "admin1", "admin2", "admin3", "admin4",
            "population", "elevation", "dem", "timezone", "moddate"]
    dests = []
    with (RAW / "geonames" / "cities15000.txt").open(encoding="utf-8") as fh:
        for row in csv.reader(fh, delimiter="\t", quoting=csv.QUOTE_NONE):
            d = dict(zip(cols, row))
            cc = d["country"]
            if cinfo.get(cc, {}).get("continent") != "EU" and cc not in EXTRA_CC:
                continue
            if cc in EXCLUDE_CC or int(d["population"]) < MIN_POP:
                continue
            if d["fcode"] not in KEEP_FCODES:
                continue
            lat, lon = float(d["lat"]), float(d["lon"])
            dests.append({
                "id": d["geonameid"],
                "name": english.get(d["geonameid"], d["asciiname"]),
                "cc": cc,
                "country": cinfo[cc]["name"],
                "lat": round(lat, 4),
                "lon": round(lon, 4),
                "pop": int(d["population"]),
                "fame": len([x for x in d["alternatenames"].split(",") if x]),
                # Kept for a future altitude lens (lowest-carbon skiing).
                "elev": int(d["dem"]) if d["dem"] not in ("", "-9999") else None,
                "rail_ok": rail_reachable(cc, d["admin1"]),
            })
    dests.sort(key=lambda x: -x["pop"])

    # Drop suburbs: a city close to, and much smaller than, one already kept.
    # Largest-first ordering means the parent city is always seen before its
    # satellites, so one pass is enough.
    kept: list = []
    dropped = 0
    for d in dests:
        if any(d["pop"] * SUBURB_POP_RATIO < k["pop"]
               and haversine(d["lat"], d["lon"], k["lat"], k["lon"]) < SUBURB_KM
               for k in kept):
            dropped += 1
            continue
        kept.append(d)

    # Unreachable by any mode the model offers: no railway, and no airport a
    # scheduled flight uses within AIRPORT_MAX_KM. Rail-reachable towns far
    # from an airport stay - Bourges is 132 km from one and the train goes
    # there - because the model still has a true journey for them.
    nearest_airport_km(kept, scheduled_airports())
    unreachable = [d for d in kept
                   if not d["rail_ok"] and d["air_km"] is not None
                   and d["air_km"] > AIRPORT_MAX_KM]
    if unreachable:
        kept = [d for d in kept if d not in unreachable]
        print(f"  {len(unreachable)} unreachable dropped (no rail, nearest scheduled "
              f"airport over {AIRPORT_MAX_KM:.0f} km): "
              + ", ".join(sorted(d["name"] for d in unreachable)[:6])
              + (" ..." if len(unreachable) > 6 else ""))

    # Access unconfirmed by research (data/access.json): a place we cannot show
    # a traveller how to reach is not recommended anywhere. Dropped here, like
    # the unreachable above, so no page can carry it - frontier, ranking, card
    # or booking prompt. Each entry carries its reason and source.
    acc_path = ROOT / "data" / "access.json"
    if acc_path.exists():
        unconf = {u["id"]: u for u in json.loads(acc_path.read_text(encoding="utf-8"))["unconfirmed"]}
        gone = [d for d in kept if d["id"] in unconf]
        if gone:
            kept = [d for d in kept if d["id"] not in unconf]
            print(f"  {len(gone)} access unconfirmed dropped: "
                  + ", ".join(f"{d['name']} ({unconf[d['id']]['reason'][:50]})" for d in gone))

    renamed = sum(1 for d in kept if d["name"] != d.get("_ascii", d["name"]))
    print(f"  english names applied where available ({len(english):,} known)")
    n_rail = sum(1 for d in kept if d["rail_ok"])
    n_cc = len(set(d["cc"] for d in kept))
    print(f"  destinations: {len(kept):,} cities, {n_cc} countries, "
          f"{n_rail:,} rail-reachable ({dropped} suburbs dropped)")
    return kept


# --- stage 3: climate ------------------------------------------------------
def fetch_climate(dests: list, batch: int = 5,
                  years=("2023-01-01", "2024-12-31")) -> dict:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / "climate_v2.json"
    cache = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    todo = [d for d in dests if d["id"] not in cache]
    print(f"  climate: {len(cache):,} cached, {len(todo):,} to fetch "
          f"({len(CLIMATE_VARS)} variables)")

    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        resp = None
        for attempt in range(24):
            try:
                r = requests.get(
                    "https://archive-api.open-meteo.com/v1/archive",
                    params={
                        "latitude": ",".join(f"{c['lat']:.4f}" for c in chunk),
                        "longitude": ",".join(f"{c['lon']:.4f}" for c in chunk),
                        "start_date": years[0], "end_date": years[1],
                        "daily": ",".join(CLIMATE_VARS), "timezone": "UTC",
                    }, timeout=300, headers=UA)
                if r.status_code == 429:
                    # Hourly bucket - wait it out rather than hammering.
                    wait = 420
                    print(f"    rate limited, waiting {wait}s")
                    time.sleep(wait)
                    continue
                r.raise_for_status()
                resp = r
                break
            except requests.exceptions.RequestException:
                if attempt == 23:
                    raise
                time.sleep(120)
        if resp is None:
            raise RuntimeError("climate fetch failed after retries")

        payload = resp.json()
        if isinstance(payload, dict):
            payload = [payload]
        for c, loc in zip(chunk, payload):
            daily = loc.get("daily", {})
            times = daily.get("time", [])
            entry: dict = {}
            for api_name, key in CLIMATE_VARS.items():
                months = defaultdict(list)
                for t, v in zip(times, daily.get(api_name, [])):
                    if v is None:
                        continue
                    # Sunshine arrives in seconds per day; hours are what people read.
                    months[int(t[5:7])].append(v / 3600.0 if key == "sun" else v)
                entry[key] = {str(m): round(st.mean(vals), 1)
                              for m, vals in sorted(months.items())}
            cache[c["id"]] = entry
        path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        done = i + len(chunk)
        if done % 200 < batch or done >= len(todo):
            print(f"    {done:,}/{len(todo):,}")
        time.sleep(6)
    return cache


# --- stage 4: journeys -----------------------------------------------------
def compute_journeys(origin: dict, dests: list, f: dict) -> list:
    olat, olon = origin["lat"], origin["lon"]
    mode = origin.get("rail", "gb")
    origin_gb = mode == "gb"
    to_london = haversine(olat, olon, LONDON[0], LONDON[1])
    rows = []
    for d in dests:
        km = haversine(olat, olon, d["lat"], d["lon"])
        if km < MIN_KM:
            continue
        dest_gb = d["cc"] == "GB"

        # air: the domestic factor is a UK-internal figure, so it applies only
        # when both ends are in Great Britain.
        if origin_gb and dest_gb:
            fly_factor = f["fly_domestic"]
        else:
            fly_factor = f["fly_short_economy"] if km < LONGHAUL_KM else f["fly_long_economy"]
        fly_kg = fly_factor * km * 2
        fly_h = km / FLY_KMH + FLY_OVERHEAD_H

        rail_kg = None
        rail_h = None
        if mode != "none" and d["rail_ok"]:
            if origin_gb and dest_gb:
                rail_km = km * RAIL_DETOUR
                rail_kg = f["rail_national"] * rail_km * 2
            elif origin_gb or dest_gb:
                # One end is in Britain, so the journey runs through London and
                # crosses two different railways. Each leg is priced on its own
                # factor: UK national rail is 0.03092 against 0.01135 for
                # international, so charging the whole journey at the
                # international rate understated a Glasgow-Paris trip by 107%.
                uk_leg = to_london if origin_gb else haversine(LONDON[0], LONDON[1], d["lat"], d["lon"])
                intl_leg = haversine(LONDON[0], LONDON[1], d["lat"], d["lon"]) if origin_gb else to_london
                rail_km = (uk_leg + intl_leg) * RAIL_DETOUR
                rail_kg = (uk_leg * RAIL_DETOUR * f["rail_national"]
                           + intl_leg * RAIL_DETOUR * f["rail_international"]) * 2
            else:
                rail_km = km * RAIL_DETOUR
                rail_kg = f["rail_international"] * rail_km * 2
            rail_h = RAIL.hours(origin["name"], origin["cc"], d["lat"], d["lon"], d["cc"])

        if rail_kg is not None and rail_kg < fly_kg:
            best_kg, best_mode = rail_kg, "rail"
        else:
            best_kg, best_mode = fly_kg, "fly"

        rows.append({
            "id": d["id"], "km": round(km),
            "fly_kg": round(fly_kg, 1), "fly_h": round(fly_h, 1),
            "rail_kg": round(rail_kg, 1) if rail_kg is not None else None,
            "rail_h": round(rail_h, 1) if rail_h is not None else None,
            "best_kg": round(best_kg, 1), "best_mode": best_mode,
        })
    return rows


# --- stage 5: frontiers ----------------------------------------------------
def nz(v):
    """Normalise negative zero, which Python and JavaScript render differently."""
    return 0.0 if v == 0 else v


def pareto_frontier(cands: list, epsilon: float) -> list:
    """Keep points where nothing else is both better on quality and lower-carbon.

    "Quality" is whatever the lens measures - degrees, sunshine hours - so the
    same routine answers every question the dataset can pose.
    """
    out = [c for c in cands
           if not any(o["q"] > c["q"] and o["kg"] < c["kg"] for o in cands)]
    out.sort(key=lambda x: x["kg"])
    return thin(out, epsilon)


def thin(front: list, epsilon: float) -> list:
    """Reduce the frontier to materially different, recognisable options.

    Two problems to solve at once. Points within a tenth of a degree of each
    other are noise, so group the frontier into bands of `epsilon`. And within
    a band the strictly-optimal point is often an obscure town that happens to
    sit a few km closer than the city travellers actually want - Sagunto rather
    than Valencia - so prefer the better-known place, provided it costs no more
    than NOTABILITY_CARBON_TOLERANCE above the band's best.
    """
    # Note the strict sweep at the end of this function runs whatever the
    # length: a two-point frontier can still hold a dominated pair. Kopavogur
    # and Reykjavik are 5 km apart with identical climate, so on a coolest
    # frontier they tie on quality exactly, and an early return shipped both.
    bands: list = []
    for c in front:
        if bands and c["q"] - bands[-1][0]["q"] < epsilon:
            bands[-1].append(c)
        else:
            bands.append([c])

    kept = []
    for band in bands:
        cheapest = min(band, key=lambda x: x["kg"])
        budget = cheapest["kg"] * (1 + NOTABILITY_CARBON_TOLERANCE)
        affordable = [c for c in band if c["kg"] <= budget]
        kept.append(max(affordable, key=lambda x: (x.get("fame", 0), x.get("pop", 0))))

    # Band representatives are chosen independently, so two of them can tie on
    # carbon or even invert - a more expensive pick offering less. That would
    # leave a dominated row on display (Cordoba at 45.9 kg / 10.9 h beside Jaen
    # at 45.9 kg / 11.4 h). Sweep once more, keeping only strict improvements.
    kept.sort(key=lambda x: (x["kg"], -x["q"]))
    out: list = []
    for c in kept:
        if out and c["q"] <= out[-1]["q"]:
            continue
        out.append(c)
    return out


def best_within(r: dict, max_h: float):
    """Lowest-carbon mode that actually reaches this destination in max_h hours.

    Rail beats flying on carbon almost everywhere, so without a time budget
    the answer is always "take the train", including 20-hour journeys nobody
    makes. The budget is what turns this into a real choice.
    """
    opts = []
    if r["rail_h"] is not None and r["rail_h"] <= max_h:
        opts.append((r["rail_kg"], "rail", r["rail_h"]))
    if r["fly_h"] <= max_h:
        opts.append((r["fly_kg"], "fly", r["fly_h"]))
    return min(opts) if opts else None


def origin_climate(dests: list, climate: dict) -> dict:
    """Monthly temperature at each origin, for the relative lenses.

    Matched on coordinates, not name: two origins are spelled differently in
    GeoNames than in the origins file (Newcastle upon Tyne, Frankfurt am Main)
    and a name match silently dropped both.
    """
    out: dict = {}
    for key, o in ORIGINS.items():
        best, bestd = None, 1e9
        for d in dests:
            if not climate.get(d["id"], {}).get("temp"):
                continue
            km = haversine(o["lat"], o["lon"], d["lat"], d["lon"])
            if km < bestd:
                best, bestd = d, km
        if best and bestd <= 30.0:
            out[key] = climate[best["id"]]["temp"]
        else:
            print(f"  WARNING no climate within 30 km of {o['name']}"
                  f" (nearest {bestd:.0f} km) - it gets no relative lens")
    return out


def compute_frontiers(journeys: dict, dests: list, climate: dict) -> dict:
    """One frontier per lens, origin, month and time budget.

    Keys are `lens:origin:month:hours`. Every point carries both the lens
    quality it was selected on and the other measures, so a page can say
    "sunniest, and here is what the temperature does too".
    """
    by_id = {d["id"]: d for d in dests}
    ocli = origin_climate(dests, climate)
    frontiers: dict = {}
    for lens, spec in LENSES.items():
        axis = spec["axis"]
        relative = spec.get("relative", False)
        for okey, rows in journeys.items():
            if relative and okey not in ocli:
                continue
            for month in range(1, 13):
                home = ocli.get(okey, {}).get(str(month)) if relative else None
                qual = {}
                for r in rows:
                    v = climate.get(r["id"], {}).get(axis, {}).get(str(month))
                    if v is None:
                        continue
                    if relative:
                        # Only places that are actually cooler than home. A
                        # "coolest" frontier containing warmer towns would be
                        # arithmetically valid and completely useless.
                        v = home - v
                        if v < MIN_RELIEF:
                            continue
                    qual[r["id"]] = v
                for budget in TIME_BUDGETS:
                    cands = []
                    for r in rows:
                        if r["id"] not in qual:
                            continue
                        got = best_within(r, budget)
                        if got is None:
                            continue
                        kg, mode, hours = got
                        cands.append({"id": r["id"], "kg": kg, "q": qual[r["id"]],
                                      "mode": mode, "h": hours,
                                      "fame": by_id[r["id"]].get("fame", 0),
                                      "pop": by_id[r["id"]]["pop"]})
                    front = pareto_frontier(cands, spec["epsilon"])
                    jrows = {r["id"]: r for r in rows}
                    frontiers[f"{lens}:{okey}:{month}:{budget}"] = [{
                        "id": c["id"], "name": by_id[c["id"]]["name"],
                        "cc": by_id[c["id"]]["cc"], "kg": round(c["kg"], 1),
                        "q": nz(c["q"]), "mode": c["mode"], "hours": round(c["h"], 1),
                        # Both modes travel with the point, not just the winning
                        # one. The rail-against-air comparison is the whole
                        # argument of the site, and a page that has only the
                        # winner cannot make it without fetching every journey.
                        "km": jrows[c["id"]]["km"],
                        "fly_kg": jrows[c["id"]]["fly_kg"],
                        "fly_h": jrows[c["id"]]["fly_h"],
                        "rail_kg": jrows[c["id"]]["rail_kg"],
                        "rail_h": jrows[c["id"]]["rail_h"],
                        # the other measures, for context on the page.
                        # nz() because a mean fractionally below freezing stores
                        # as -0.0: valid IEEE-754, rendered "0.0" by JavaScript
                        # and "-0.0" by Python, so the page and the checker
                        # disagreed about Bergen in January. The destinations
                        # file was normalised for this; the frontier points copy
                        # the raw reading and were not.
                        "temp": nz(climate.get(c["id"], {}).get("temp", {}).get(str(month))),
                        "sun": nz(climate.get(c["id"], {}).get("sun", {}).get(str(month))),
                        "rain": nz(climate.get(c["id"], {}).get("rain", {}).get(str(month))),
                    } for c in front]
    return frontiers


# --- stage 5a: plain rankings -----------------------------------------------
# The frontier answers "what is the least carbon for this much warmth". People
# searching "warmest places to go from London in January" are asking the
# plainer question first - where is warmest - and the frontier drops the places
# they expect (Tenerife loses to Maspalomas, which is warmer and a few kg
# cheaper). These lists answer it straight: ranked on the lens quality alone,
# among places with a travel guide, within the default journey budget, with
# the carbon shown rather than used to filter. One place per cluster and a cap
# per country, so a list of ten is not eight Egyptian towns.
RANK_BUDGET = 15
RANK_N = 10
RANK_RAIL_N = 6
RANK_CLUSTER_KM = 40.0
RANK_PER_COUNTRY = 3
RANK_RAIL_PER_COUNTRY = 4   # the train mostly reaches France and Spain; three would pad the list with home
RANK_WARMER_BY = 1.0        # a "warmest" answer colder than home is no answer
RANK_MIN_VIEWS = 40_000     # English Wikipedia readers a year: roughly 110 a day
# Within one area, the best-known place wins if it is this close to the best.
RANK_TOLERANCE = {"warmest": 1.0, "sunniest": 0.5, "coolest": 1.0}


def rank_notable(d: dict) -> bool:
    # Exactly what the page says: a Wikivoyage guide, and read about by at
    # least 40,000 people a year on Wikipedia. The guide says somebody wrote
    # for travellers; the readership says the place is known. Either alone let
    # in Smara and Nusaybin; together they keep Maspalomas and Aqaba.
    return bool(d.get("wikivoyage")) and d.get("wiki_views", 0) >= RANK_MIN_VIEWS


def compute_rankings(journeys: dict, dests: list, climate: dict) -> dict:
    """Top places per lens, origin and month, all modes and rail only."""
    by_id = {d["id"]: d for d in dests}
    ocli = origin_climate(dests, climate)
    out: dict = {}

    def near(a: dict, b: dict) -> bool:
        da, db = by_id[a["id"]], by_id[b["id"]]
        return haversine(da["lat"], da["lon"], db["lat"], db["lon"]) < RANK_CLUSTER_KM

    def pick(cands: list, n: int, cap: int, tol: float) -> list:
        """Walk down the list; each area is represented once, by its best-known
        place among those within `tol` of the area's best (Barcelona, not the
        fractionally warmer Mataro next door)."""
        kept, per_cc, used = [], defaultdict(int), set()
        for c in cands:
            if c["id"] in used or any(near(c, k) for k in kept):
                continue
            area = [x for x in cands if x["id"] not in used and near(x, c) and x["q"] >= c["q"] - tol]
            rep = max(area, key=lambda x: (by_id[x["id"]].get("wiki_views", 0), x["q"]))
            used.update(x["id"] for x in area)
            # The representative can be a different town from the candidate,
            # so it must clear the spacing rule itself. Where it clashes with
            # a place already kept, the better-known of the two stays, provided
            # it is within the tolerance of the other (Berlin over Potsdam).
            clash = [k for k in kept if near(rep, k)]
            if clash:
                k = clash[0]
                views = lambda x: by_id[x["id"]].get("wiki_views", 0)
                if len(clash) == 1 and views(rep) > views(k) and rep["q"] >= k["q"] - tol:
                    per_cc[by_id[k["id"]]["cc"]] -= 1
                    kept.remove(k)
                else:
                    continue
            d = by_id[rep["id"]]
            if per_cc[d["cc"]] >= cap:
                continue
            kept.append(rep)
            per_cc[d["cc"]] += 1
            if len(kept) >= n:
                break
        # A representative can sit a little below a later area's best, so the
        # list is re-sorted for display: numbered order is always best first.
        return sorted(kept, key=lambda x: (-x["q"], x["id"]))

    for lens, spec in LENSES.items():
        axis, relative = spec["axis"], spec.get("relative", False)
        for okey, rows in journeys.items():
            if relative and okey not in ocli:
                continue
            for month in range(1, 13):
                home = ocli.get(okey, {}).get(str(month)) if relative else None
                home_t = ocli.get(okey, {}).get(str(month))
                every, rail = [], []
                for r in rows:
                    d = by_id[r["id"]]
                    if not rank_notable(d):
                        continue
                    v = climate.get(r["id"], {}).get(axis, {}).get(str(month))
                    if v is None:
                        continue
                    if relative:
                        v = home - v
                        if v < MIN_RELIEF:
                            continue
                    elif lens == "warmest" and home_t is not None and v < home_t + RANK_WARMER_BY:
                        continue
                    row = {"id": r["id"], "name": d["name"], "cc": d["cc"], "q": nz(round(v, 1)),
                           "temp": nz(climate.get(r["id"], {}).get("temp", {}).get(str(month))),
                           "sun": nz(climate.get(r["id"], {}).get("sun", {}).get(str(month))),
                           "rain": nz(climate.get(r["id"], {}).get("rain", {}).get(str(month))),
                           "sea": nz(climate.get(r["id"], {}).get("sea", {}).get(str(month))),
                           "high": nz(climate.get(r["id"], {}).get("high", {}).get(str(month))),
                           "fame": d.get("fame", 0)}
                    got = best_within(r, RANK_BUDGET)
                    if got is not None:
                        kg, mode, hours = got
                        every.append({**row, "kg": round(kg, 1), "mode": mode, "hours": round(hours, 1)})
                    if r["rail_h"] is not None and r["rail_h"] <= RANK_BUDGET:
                        rail.append({**row, "kg": r["rail_kg"], "mode": "rail", "hours": r["rail_h"]})
                # Best quality first; ties go to the better-known place.
                key = lambda c: (-c["q"], -c["fame"], c["id"])
                every.sort(key=key)
                rail.sort(key=key)
                strip = lambda xs: [{k: v for k, v in x.items() if k != "fame"} for x in xs]
                tol = RANK_TOLERANCE[lens]
                out[f"{lens}:{okey}:{month}"] = {"all": strip(pick(every, RANK_N, RANK_PER_COUNTRY, tol)),
                                                 "rail": strip(pick(rail, RANK_RAIL_N, RANK_RAIL_PER_COUNTRY, tol))}
    return out


# --- stage 5b: basemap -----------------------------------------------------
# Map extent. Wide enough for the Canaries and Cyprus, tall enough for the UK
# and southern Scandinavia — the range our destinations actually occupy.
# Sized to the destinations that actually reach a frontier (lat 28.1-63.8,
# lon -16.9-33.4) with margin, so nothing plots off-canvas.
# Widened east and south to hold the North African and Levant destinations:
# Aswan sits at 24.1N, Amman at 35.9E, eastern Turkey beyond that again.
MAP_BOX = (-27.5, 20.5, 46.5, 71.5)   # derived from the destination extent, not guessed
# Canvas sized to the projection's own aspect ratio, so the frame is filled
# rather than letterboxed.
MAP_W, MAP_H = 624.0, 700.0


def _merc(lon: float, lat: float):
    lat = max(min(lat, 84.0), -84.0)
    x = math.radians(lon)
    y = math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))
    return x, y


def _projector():
    x0, y0 = _merc(MAP_BOX[0], MAP_BOX[1])
    x1, y1 = _merc(MAP_BOX[2], MAP_BOX[3])
    sx, sy = MAP_W / (x1 - x0), MAP_H / (y1 - y0)
    s = min(sx, sy)
    ox = (MAP_W - (x1 - x0) * s) / 2
    oy = (MAP_H - (y1 - y0) * s) / 2

    def project(lon: float, lat: float):
        x, y = _merc(lon, lat)
        return ((x - x0) * s + ox, MAP_H - ((y - y0) * s + oy))
    return project


def _clip(pts, keep):
    """Sutherland-Hodgman: clip a projected ring to a half-plane.

    The ring used to be trimmed by dropping any vertex outside the frame and
    joining what was left, which is not clipping - it draws a straight line
    across the gap. On landmasses that leave the frame and come back (Africa,
    Anatolia, Scandinavia) that invented coastline, so a correctly placed
    marker could sit on the wrong side of it.
    """
    out = []
    n = len(pts)
    for i in range(n):
        a, b = pts[i - 1], pts[i]
        ka, kb = keep(a), keep(b)
        if kb:
            if not ka:
                out.append(_cross(a, b, keep))
            out.append(b)
        elif ka:
            out.append(_cross(a, b, keep))
    return out


def _cross(a, b, keep):
    """Bisect to the boundary. Cheap, exact enough at whole-pixel output."""
    lo, hi = 0.0, 1.0
    ina = keep(a)
    for _ in range(24):
        mid = (lo + hi) / 2
        pm = (a[0] + (b[0] - a[0]) * mid, a[1] + (b[1] - a[1]) * mid)
        if keep(pm) == ina:
            lo = mid
        else:
            hi = mid
    t = (lo + hi) / 2
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def build_map(dest_pts=None):
    """Project Natural Earth coastlines into ready-to-render SVG paths.

    Done here rather than in the browser so the page ships geometry, not a
    projection library.

    Resolution matters more than it looks. At 110m Natural Earth has no
    Canaries, no Balearics and no Malta at all, so Las Palmas - the warmest
    answer from most of northern Europe, and the headline marker on the
    homepage - was drawn 19 px out in open Atlantic. 50m carries them.
    """
    ne = RAW / "naturalearth"
    path = next((ne / f"ne_{r}_admin_0_countries.geojson"
                 for r in ("50m", "110m")
                 if (ne / f"ne_{r}_admin_0_countries.geojson").exists()), None)
    if path is None:
        print("  basemap: source missing, skipping")
        return None
    gj = json.loads(path.read_text(encoding="utf-8"))
    project = _projector()
    lo_lon, lo_lat, hi_lon, hi_lat = MAP_BOX
    # Islands smaller than a marker are dropped as specks - unless a destination
    # stands on one, in which case dropping it is the whole bug.
    keep_pts = list(dest_pts or [])
    paths = []

    def ring_to_path(ring):
        """Project, decimate and round.

        At 880px wide, sub-pixel coastline detail is invisible but is most of
        the file, and this markup is inlined on every page. Dropping points
        closer than MIN_STEP px and rounding to whole pixels is lossless to
        the eye and roughly halves the bytes.
        """
        MIN_STEP = 2.0
        MARGIN = 80.0
        pts = [project(lon, lat) for lon, lat in ring]
        for keep in (lambda p: p[0] > -MARGIN,
                     lambda p: p[0] < MAP_W + MARGIN,
                     lambda p: p[1] > -MARGIN,
                     lambda p: p[1] < MAP_H + MARGIN):
            if not pts:
                return None
            pts = _clip(pts, keep)
        if len(pts) < 4:
            return None

        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        if w < 6 and h < 6 and not any(
                min(xs) - 2 <= px <= max(xs) + 2 and min(ys) - 2 <= py <= max(ys) + 2
                for px, py in keep_pts):
            return None

        # Sub-pixel coastline detail is invisible at this size but is most of
        # the file, and this markup is inlined on every page.
        thin = [pts[0]]
        for q in pts[1:]:
            if abs(q[0] - thin[-1][0]) >= MIN_STEP or abs(q[1] - thin[-1][1]) >= MIN_STEP:
                thin.append(q)
        if len(thin) < 4:
            thin = pts[:4]
        return "M" + "L".join(f"{x:.0f},{y:.0f}" for x, y in thin) + "Z"

    for feat in gj.get("features", []):
        geom = feat.get("geometry") or {}
        polys = []
        if geom.get("type") == "Polygon":
            polys = [geom["coordinates"]]
        elif geom.get("type") == "MultiPolygon":
            polys = geom["coordinates"]
        for poly in polys:
            if not poly:
                continue
            outer = poly[0]
            lons = [c[0] for c in outer]
            lats = [c[1] for c in outer]
            # Skip landmasses entirely outside the frame.
            if max(lons) < lo_lon - 5 or min(lons) > hi_lon + 5:
                continue
            if max(lats) < lo_lat - 5 or min(lats) > hi_lat + 5:
                continue
            d = ring_to_path(outer)
            if d:
                paths.append(d)

    print(f"  basemap: {len(paths)} land paths, viewBox {MAP_W:.0f}x{MAP_H:.0f}")
    return {"w": MAP_W, "h": MAP_H, "land": paths, "box": list(MAP_BOX)}


def attach_tourism(dests: list) -> int:
    """Add Eurostat tourism intensity where it exists.

    Produced separately by scripts/build_tourism.py, which needs this file's
    output to do its point-in-polygon mapping - so on a first run the lookup is
    absent and every destination simply goes without. Re-run build_tourism.py
    after changing the pool.

    Context only. Coverage excludes the UK, North Africa and the Levant, so
    selecting on it would bias frontiers toward the regions it cannot see.
    """
    path = RAW / "eurostat" / "tourism_by_dest.json"
    if not path.exists():
        print("  tourism: no lookup yet (run scripts/build_tourism.py)")
        return 0
    look = json.loads(path.read_text(encoding="utf-8"))
    n = 0
    for d in dests:
        t = look.get(d["id"])
        if t:
            d["tourism"] = t
            n += 1
    print(f"  tourism: {n:,} of {len(dests):,} destinations have Eurostat figures "
          f"({n * 100 // len(dests)}%)")
    return n


def attach_wikidata(dests: list) -> int:
    """Mark the destinations that have an English Wikivoyage guide.

    From scripts/build_wikidata.py, joined on GeoNames ID. A travel guide is
    the plainest available test of "is this somewhere people go": it separates
    Hurghada from Bilbeis, which the exonym count cannot, and unlike Eurostat
    it covers Britain, North Africa and the Levant as well as the EU. It is
    used only by the plain rankings (compute_rankings); the frontiers never
    read it.
    """
    path = RAW / "wikidata" / "by_geonames.json"
    if not path.exists():
        print("  wikidata: no lookup yet (run scripts/build_wikidata.py)")
        return 0
    look = json.loads(path.read_text(encoding="utf-8"))
    vpath = RAW / "wikidata" / "wiki_views.json"
    views = json.loads(vpath.read_text(encoding="utf-8")) if vpath.exists() else {}
    n = 0
    for d in dests:
        w = look.get(d["id"]) or {}
        if w.get("voyage"):
            d["wikivoyage"] = w["voyage"]
            n += 1
        if d["id"] in views:
            # English Wikipedia readers in the twelve months to August 2026.
            d["wiki_views"] = views[d["id"]]["views"]
    print(f"  wikidata: {n:,} of {len(dests):,} destinations have a Wikivoyage guide")
    return n


def assign_slugs(dests: list) -> None:
    """URL slugs, computed once here so nothing else has to reimplement them.

    Both the site and the OG-card generator used to derive slugs independently
    and disagreed on diacritics - one produced "malmo-sweden", the other
    "malm-sweden" - so the card a page pointed at did not exist. One field on
    the destination removes the whole class of problem.

    Collisions are real: Komarno and Komarno (Slovakia) reduce to the same
    string. The larger keeps the clean slug; ties break on GeoNames id.
    """
    def base(d):
        def clean(x):
            x = unicodedata.normalize("NFD", x.lower())
            x = "".join(c for c in x if unicodedata.category(c) != "Mn")
            return re.sub(r"[^a-z0-9]+", "-", x).strip("-")
        return f"{clean(d['name'])}-{clean(d['country'])}"

    taken: set = set()
    for d in sorted(dests, key=lambda x: (-x.get("fame", 0), -x["pop"], x["id"])):
        b = base(d)
        d["slug"] = b if b not in taken else f"{b}-{d['id']}"
        taken.add(b)


# --- stage 6: emit ---------------------------------------------------------
def rail_ledger_check(dests: list, journeys: dict) -> dict:
    """The rail-time model against every journey a person checked on a timetable.

    The page quotes this figure, so it is computed here rather than typed, and
    validate_routes.py fails the build if any route drifts past its tolerance.
    """
    slug = {d["slug"]: d["id"] for d in dests}
    rows = []
    for f in sorted((ROOT / "data" / "routes").glob("*--*.json")):
        r = json.loads(f.read_text(encoding="utf-8"))
        if r.get("status") != "verified" or r.get("mode") != "rail":
            continue
        j = next((x for x in journeys.get(r["origin"], []) if x["id"] == slug.get(r["destination"])), None)
        if not j or j["rail_h"] is None or not r.get("door_to_door_hours"):
            continue
        err = (j["rail_h"] - r["door_to_door_hours"]) / r["door_to_door_hours"] * 100
        rows.append({"route": f.stem, "verified_h": r["door_to_door_hours"],
                     "model_h": j["rail_h"], "err_pct": round(err, 1)})
    errs = [abs(x["err_pct"]) for x in rows]
    return {"routes": len(rows),
            "max_abs_err_pct": round(max(errs), 1) if errs else None,
            "mean_abs_err_pct": round(st.mean(errs), 1) if errs else None,
            "rows": rows}


def emit(dests, climate, journeys, frontiers, factors, basemap, rankings) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "journeys").mkdir(exist_ok=True)

    # Screen coordinates are precomputed so no projection code ships.
    assign_slugs(dests)
    attach_tourism(dests)
    project = _projector()
    for d in dests:
        # Normalise negative zero. A mean fractionally below freezing rounds to
        # -0.0, which is valid IEEE-754 but confusing in a published dataset and
        # renders as "0.0" in JavaScript and "-0.0" in Python - so the file and
        # the page disagreed about Bergen in January.
        d["climate"] = {
            var: {m: (0.0 if v == 0 else v) for m, v in months.items()}
            for var, months in climate.get(d["id"], {}).items()
        }
        mx, my = project(d["lon"], d["lat"])
        d["mx"], d["my"] = round(mx, 1), round(my, 1)

    if basemap:
        basemap["origins"] = {
            k: [round(v, 1) for v in project(o["lon"], o["lat"])]
            for k, o in ORIGINS.items()
        }
        (OUT / "map.json").write_text(
            json.dumps(basemap, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (OUT / "destinations.json").write_text(
        json.dumps(dests, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    for okey, rows in journeys.items():
        (OUT / "journeys" / (okey + ".json")).write_text(
            json.dumps(rows, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    (OUT / "frontiers.json").write_text(
        json.dumps(frontiers, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (OUT / "rankings.json").write_text(
        json.dumps(rankings, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # Per-origin shards. With 32 origins the combined set is far too large to
    # inline in a page, so the tool fetches only the origin being looked at.
    shard_dir = ROOT / "public" / "frontiers"
    shard_dir.mkdir(parents=True, exist_ok=True)
    for okey in ORIGINS:
        sub = {k: v for k, v in frontiers.items() if k.split(":")[1] == okey}
        (shard_dir / f"{okey}.json").write_text(
            json.dumps(sub, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"    {len(ORIGINS)} frontier shards -> public/frontiers/")

    meta = {
        "generated": date.today().isoformat(),
        "origins": ORIGINS,
        "lenses": {k: {kk: vv for kk, vv in v.items() if kk != "fmt"}
                   for k, v in LENSES.items()},
        "climate_vars": list(CLIMATE_VARS.values()),
        "destination_count": len(dests),
        # factors holds only the per-passenger-km numbers: anything else in here
        # is treated as a factor by the pages and the validators.
        "factors": {k: v for k, v in factors.items()
                    if not k.startswith("_") and k != "hotel_by_country"},
        "hotel_factors": factors["hotel_by_country"],
        "factor_set": {
            "publisher": "UK Government (DESNZ/DEFRA)",
            "name": "GHG Conversion Factors for Company Reporting",
            "year": 2026,
            "version": factors.get("_version"),
            "workbook_revised": factors.get("_updated"),
            "published": "2026-07-31",
            "licence": "Open Government Licence v3.0",
            "url": "https://www.gov.uk/government/publications/"
                   "greenhouse-gas-reporting-conversion-factors-2026",
        },
        "model": {
            "rail_detour": RAIL_DETOUR,
            "rail_time": {**RAIL_NETWORK["params"],
                          "hubs": len(RAIL_NETWORK["hubs"]),
                          "edges": len(RAIL_NETWORK["edges"]),
                          "edges_sourced": sum(1 for e in RAIL_NETWORK["edges"]
                                               if e[3] != "unverified"),
                          "accessed": RAIL_NETWORK["accessed"],
                          "ledger_check": rail_ledger_check(dests, journeys)},
            "fly_kmh": FLY_KMH,
            "fly_overhead_h": FLY_OVERHEAD_H, "longhaul_km": LONGHAUL_KM,
            "min_km": MIN_KM, "time_budgets_h": list(TIME_BUDGETS),
            "temp_epsilon_c": TEMP_EPSILON,
            "notability_carbon_tolerance": NOTABILITY_CARBON_TOLERANCE,
            "suburb_km": SUBURB_KM, "min_pop": MIN_POP,
            "airport_max_km": AIRPORT_MAX_KM,
            "note": "Rail times are modelled estimates, not timetabled journeys.",
        },
        "attribution": (
            "Emissions factors: UK Government GHG Conversion Factors 2026 (DESNZ/DEFRA), "
            "OGL v3.0. Place data: GeoNames, CC BY 4.0. Climate: Open-Meteo (ERA5), CC BY 4.0."
        ),
    }
    (OUT / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                   encoding="utf-8")

    files = sorted(p for p in OUT.rglob("*.json"))
    total = sum(p.stat().st_size for p in files)
    print(f"  emitted {len(files)} files, {total:,} bytes total")
    for p in files:
        print(f"    {str(p.relative_to(OUT)):28} {p.stat().st_size:>9,} bytes")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=["climate", "all"], default="all")
    ap.add_argument("--offline", action="store_true",
                    help="(default) use whatever climate is cached; fetch nothing")
    # Open-Meteo's free hosted API is documented as non-commercial, and the
    # site carried affiliate links until 11 Dec 2026. The cache is complete for the current pool
    # (3 Sep 2026), so nothing needs fetching - and nothing should be fetched
    # again, for a new origin or a wider pool, until the access terms have been
    # settled: a commercial plan, or a permitted source such as a direct
    # Copernicus ERA5 extraction. Until then the pull is opt-in twice over:
    # the flag says you mean it, the environment variable says you checked.
    ap.add_argument("--fetch-climate", action="store_true",
                    help="call the Open-Meteo archive for uncached destinations "
                         "(requires OPEN_METEO_TERMS_OK=1 in the environment)")
    args = ap.parse_args()
    if args.fetch_climate and os.environ.get("OPEN_METEO_TERMS_OK") != "1":
        sys.exit("refusing to call Open-Meteo: the free API is non-commercial. "
                 "Settle the access terms (see data/SOURCES.md), then set "
                 "OPEN_METEO_TERMS_OK=1 to confirm.")
    if not args.fetch_climate:
        args.offline = True

    print("1. factors")
    factors = load_factors()
    print("2. destinations")
    dests = load_destinations()
    print("3. climate")
    if args.offline:
        path = CACHE / "climate_v2.json"
        climate = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        have = sum(1 for d in dests if d["id"] in climate)
        print(f"  offline: {len(climate):,} cached, {have:,}/{len(dests):,} destinations covered")
    else:
        climate = fetch_climate(dests)
    if args.stage == "climate":
        print("climate stage complete")
        return 0
    # Sea temperature (NOAA OISST, public domain), built by build_sea.py into
    # its own cache. It rides along in climate as "sea" for coastal places only
    # and is never a frontier or ranking axis, so it cannot move the page set.
    sea_path = CACHE / "sea_v1.json"
    sea = json.loads(sea_path.read_text(encoding="utf-8")) if sea_path.exists() else {}
    for did, s in sea.items():
        if did in climate:
            climate[did] = {**climate[did], "sea": s["sea"]}
    print(f"  sea: {sum(1 for d in dests if 'sea' in climate.get(d['id'], {})):,} coastal destinations")
    # Typical afternoon high (NASA POWER / MERRA-2, open data), built by
    # build_highs.py into its own cache for the well-known places only. Like the
    # sea it rides along in climate, as "high", and is shown beside the daily
    # mean; it is never a frontier or ranking axis, so it cannot move the page set.
    high_path = CACHE / "highs_v1.json"
    highs = json.loads(high_path.read_text(encoding="utf-8")) if high_path.exists() else {}
    for did, h in highs.items():
        if did in climate:
            climate[did] = {**climate[did], "high": h["high"]}
    print(f"  high: {sum(1 for d in dests if 'high' in climate.get(d['id'], {})):,} well-known destinations")

    print("4. journeys")
    journeys = {k: compute_journeys(o, dests, factors) for k, o in ORIGINS.items()}
    for k, v in journeys.items():
        rail = sum(1 for r in v if r["best_mode"] == "rail")
        print(f"  {k:11} {len(v):,} pairs, {rail:,} best by rail")

    print("5. frontiers")
    frontiers = compute_frontiers(journeys, dests, climate)
    for lens in LENSES:
        sizes = [len(v) for k, v in frontiers.items() if k.startswith(lens + ":")]
        if sizes:
            print(f"  {lens:9} {len(sizes):3} frontiers, size min {min(sizes)} / "
                  f"median {int(st.median(sizes))} / max {max(sizes)}")

    print("5a. rankings")
    attach_wikidata(dests)
    rankings = compute_rankings(journeys, dests, climate)
    sizes = [len(v["all"]) for v in rankings.values()]
    print(f"  {len(rankings)} rankings, size min {min(sizes)} / max {max(sizes)}; "
          f"{sum(1 for v in rankings.values() if v['rail'])} with a rail list")

    print("5b. basemap")
    project = _projector()
    basemap = build_map([project(d["lon"], d["lat"]) for d in dests])

    print("6. emit")
    emit(dests, climate, journeys, frontiers, factors, basemap, rankings)
    return 0


if __name__ == "__main__":
    sys.exit(main())
