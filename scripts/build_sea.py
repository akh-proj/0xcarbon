"""Sea temperature by month for coastal destinations.

Source: NOAA OISST v2.1 (daily, 0.25 degree), via the NOAA CoastWatch ERDDAP
server - a US Government work, public domain, no account. Chosen over the
Open-Meteo marine API because the free Open-Meteo tier is non-commercial
(see build_dataset.py and data/SOURCES.md).

Same window as the air climate: 2023-2024. Every fifth day is sampled (about
six days a month, twelve per calendar month over two years); sea temperature
moves slowly enough that the monthly mean is stable to a tenth of a degree.

A destination gets a sea temperature when an ocean cell lies within
MAX_KM of it - the nearest one. Inland places get none. Lakes are not in
OISST, so a lakeside town has no sea temperature, correctly.

  python scripts/build_sea.py            # offline: use data/raw/noaa_oisst/
  python scripts/build_sea.py --fetch    # download missing months first

Output: data/cache/sea_v1.json  {id: {"km": 3.1, "sea": {"1": 18.2, ...}}}
"""
import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import requests
from scipy.io import netcdf_file

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw" / "noaa_oisst"
OUT = ROOT / "data" / "cache" / "sea_v1.json"
DEST = ROOT / "data" / "dataset" / "destinations.json"
ERDDAP = "https://coastwatch.pfeg.noaa.gov/erddap/griddap/ncdcOisst21Agg_LonPM180.nc"
BOX = {"lat": (23.0, 71.0), "lon": (-27.0, 46.0)}
YEARS = (2023, 2024)
STRIDE = 5
MAX_KM = 25.0
UA = {"User-Agent": "0xcarbon.com dataset build (open data, CC BY 4.0)"}


def month_file(y: int, m: int) -> Path:
    return RAW / f"oisst_{y}-{m:02d}.nc"


def fetch(y: int, m: int) -> None:
    p = month_file(y, m)
    if p.exists() and p.stat().st_size > 0:
        return
    end = f"{y + (m == 12)}-{(m % 12) + 1:02d}-01"
    last = time.strftime("%Y-%m-%d", time.gmtime(time.mktime(time.strptime(end, "%Y-%m-%d")) - 86400))
    q = (f"?sst[({y}-{m:02d}-01T12:00:00Z):{STRIDE}:({last}T12:00:00Z)][(0.0)]"
         f"[({BOX['lat'][0]}):1:({BOX['lat'][1]})][({BOX['lon'][0]}):1:({BOX['lon'][1]})]")
    for attempt in range(6):
        try:
            r = requests.get(ERDDAP + q, timeout=600, headers=UA)
            r.raise_for_status()
            RAW.mkdir(parents=True, exist_ok=True)
            p.write_bytes(r.content)
            print(f"  {p.name} {len(r.content):,} bytes")
            return
        except requests.exceptions.RequestException as e:
            print(f"  {p.name} attempt {attempt + 1}: {str(e)[:80]}")
            time.sleep(30 * (attempt + 1))
    raise RuntimeError(f"could not fetch {p.name}")


def load(y: int, m: int):
    with netcdf_file(month_file(y, m), "r", mmap=False) as f:
        lat = f.variables["latitude"][:].copy()
        lon = f.variables["longitude"][:].copy()
        v = f.variables["sst"]
        sst = v[:].astype("float64")[:, 0, :, :]
        fill = getattr(v, "_FillValue", None)
        if fill is not None:
            sst[sst == fill] = np.nan
        sst[(sst < -5) | (sst > 40)] = np.nan
        return lat, lon, np.nanmean(sst, axis=0)


def km(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2 +
         math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    args = ap.parse_args()
    months = [(y, m) for y in YEARS for m in range(1, 13)]
    if args.fetch:
        for y, m in months:
            fetch(y, m)
    missing = [month_file(y, m).name for y, m in months if not month_file(y, m).exists()]
    if missing:
        sys.exit(f"missing raw files ({len(missing)}): run with --fetch")

    # Monthly mean per calendar month over both years.
    grids = {}
    lat = lon = None
    for y, m in months:
        lat, lon, g = load(y, m)
        grids.setdefault(m, []).append(g)
    clim = {m: np.nanmean(np.stack(gs), axis=0) for m, gs in grids.items()}
    ocean = ~np.isnan(clim[1])
    for m in clim:
        ocean &= ~np.isnan(clim[m])

    dests = json.loads(DEST.read_text(encoding="utf-8"))
    out, n = {}, 0
    for d in dests:
        i0 = int(np.argmin(np.abs(lat - d["lat"])))
        j0 = int(np.argmin(np.abs(lon - d["lon"])))
        best = None
        for i in range(max(i0 - 2, 0), min(i0 + 3, len(lat))):
            for j in range(max(j0 - 2, 0), min(j0 + 3, len(lon))):
                if ocean[i, j]:
                    k = km(d["lat"], d["lon"], float(lat[i]), float(lon[j]))
                    if k <= MAX_KM and (best is None or k < best[0]):
                        best = (k, i, j)
        if best:
            k, i, j = best
            out[d["id"]] = {"km": round(k, 1),
                            "sea": {str(m): round(float(clim[m][i, j]), 1) for m in range(1, 13)}}
            n += 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"sea temperature: {n:,} of {len(dests):,} destinations within {MAX_KM:.0f} km of open sea -> {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
