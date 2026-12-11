# Data sources

Every dataset the 0xcarbon pipeline depends on, with its licence and
attribution requirement. Re-fetch everything with:

    python scripts/fetch_sources.py          # skips files already present
    python scripts/fetch_sources.py --force  # re-download

Raw files land in `data/raw/` and are recorded with size and SHA-256 in
`data/raw/provenance.json`. Downloaded 2026-09-02.

---

## GeoNames — destination list and coordinates

- `data/raw/geonames/cities15000.txt` — 34,129 cities with population > 15,000
- `data/raw/geonames/countryInfo.txt` — country codes, capitals, continent
- Source: https://download.geonames.org/export/dump/
- **Licence: CC BY 4.0** — attribution required.

## NOAA OISST v2.1 — sea temperature (added 2026-10-08)

- `data/raw/noaa_oisst/oisst_YYYY-MM.nc` — 24 monthly files, 2023–2024, every
  fifth day, box 23–71 °N, 27 °W–46 °E, 0.25° grid (not committed; ~32 MB)
- Source: https://coastwatch.pfeg.noaa.gov/erddap/griddap/ncdcOisst21Agg_LonPM180
- Built by `python scripts/build_sea.py [--fetch]` into `data/cache/sea_v1.json`
  (649 of 2,724 destinations within 25 km of open sea); `build_dataset.py`
  attaches it as `climate.sea` and to ranking rows. Never a frontier axis.
- **Licence: public domain** (US Government work). Credited on /methodology/.
- Chosen over the Open-Meteo marine API, whose free tier is non-commercial.

## Wikivoyage — one-sentence place descriptions (added 2026-10-08)

- `data/intros.json` — first sentence of the lead of each destination's English
  Wikivoyage guide, for the 777 destinations with a page and a guide (735 usable;
  district guides and hatnotes dropped). Built by `python scripts/build_intros.py`.
- Shown on the destination's own page and on month hubs, never on lens pages
  (the same sentence repeated across hundreds of pages reads as duplication).
- **Licence: CC BY-SA 4.0** — every use links the guide and names the licence.
- Fixed 2026-10-09: build_wikidata.py's geosearch fallback accepted district
  subpages ("Barcelona/Eixample", "Madrid/Sol-Letras-Lavapiés", "Venice/San Marco")
  as the city's guide. It now skips "City/District" titles; the three are the
  city guides again, with their intros.

## OurAirports — airport list for origins

- `data/raw/ourairports/airports.csv` — 86,020 airports (all types)
- Source: https://davidmegginson.github.io/ourairports-data/
- **Licence: public domain.** No attribution required, but courteous to credit.
- Needs filtering: `type` in (large_airport, medium_airport),
  `scheduled_service` = yes, and a non-empty `iata_code`.

## DEFRA / UK DESNZ — emissions factors (2026 set, published 31 Jul 2026)

- `ghg-conversion-factors-2026-flat-format-revised.xlsx` — machine-readable,
  sheet `Factors by Category`, header on row 6, 8,740 data rows
- `ghg-conversion-factors-2026-full-set.xlsx` — human-readable
- `2026-GHG-conversion-factors-methodology-report.pdf` — methodology
- Source: https://www.gov.uk/government/collections/government-conversion-factors-for-company-reporting
- **Licence: Open Government Licence v3.0** — commercial use permitted with
  attribution. Next update June 2027.

Key factors (kg CO2e per passenger-km, "with RF" includes radiative forcing):

| Mode | Factor |
|---|---:|
| Flight, domestic, average passenger | 0.22928 |
| Flight, short-haul, economy | 0.12576 |
| Flight, long-haul, economy | 0.11704 |
| Rail, national | 0.03092 |
| **Rail, international** | **0.01135** |
| Ferry, foot passenger | 0.01871 |

Also available and worth using: **`Hotel stay`** — 55 countries, kg CO2e per
room per night (UK 10.4, London 11.5, China 53.5, Costa Rica 4.7). Some
countries are null and need a fallback. This lets the trip footprint include
accommodation, not just the journey.

## Google Travel Impact Model — flight emissions methodology

- `data/raw/tim/travel-impact-model-main/` — TIM 3.0.0
- Source: https://github.com/google/travel-impact-model
- **Licence: CC BY 4.0** (the repo's LICENSE file is Attribution 4.0
  International, *not* ShareAlike). Note the emissions data served by the
  TIM *API* is documented separately as CC BY-SA 4.0 — check those terms
  before using API output rather than the published methodology.
- **This repo is documentation, not runnable code.** It specifies the model;
  it does not implement it. Computing TIM figures locally means implementing
  the methodology; otherwise the API is needed, which requires credentials.
- TIM covers the flight segment only, not the door-to-door journey.

## Eurostat — crowding (primary source)

- `nights_spent_nuts3.json` — nights spent at tourist accommodation,
  NUTS 3 region, 1,870 regions, 1990–2025, updated 2 Jul 2026
- `nights_spent_country.json` — same, country level
- `population_nuts3.json` — population on 1 January, NUTS 3, updated 28 Aug 2026
- Source: https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/
- **Licence: Eurostat reuse policy** — reuse permitted with attribution.
- Crowding = nights spent / resident population, per NUTS 3 region.

## World Bank — crowding (global fallback only)

- `tourism_arrivals.json` (ST.INT.ARVL), `population.json` (SP.POP.TOTL)
- Source: https://api.worldbank.org/v2/
- **Licence: CC BY 4.0** — attribution required.
- **Caveat: ST.INT.ARVL has no data after 2019.** Six years stale and
  pre-COVID. Use Eurostat for anywhere in Europe; treat this as a rough
  global fallback only.

## NASA POWER — afternoon highs (well-known places only)

- Source: https://power.larc.nasa.gov/ — Daily API, parameter `T2M_MAX`
  (daily maximum air temperature at 2 m), community AG, from NASA GMAO
  MERRA-2 (about 0.5 x 0.625 degree). No account, no key.
- Pulled 12 Nov 2026 by `scripts/build_highs.py --fetch` into
  `data/raw/nasa_power/<geonames id>.json` (not committed); the monthly
  figures are in `data/cache/highs_v1.json` (committed), and the site builds
  from that file alone.
- Window 2023-2024, the same as the air climate and the sea. The figure is the
  mean of the daily maxima in each calendar month.
- **Licence: open.** NASA Earth science data are free to use for any purpose
  (CC0 by default, earthdata.nasa.gov data-use guidance, read 12 Nov 2026).
  POWER asks to be cited with the service name and the date accessed, which
  /methodology/ does; NASA's name must not be used to imply endorsement.
- Known limit, and what is published because of it: a grid cell is not the
  town. Against station normals for 35 well-known places (12 Nov 2026) the
  January high has a median error of 0.8 C (25 within 1.5 C); the July high
  3 C (sea cells under-read, inland cells over-read a coast). Only November
  to March is written to the cache, and a month is dropped where the high is
  under 1 C or over 7 C above the site's own daily mean for the place.
- Rejected on 12 Nov 2026: NOAA GSOD station data (its readme bars commercial
  use of non-US data, WMO Resolution 40); raw ERA5 / ERA5-Land cells from the
  Open-Meteo open-data bucket (same grid problem without Open-Meteo's
  downscaling: Tenerife, Funchal 3-5 C low).
- Why not the ERA5 daily maximum the first pull fetched: it was dropped from
  the cache, and the free Open-Meteo API is non-commercial (next section).

## Open-Meteo — climate (pulled once; further pulls frozen)

**Status:** the cache (`data/cache/climate_v2.json`) is complete for the
current pool of 2,754 destinations. Final pull 3 Sep 2026. The site builds
from the cache alone; nothing calls Open-Meteo at build or at request time.

**Frozen, 14 Sep 2026.** The free hosted API is documented as non-commercial
and the site then carried affiliate links. Whether the original pull was within
the terms at the time is unresolved; what was decided is that no further pull
happens until the access terms are settled - a commercial Open-Meteo plan, or
a permitted source such as a direct Copernicus ERA5 monthly-means extraction
(CC BY-style licence, but its own setup and provenance work). This gates any
new origin or wider pool.

**Update, 11 Dec 2026.** 0xCarbon is now non-commercial: every affiliate link
was removed. That removes the conflict with the free API's non-commercial
terms for future pulls; the freeze stays until the owner re-checks the
current terms and lifts it. A direct Copernicus ERA5 extraction remains the
preferred long-term source because it is reproducible by anyone.

`build_dataset.py` is offline by default. Fetching needs both
`--fetch-climate` and `OPEN_METEO_TERMS_OK=1` in the environment, and the
person setting that variable is asserting the terms have been checked.

    python scripts/build_dataset.py                       # offline, from cache
    OPEN_METEO_TERMS_OK=1 python scripts/build_dataset.py --stage climate --fetch-climate


- Not in `data/raw/` — it is queried per destination when the dataset is
  built, then baked into the output.
- Source: https://open-meteo.com/ (ERA5 reanalysis, 1940–present)
- **Licence: CC BY 4.0** — commercial use permitted with attribution. The
  free API tier is documented as non-commercial; pulling once into our own
  dataset and serving from static files is the intended pattern, but check
  current terms before a large pull.

## Wikidata, Wikivoyage, Wikipedia page views, Wikimedia Commons (added 23–24 Sep 2026)

- `data/raw/wikidata/by_geonames.json` — `scripts/build_wikidata.py`. Each
  destination joined to its Wikidata item on GeoNames ID (P1566): the item,
  its image (P18), and its English Wikipedia and Wikivoyage articles. Where
  the GeoNames ID sits only on a statistical item with no articles, a
  Wikivoyage guide within 15 km whose title is the place's name is used
  (`voyage_by: geosearch`). **Wikidata: CC0.**
- `data/raw/wikidata/wiki_views.json`, `voyage_views.json` —
  `scripts/build_popularity.py`. Page views, user agents only, Sept 2025 to
  Aug 2026, from the Wikimedia pageviews API. Counts, not content.
- Used only by the plain rankings (`rankings.json`): a place is listed if it
  has a Wikivoyage guide and at least 40,000 Wikipedia readers a year. The
  frontiers never read any of it.
- `data/images.json`, `public/images/where/` — `scripts/build_images.py`.
  One photograph per destination page, from the P18 file on **Wikimedia
  Commons**, kept only under CC0, public domain, CC BY or CC BY-SA, as the
  file's own Commons page records. Every use shows the author and the
  licence with links. Resized to 800 px and 240 px WebP; not otherwise altered
  (tall images are cropped to 4:3 from the centre).

---

## Attribution block for the site

Every source below requires or invites credit. Put this in the footer and on
the methodology page:

> Emissions factors: UK Government GHG Conversion Factors 2026 (DESNZ/DEFRA),
> Open Government Licence v3.0. Flight emissions methodology: Google Travel
> Impact Model, CC BY 4.0. Place data: GeoNames, CC BY 4.0. Airports:
> OurAirports, public domain. Tourism and population: Eurostat and World Bank,
> CC BY 4.0. Climate: Open-Meteo (ERA5), CC BY 4.0.

## 2027 UK bank holidays and council term-date examples (`data/sources-2027.json`)

Fetched directly on `2026-12-07` from official `.gov.uk` endpoints:
- UK Government Bank Holidays JSON API (`https://www.gov.uk/bank-holidays.json`, OGL v3.0): 2027 England & Wales, Scotland, and Northern Ireland bank holidays.
- GOV.UK school term and holiday dates finder (`https://www.gov.uk/school-term-holiday-dates`, OGL v3.0): confirms UK local councils set school term dates individually.
- Example published 2026/27 local authority calendars: Birmingham City Council (`https://www.birmingham.gov.uk/info/20014/schools_and_learning/685/school_term_dates`), Leeds City Council (`https://www.leeds.gov.uk/schools-and-education/school-holidays-and-term-dates`), and City of Edinburgh Council (`https://www.edinburgh.gov.uk/schools/term-dates`).
