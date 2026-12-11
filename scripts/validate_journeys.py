"""Recompute every journey from first principles and compare.

validate.py checks the dataset's internal invariants and spot-checks London's
arithmetic. This re-derives all ~88,000 origin-destination journeys - the mode
factor chosen, the per-leg rail routing, the return doubling, the timings - and
fails on any disagreement with what the pipeline emitted.

    python scripts/validate_journeys.py

It exists because the rail model had a real bug that no internal-consistency
check could see: a journey with one end in Britain crosses two railways with
different emission factors, and the whole journey was priced on the
international one. Glasgow-Paris came out 107% too low, and every page agreed
with every other page about the wrong number.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

from rail_model import RailModel

# Place names carry diacritics and the Windows console default cannot encode
# them: a failure report died mid-print on a Polish name, hiding the failure
# it was trying to describe.
sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "dataset"

FAIL: list[str] = []


def chk(ok: bool, msg: str, detail: str = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {msg}")
    if not ok:
        if detail:
            print(f"        -> {detail}")
        FAIL.append(msg)


def load(n: str):
    return json.loads((DATA / n).read_text(encoding="utf-8"))


def haversine(a: float, b: float, c: float, d: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(a), math.radians(c)
    dp, dl = math.radians(c - a), math.radians(d - b)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def main() -> int:
    meta = load("meta.json")
    dests = load("destinations.json")
    fronts = load("frontiers.json")
    D = {d["id"]: d for d in dests}
    f = meta["factors"]
    m = meta["model"]
    LONDON = (51.5074, -0.1278)
    DET = m["rail_detour"]
    RM = RailModel(DET)
    FKMH, FOH, LH = m["fly_kmh"], m["fly_overhead_h"], m["longhaul_km"]
    MIN_KM = m["min_km"]

    bad_air, bad_rail, bad_best, bad_time, bad_null, bad_range, bad_min = [], [], [], [], [], [], []
    n = 0

    for okey, o in meta["origins"].items():
        rows = load(f"journeys/{okey}.json")
        mode = o.get("rail", "gb")
        origin_gb = mode == "gb"
        to_london = haversine(o["lat"], o["lon"], *LONDON)

        for r in rows:
            d = D.get(r["id"])
            if not d:
                bad_null.append(f"{okey}:{r['id']} has no destination record")
                continue
            n += 1
            km = haversine(o["lat"], o["lon"], d["lat"], d["lon"])
            dest_gb = d["cc"] == "GB"

            if km < MIN_KM:
                bad_min.append(f"{okey}->{d['name']} is {km:.0f} km, under the {MIN_KM} km floor")

            # --- air -------------------------------------------------------
            fac = (f["fly_domestic"] if (origin_gb and dest_gb)
                   else f["fly_short_economy"] if km < LH else f["fly_long_economy"])
            exp_air = fac * km * 2
            if abs(exp_air - r["fly_kg"]) > 0.15:
                bad_air.append(f"{okey}->{d['name']}: {r['fly_kg']} vs {exp_air:.1f}")

            # --- rail ------------------------------------------------------
            reachable = mode != "none" and d["rail_ok"]
            if not reachable:
                if r["rail_kg"] is not None or r["rail_h"] is not None:
                    bad_null.append(f"{okey}->{d['name']}: rail figure on an unreachable destination")
            else:
                if r["rail_kg"] is None:
                    bad_null.append(f"{okey}->{d['name']}: reachable by rail but no figure")
                else:
                    if origin_gb and dest_gb:
                        rkm = km * DET
                        exp_rail = f["rail_national"] * rkm * 2
                    elif origin_gb or dest_gb:
                        uk = to_london if origin_gb else haversine(*LONDON, d["lat"], d["lon"])
                        intl = haversine(*LONDON, d["lat"], d["lon"]) if origin_gb else to_london
                        rkm = (uk + intl) * DET
                        exp_rail = (uk * DET * f["rail_national"]
                                    + intl * DET * f["rail_international"]) * 2
                    else:
                        rkm = km * DET
                        exp_rail = f["rail_international"] * rkm * 2
                    if abs(exp_rail - r["rail_kg"]) > 0.15:
                        bad_rail.append(f"{okey}->{d['name']}: {r['rail_kg']} vs {exp_rail:.1f}")
                    exp_rh = RM.hours(o["name"], o["cc"], d["lat"], d["lon"], d["cc"])
                    if abs(exp_rh - r["rail_h"]) > 0.15:
                        bad_time.append(f"{okey}->{d['name']} rail time {r['rail_h']} vs {exp_rh:.1f}")

            # --- times, best, ranges --------------------------------------
            exp_fh = km / FKMH + FOH
            if abs(exp_fh - r["fly_h"]) > 0.15:
                bad_time.append(f"{okey}->{d['name']} air time {r['fly_h']} vs {exp_fh:.1f}")

            opts = [(r["fly_kg"], "fly")]
            if r["rail_kg"] is not None:
                opts.append((r["rail_kg"], "rail"))
            want_kg, want_mode = min(opts)
            if r["best_mode"] != want_mode or abs(r["best_kg"] - want_kg) > 0.15:
                bad_best.append(f"{okey}->{d['name']}: best {r['best_mode']}/{r['best_kg']} "
                                f"vs {want_mode}/{want_kg}")

            for k in ("km", "fly_kg", "fly_h", "best_kg"):
                v = r[k]
                if v is None or not math.isfinite(v) or v <= 0:
                    bad_range.append(f"{okey}->{d['name']}: {k}={v}")

    print(f"JOURNEY ARITHMETIC  ({n:,} journeys across {len(meta['origins'])} origins)")
    chk(not bad_air, "air CO2e = correct band factor x distance x 2, every journey",
        "; ".join(bad_air[:3]))
    chk(not bad_rail, "rail CO2e priced per leg on the right railway, every journey",
        "; ".join(bad_rail[:3]))
    chk(not bad_time, "journey times follow the published model", "; ".join(bad_time[:3]))
    chk(not bad_best, "best mode is the lower-carbon of the two", "; ".join(bad_best[:3]))
    chk(not bad_null, "rail figures exist exactly where rail reaches", "; ".join(bad_null[:3]))
    chk(not bad_range, "no zero, negative or non-finite values", "; ".join(bad_range[:3]))
    chk(not bad_min, f"no journey below the {MIN_KM} km floor", "; ".join(bad_min[:3]))

    print("\nCROSS-MODE SANITY")
    # Rail should never emit more than flying: the factors differ by 4x even
    # before the detour allowance. If it ever did, the routing is wrong.
    worse = []
    for okey in meta["origins"]:
        for r in load(f"journeys/{okey}.json"):
            if r["rail_kg"] is not None and r["rail_kg"] >= r["fly_kg"]:
                worse.append(f"{okey}->{D[r['id']]['name']}: rail {r['rail_kg']} >= air {r['fly_kg']}")
    chk(not worse, "rail never emits more than flying the same route", "; ".join(worse[:3]))

    slower = sum(1 for okey in meta["origins"] for r in load(f"journeys/{okey}.json")
                 if r["rail_h"] is not None and r["rail_h"] <= r["fly_h"])
    print(f"  NOTE  rail is faster than flying on {slower:,} journeys "
          f"(short hops where airport overhead dominates)")

    print("\nFRONTIER POINTS AGAINST THEIR JOURNEY RECORD")
    mism = []
    for key, pts in fronts.items():
        _lens, okey, _mth, _b = key.split(":")
        J = {r["id"]: r for r in load(f"journeys/{okey}.json")}
        for p in pts:
            j = J.get(p["id"])
            if not j:
                mism.append(f"{key}: {p['name']} has no journey record")
                continue
            for field in ("km", "fly_kg", "fly_h", "rail_kg", "rail_h"):
                if p.get(field) != j[field]:
                    mism.append(f"{key}: {p['name']}.{field} {p.get(field)} vs {j[field]}")
                    break
    chk(not mism, f"both modes on every frontier point match the journey table "
                  f"({sum(len(v) for v in fronts.values()):,} points)", "; ".join(mism[:3]))

    print()
    if FAIL:
        print(f"FAILED: {len(FAIL)} check(s)")
        return 1
    print("EVERY JOURNEY RECOMPUTES TO THE SAME NUMBER")
    return 0


if __name__ == "__main__":
    sys.exit(main())
