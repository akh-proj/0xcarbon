"""Attach tourism intensity to destinations, where Eurostat covers them.

Nights spent at tourist accommodation per resident, by NUTS 3 region, mapped
onto each destination by point-in-polygon.

    python scripts/build_tourism.py     ->  data/raw/eurostat/tourism_by_dest.json

This is CONTEXT, never a filter. Coverage is partial - Eurostat's UK series
stops in 2016 and only at NUTS 2, and North Africa and the Levant are absent
entirely - so filtering the pool on it would quietly bias every frontier
toward the uncovered regions, which happen to be the warmest ones. Displaying
it where it exists is safe; selecting on it is not.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

# Region names carry diacritics; the Windows console default cannot print them.
sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw" / "eurostat"
OUT = RAW / "tourism_by_dest.json"


def point_in_ring(lon: float, lat: float, ring) -> bool:
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat):
            x = (xj - xi) * (lat - yi) / (yj - yi) + xi
            if lon < x:
                inside = not inside
        j = i
    return inside


def in_feature(lon: float, lat: float, poly) -> bool:
    """Outer ring minus holes."""
    if not point_in_ring(lon, lat, poly[0]):
        return False
    return not any(point_in_ring(lon, lat, hole) for hole in poly[1:])


def decode(js: dict, want: dict[str, str]) -> dict[str, dict[int, float]]:
    """Pull one slice out of a JSON-stat cube: {geo: {year: value}}."""
    ids, size = js["id"], js["size"]
    cats = {d: js["dimension"][d]["category"]["index"] for d in ids}
    strides = [1] * len(size)
    for i in range(len(size) - 2, -1, -1):
        strides[i] = strides[i + 1] * size[i + 1]

    fixed = {}
    for dim, code in want.items():
        if dim not in cats:
            continue
        if code not in cats[dim]:
            raise SystemExit(f"{dim}={code} not in this cube; options: {list(cats[dim])[:8]}")
        fixed[ids.index(dim)] = cats[dim][code]

    gi, ti = ids.index("geo"), ids.index("time")
    inv_geo = {v: k for k, v in cats["geo"].items()}
    inv_time = {v: k for k, v in cats["time"].items()}

    out: dict[str, dict[int, float]] = {}
    for key, val in js["value"].items():
        n = int(key)
        coords = [(n // strides[i]) % size[i] for i in range(len(size))]
        if any(coords[i] != v for i, v in fixed.items()):
            continue
        g, t = inv_geo.get(coords[gi]), inv_time.get(coords[ti])
        if g is None or t is None or val is None:
            continue
        out.setdefault(g, {})[int(t)] = float(val)
    return out


def main() -> int:
    dests = json.loads((ROOT / "data" / "dataset" / "destinations.json").read_text(encoding="utf-8"))
    geo = json.loads((RAW / "NUTS_RG_10M_2024_4326_LEVL_3.geojson").read_text(encoding="utf-8"))

    # Bounding boxes first: 2,764 points against 1,345 regions is otherwise slow.
    regions = []
    for f in geo["features"]:
        g = f.get("geometry") or {}
        polys = ([g["coordinates"]] if g.get("type") == "Polygon"
                 else g.get("coordinates", []) if g.get("type") == "MultiPolygon" else [])
        if not polys:
            continue
        xs = [c[0] for p in polys for c in p[0]]
        ys = [c[1] for p in polys for c in p[0]]
        regions.append((f["properties"]["NUTS_ID"], f["properties"].get("NUTS_NAME"),
                        min(xs), min(ys), max(xs), max(ys), polys))
    print(f"  {len(regions)} NUTS 3 regions loaded")

    hits, misses = {}, 0
    for d in dests:
        lon, lat = d["lon"], d["lat"]
        found = None
        for nid, name, x0, y0, x1, y1, polys in regions:
            if not (x0 <= lon <= x1 and y0 <= lat <= y1):
                continue
            if any(in_feature(lon, lat, p) for p in polys):
                found = (nid, name)
                break
        if found:
            hits[d["id"]] = found
        else:
            misses += 1
    print(f"  mapped {len(hits):,} of {len(dests):,} destinations to a region "
          f"({misses:,} outside Eurostat's coverage)")

    nights = decode(json.loads((RAW / "nights_spent_nuts3.json").read_text(encoding="utf-8")),
                    {"unit": "NR", "c_resid": "TOTAL", "nace_r2": "I551-I553"})
    pop = decode(json.loads((RAW / "population_nuts3.json").read_text(encoding="utf-8")),
                 {"sex": "T", "age": "TOTAL"})
    print(f"  nights series: {len(nights):,} regions   population series: {len(pop):,} regions")

    def latest(series: dict[int, float], floor: int = 2018):
        yrs = [y for y in series if y >= floor]
        return (max(yrs), series[max(yrs)]) if yrs else (None, None)

    out = {}
    for did, (nid, name) in hits.items():
        ny, nv = latest(nights.get(nid, {}))
        py, pv = latest(pop.get(nid, {}))
        if nv is None:
            continue
        rec = {"nuts": nid, "region": name, "nights": nv, "nights_year": ny}
        if pv:
            rec["per_resident"] = round(nv / pv, 1)
            rec["pop_year"] = py
        out[did] = rec

    OUT.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    withper = sum(1 for v in out.values() if "per_resident" in v)
    print(f"  {len(out):,} destinations have tourism figures "
          f"({withper:,} with nights per resident)")

    ranked = sorted((v for v in out.values() if "per_resident" in v),
                    key=lambda v: -v["per_resident"])
    print("\n  most tourist-dense regions in the pool:")
    for v in ranked[:6]:
        print(f"     {v['per_resident']:>8,.0f} nights per resident  {v['region']}")
    print("  least:")
    for v in ranked[-4:]:
        print(f"     {v['per_resident']:>8,.1f} nights per resident  {v['region']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
