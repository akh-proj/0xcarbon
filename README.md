# 0xCarbon — an open carbon-versus-climate engine for travel

**0xCarbon answers the question people actually ask before a trip — "where can I go
that is warm (or sunny, or cool) in this month?" — and shows which places give the
most of it for the least carbon.** It is the open engine behind
[0xcarbon.com](https://0xcarbon.com/), a non-commercial, ad-free, cookieless site.

Most carbon calculators are receipts: you tell them a trip you have already chosen
and they tell you what it cost. 0xCarbon works before the decision. For every
departure city and month it computes, for every destination, the journey's carbon
(by rail and by air) and the destination's climate, and keeps only the
**Pareto frontier**: a place appears only if nowhere else is both better for what you
want and lower in carbon. The frontier usually has a cliff — a point where one more
degree of warmth costs an order of magnitude more carbon — and showing that cliff is
the point.

## What is in this repository

| Path | What it is |
|---|---|
| `scripts/build_dataset.py` | The pipeline: places, distances, carbon, climate, the frontiers and rankings |
| `scripts/rail_model.py` | Rail time model over a 119-hub, 238-edge European network (`data/rail_network.json`) |
| `scripts/fetch_sources.py` | Downloads the raw public sources into `data/raw/` (not committed; large) |
| `scripts/build_highs.py`, `build_sea.py` | Afternoon highs (NASA POWER / MERRA-2) and sea temperature (NOAA OISST) |
| `scripts/build_popularity.py`, `build_wikidata.py`, `build_tourism.py` | Tie-breaking by how well known a place is (Wikidata, Wikipedia page views, Eurostat) |
| `scripts/validate_journeys.py` | Recomputes every journey and frontier point independently and checks they match |
| `data/routes/` | Rail itineraries checked by hand against operator timetables, with dates |
| `data/cache/` | Climate, sea and afternoon-high caches, so the dataset rebuilds without re-fetching |
| `data/dataset/` | The generated dataset: 2,723 destinations, 32 departure cities, all journeys and frontiers |

## The dataset in numbers (generated 12 November 2026)

- **2,723 destinations** in 46 countries across Europe and around the Mediterranean, **32 departure cities** in 16 countries.
- Three questions ("lenses"): warmest, sunniest, coolest — for every month.
- Carbon from the **UK Government GHG Conversion Factors 2026** (DESNZ/DEFRA, v1.2), applied to
  great-circle distance with a 1.3× rail detour allowance; flights include radiative forcing.
- Rail times from a **119-hub network model**. Checked against six real timetabled itineraries,
  the model is within **7.1 %** at worst (mean absolute error 3.6 %).
- `validate_journeys.py` recomputes all 44,570 frontier points from the journey tables and fails on any mismatch.

## Run it

```sh
python -m pip install -r requirements.txt

# Check the committed dataset (no network needed)
python scripts/validate_journeys.py

# Rebuild from sources: fetch the raw public data (about 260 MB), then build.
python scripts/fetch_sources.py
python scripts/build_dataset.py
```

`build_dataset.py` is offline by default and builds from `data/cache/`. Re-fetching climate is
deliberately gated; see `data/SOURCES.md`.

## Sources and licences

Every input is public, and every one is listed with its licence, access date and caveats in
[`data/SOURCES.md`](data/SOURCES.md). In short: UK Government conversion factors (Open Government
Licence v3.0); Google Travel Impact Model methodology (CC BY 4.0); GeoNames (CC BY 4.0); OurAirports
(public domain); Open-Meteo / ERA5 reanalysis (CC BY 4.0); NASA POWER (open); NOAA OISST (public domain);
Eurostat (reuse with attribution); World Bank (CC BY 4.0); Wikidata (CC0).

- **Code** in this repository: [MIT licence](LICENSE).
- **Data** in `data/`: [CC BY 4.0](DATA_LICENSE.md). Please credit "0xCarbon (0xcarbon.com)" and keep
  the upstream attributions in `data/dataset/meta.json`.

## Known weaknesses

- Most rail journey times are **modelled**, not timetabled. Only the routes in `data/routes/` are checked.
- Distances are great-circle with a fixed detour factor; real track geometry differs by corridor.
- Hotel-night emissions exist only where DEFRA publishes a country factor; elsewhere the engine says nothing rather than borrowing one.
- Climate is a 2023–2024 baseline, not a forecast.

## Where it is going

1. **Timetable-verified routing** — GTFS / NeTEx timetables and OpenStreetMap rail geometry in place of the
   model, with a stated error bound on every journey.
2. **An open, agent-readable interface** — a documented API and protocol with provenance on every figure,
   so travel tools and AI assistants can cite the number and its source.
3. **Multi-origin siting** — where should a group, a workshop or a conference meet to minimise total travel carbon?
4. **South Asia** — the same engine for rail corridors in Pakistan and the region.
5. **Automated yearly refresh** when new conversion factors are published.

## Who makes it

0xCarbon is made by [Dr Ahmad Kamal Hassan](https://akhassan.com/), an engineer and academic working on
optimisation, wireless communication and energy. It has been designed, directed and maintained by him;
much of the code, research and drafting is done with AI tools under his direction, and every figure is
recomputed by the automated checks above.

Corrections and questions: hello@0xcarbon.com, or open an issue.
