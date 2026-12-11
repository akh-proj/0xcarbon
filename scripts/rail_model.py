"""Rail journey time, door to door, from a network of timetabled hubs.

The first model priced every rail journey at one flat 95 km/h. That is too slow
for high-speed corridors and too fast for the Balkans, and the route ledger
showed by how much: London to Lyon modelled at 12.1 h against 7.9 h on the
timetable, Avignon 14.6 h against 8.7 h. With a 15-hour budget that told
readers to fly to Barcelona, Madrid and Rome, which the train reaches in a day.

This model routes through data/rail_network.json instead:

    overhead + fastest path origin -> hub (timetabled edges, a change penalty
    at every interchange, Eurostar check-in once) + a conventional leg from
    that hub to the destination

and takes the best hub. Carbon is untouched: it still comes from distance, in
build_dataset.py, because emissions follow the track, not the timetable.

It is still a model. Edge times are fastest scheduled services, the last leg is
distance at an average speed, and frequency is folded into one change penalty.
The site labels every result as modelled, and validate_routes.py measures the
model against every journey in the verified ledger.
"""
from __future__ import annotations

import heapq
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NETWORK = json.loads((ROOT / "data" / "rail_network.json").read_text(encoding="utf-8"))
P = NETWORK["params"]


def _hav(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def side(cc: str) -> str:
    """Great Britain reaches the continent only through the Channel Tunnel."""
    return "gb" if cc == "GB" else "eu"


HUBS = {name: (lat, lon, cc) for name, (lat, lon, cc) in NETWORK["hubs"].items()}
ADJ: dict = {h: [] for h in HUBS}
for a, b, hours, _src, *flags in NETWORK["edges"]:
    if a not in HUBS or b not in HUBS:
        raise ValueError(f"rail_network.json: edge {a}-{b} names an unknown hub")
    cost = hours + (P["eurostar_checkin_h"] if "eurostar" in flags else 0.0)
    ADJ[a].append((b, cost))
    ADJ[b].append((a, cost))


def hub_times(origin_hub: str) -> dict:
    """Station-to-station hours from origin_hub to every hub, changes included."""
    best = {origin_hub: 0.0}
    queue = [(0.0, origin_hub)]
    while queue:
        t, u = heapq.heappop(queue)
        if t > best.get(u, math.inf):
            continue
        # Leaving any hub but the first means changing trains there.
        change = 0.0 if u == origin_hub else P["change_h"] + P["transfer_extra_h"].get(u, 0.0)
        for v, cost in ADJ[u]:
            nt = t + change + cost
            if nt < best.get(v, math.inf):
                best[v] = nt
                heapq.heappush(queue, (nt, v))
    return best


class RailModel:
    def __init__(self, detour: float):
        self.detour = detour
        self._times: dict = {}

    def origin_hub(self, name: str) -> str:
        if name not in HUBS:
            raise ValueError(f"origin {name!r} is not a hub in rail_network.json")
        return name

    def hours(self, origin_name: str, origin_cc: str, dlat: float, dlon: float, dcc: str) -> float:
        """Door-to-door hours from an origin city to a destination, one way."""
        o = self.origin_hub(origin_name)
        if o not in self._times:
            self._times[o] = hub_times(o)
        times = self._times[o]
        slow = dcc in P["slow_cc"]
        kmh = P["conv_slow_kmh"] if slow else P["conv_kmh"]
        dside = side(dcc)
        best = math.inf
        for h, t in times.items():
            hlat, hlon, hcc = HUBS[h]
            if side(hcc) != dside:
                continue
            km = _hav(hlat, hlon, dlat, dlon)
            if km <= P["local_km"]:
                leg = 0.0
            else:
                leg = km * self.detour / kmh
                if h != o:
                    # Onward regional trains run often, so this change costs
                    # less than a long-distance connection.
                    leg += P["last_leg_change_h"] + P["transfer_extra_h"].get(h, 0.0)
                # Regional trains rarely cross a border; where the last leg
                # does, the through service is usually sparse or needs a change.
                if hcc != dcc:
                    leg += P["cross_border_leg_h"]
            if t + leg < best:
                best = t + leg
        if best == math.inf:
            raise ValueError(f"no rail path from {origin_name} to ({dlat}, {dlon})")
        return P["overhead_h"] + best
