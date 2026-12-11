"""Download every upstream dataset the 0xcarbon pipeline depends on.

Idempotent: files already present are skipped unless --force is given.
Writes data/raw/<source>/... plus a provenance record at data/raw/provenance.json.

All sources are openly licensed - see data/SOURCES.md for terms and attribution.
"""
import argparse
import hashlib
import io
import json
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"

TIMEOUT = 120
UA = {"User-Agent": "0xcarbon-dataset-builder/0.1 (+https://0xcarbon.com)"}

# name -> (subdir, filename, url, unzip?)
FILES = [
    ("geonames_cities15000", "geonames", "cities15000.zip",
     "https://download.geonames.org/export/dump/cities15000.zip", True),
    ("geonames_countryinfo", "geonames", "countryInfo.txt",
     "https://download.geonames.org/export/dump/countryInfo.txt", False),
    ("ourairports_airports", "ourairports", "airports.csv",
     "https://davidmegginson.github.io/ourairports-data/airports.csv", False),
    ("defra_2026_flat", "defra", "ghg-conversion-factors-2026-flat-format-revised.xlsx",
     "https://assets.publishing.service.gov.uk/media/6a6c9748862aaf18d9c62ac9/ghg-conversion-factors-2026-flat-format-revised.xlsx", False),
    ("defra_2026_full", "defra", "ghg-conversion-factors-2026-full-set.xlsx",
     "https://assets.publishing.service.gov.uk/media/6a29392bade52dc0882218a8/ghg-conversion-factors-2026-full-set.xlsx", False),
    ("defra_2026_methodology", "defra", "2026-GHG-conversion-factors-methodology-report.pdf",
     "https://assets.publishing.service.gov.uk/media/6a2940543b15d05a7ce3202e/2026-GHG-conversion-factors-methodology-report.pdf", False),
    # Natural Earth is public domain; 110m is plenty for a continental basemap.
    ("naturalearth_110m", "naturalearth", "ne_110m_admin_0_countries.geojson",
     "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_110m_admin_0_countries.geojson", False),
    ("google_tim", "tim", "travel-impact-model-main.zip",
     "https://codeload.github.com/google/travel-impact-model/zip/refs/heads/main", True),
]

# World Bank indicators: code -> filename
# NOTE: ST.INT.ARVL has no data after 2019. Kept as a global fallback only;
# the primary crowding source is Eurostat below, which is current to 2025.
WB_INDICATORS = {
    "ST.INT.ARVL": "tourism_arrivals.json",   # International tourism, number of arrivals
    "SP.POP.TOTL": "population.json",         # Total population (for arrivals per capita)
}

# Eurostat datasets: code -> (filename, description)
# Crowding = nights spent / resident population, at NUTS 3 level.
EUROSTAT = {
    "tour_occ_nin2":    ("nights_spent_nuts3.json", "Nights spent at tourist accommodation, NUTS 3"),
    "tour_occ_ninat":   ("nights_spent_country.json", "Nights spent at tourist accommodation, country"),
    "demo_r_pjanaggr3": ("population_nuts3.json", "Population on 1 January, NUTS 3"),
}


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path, force: bool) -> bool:
    """Return True if a fetch actually happened."""
    if dest.exists() and not force:
        print(f"  skip     {dest.name} (exists, {dest.stat().st_size:,} bytes)")
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with requests.get(url, timeout=TIMEOUT, stream=True, headers=UA) as r:
        r.raise_for_status()
        with tmp.open("wb") as fh:
            for chunk in r.iter_content(1 << 16):
                fh.write(chunk)
    tmp.replace(dest)
    print(f"  fetched  {dest.name} ({dest.stat().st_size:,} bytes)")
    return True


def fetch_worldbank(code: str, dest: Path, force: bool) -> None:
    if dest.exists() and not force:
        print(f"  skip     {dest.name} (exists, {dest.stat().st_size:,} bytes)")
        return
    rows, page = [], 1
    while True:
        r = requests.get(
            f"https://api.worldbank.org/v2/country/all/indicator/{code}",
            params={"format": "json", "per_page": 20000, "page": page},
            timeout=TIMEOUT, headers=UA,
        )
        r.raise_for_status()
        payload = r.json()
        if not isinstance(payload, list) or len(payload) < 2 or payload[1] is None:
            break
        meta, data = payload[0], payload[1]
        rows.extend(data)
        if page >= int(meta.get("pages", 1)):
            break
        page += 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  fetched  {dest.name} ({len(rows):,} rows, {dest.stat().st_size:,} bytes)")


def fetch_eurostat(code: str, dest: Path, force: bool) -> None:
    if dest.exists() and not force:
        print(f"  skip     {dest.name} (exists, {dest.stat().st_size:,} bytes)")
        return
    r = requests.get(
        "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/" + code,
        params={"format": "JSON", "lang": "EN"}, timeout=TIMEOUT, headers=UA,
    )
    r.raise_for_status()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(r.content)
    print(f"  fetched  {dest.name} ({dest.stat().st_size:,} bytes)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="re-download even if present")
    args = ap.parse_args()

    RAW.mkdir(parents=True, exist_ok=True)
    print(f"Writing to {RAW}\n")

    print("Static files")
    for name, sub, fname, url, do_unzip in FILES:
        dest = RAW / sub / fname
        try:
            download(url, dest, args.force)
        except Exception as exc:
            print(f"  FAILED   {fname}: {type(exc).__name__}: {exc}")
            continue
        if do_unzip:
            try:
                with zipfile.ZipFile(dest) as zf:
                    zf.extractall(dest.parent)
                print(f"           unzipped -> {dest.parent.name}/")
            except Exception as exc:
                print(f"  FAILED   unzip {fname}: {exc}")

    print("\nWorld Bank indicators")
    for code, fname in WB_INDICATORS.items():
        try:
            fetch_worldbank(code, RAW / "worldbank" / fname, args.force)
        except Exception as exc:
            print(f"  FAILED   {code}: {type(exc).__name__}: {exc}")

    print("")
    print("Eurostat datasets")
    for code, (fname, desc) in EUROSTAT.items():
        try:
            fetch_eurostat(code, RAW / "eurostat" / fname, args.force)
        except Exception as exc:
            print(f"  FAILED   {code}: {type(exc).__name__}: {exc}")

    # provenance
    print("\nRecording provenance")
    prov = {"generated_at": datetime.now(timezone.utc).isoformat(), "files": {}}
    for path in sorted(RAW.rglob("*")):
        if path.is_file() and path.name != "provenance.json" and not path.name.endswith(".part"):
            prov["files"][str(path.relative_to(RAW)).replace("\\", "/")] = {
                "bytes": path.stat().st_size,
                "sha256": sha256_of(path),
            }
    (RAW / "provenance.json").write_text(
        json.dumps(prov, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  {len(prov['files'])} files recorded in provenance.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
