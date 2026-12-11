# Route-and-stay ledger

One file per origin–destination pair: `<origin>--<destination-slug>.json`.
The origin key is from `data/origins.json`; the destination slug is the one in
the page URL (`/where/<slug>/`). `_template.json` is the blank.

This is the site's one hand-made asset. Everything else is computed from
distance; these files are what a person checked against a timetable on a
named date. They exist because the distance model is fit for ranking two
thousand places and unfit for planning a day: London–Lyon models at about
twelve hours and is under six by timetable.

## Status

| status | meaning | effect on the site |
|---|---|---|
| `draft` | structure filled in, timetable not yet checked | none |
| `verified` | both directions checked on the `checked` date, sources recorded | the journey cell shows `door_to_door_hours` with a ✓ and the model in a tooltip; the destination page gains a "Verified route" section |
| `rejected` | checked and found not to be a sensible trip | none, but the reason is kept in `notes` so nobody rechecks it |

Only `verified` reaches a page. `python scripts/validate_routes.py` runs in
`npm run check` and refuses a verified record that is missing anything below.

## What "verified" requires

- `checked`: the date the timetable was looked at, `YYYY-MM-DD`, not in the future.
  A record older than 180 days is flagged stale and should be rechecked.
- `travel_dates_checked`: which dates were looked up. Timetables differ by
  season and weekday; say which one this was.
- `outward` and `return`, each with at least one leg carrying `from`, `to`,
  `operator` and `duration_min` from the operator's own timetable, plus
  `typical_total_min` station-to-station including transfers.
- `door_to_door_hours`: the number the site shows. Rule: the mean of the two
  directions' `typical_total_min`, in hours, **plus 2.0 h** — the same overhead
  the distance model adds for getting to the station, check-in and the walk at
  the far end — so the two figures are comparable like for like. Eurostar's
  own advice is 75 min before departure in London and 45–60 min on the
  continent, which the 2 h covers. Never less than `typical_total_min / 60`.
- `services_per_day`: departures (or, for a connection, itineraries) with
  Standard seats available when searched on the date. Null when the count of
  workable end-to-end combinations was not established; say so in `notes`.
- `arrival_station`, `local_transport`, and at least one `stay_areas` entry
  saying which neighbourhood suits the trip and how it is reached from the
  station.
- At least one `sources` entry with `url` and `accessed`. Operator pages
  first; Seat 61 or similar as a second source, not the only one.

## What it must not become

Not a guide to every destination. Six candidates were chosen (Lille, Bruges,
Lyon, Avignon, Montpellier, Bordeaux, all from London) because they are
reachable by high-speed rail with at most one change and can be checked by
hand in an evening. Add a record when a page is going to promote a route as
practical, and not before. The model is never edited to agree with a record.

## Sources worth using

- Eurostar: https://www.eurostar.com/uk-en (London–Lille, London–Paris, London–Brussels, and its onward-connection pages)
- SNCF Connect: https://www.sncf-connect.com/en-en/ (TGV INOUI / OUIGO onward legs)
- SNCB: https://www.belgiantrain.be/en (Brussels–Bruges)
- The Man in Seat 61: https://www.seat61.com/ (route logic and transfer advice, as a second source)
