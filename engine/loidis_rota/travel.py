"""Travel time estimates.

Prototype only: straight-line distance times a road factor, at a typical speed for each
travel mode, plus a fixed overhead (parking, waiting for a bus). Replace with road
routing (OSRM or Google Maps) before real use.
"""

from __future__ import annotations

import math

from .models import Location

ROAD_FACTOR = 1.40  # roads are longer than straight lines (calibrated 2026-11-23 against CareLineLive's booked mileage, 16-22 Nov)

# (speed in km/h, fixed overhead in minutes)
MODES = {
    # 33 km/h is calibrated (2026-11-23) to CareLineLive's booked travel. The 4-minute fixed overhead
    # (parking, walking to the door; was 1) comes from the 23-25 Nov visit times: back-to-back legs
    # (previous check-out to next check-in) took a median 8.2 minutes door to door against 5.0 estimated.
    "car": (33.0, 4),
    "bus": (14.0, 8),
    "foot": (4.5, 0),
}


def distance_km(a: Location, b: Location) -> float:
    r = 6371.0
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp = p2 - p1
    dl = math.radians(b.lon - a.lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h)) * ROAD_FACTOR


def travel_minutes(a: Location, b: Location, mode: str) -> int:
    km = distance_km(a, b)
    if km < 0.05:
        return 0
    speed, overhead = MODES[mode]
    return int(round(km / speed * 60)) + overhead


def miles(a: Location, b: Location) -> float:
    return distance_km(a, b) / 1.609


# --- pluggable travel ---------------------------------------------------------------------
class TravelProvider:
    """Travel time and distance between two places for a mode of travel.

    The default (EstimateTravel) is the estimate above. A Problem carries one provider
    (`problem.travel`), used by the solver, the report and the scoring of a current rota, so
    every plan being compared uses the same travel figures. Providers are not part of the
    Problem JSON."""

    def minutes(self, a: Location, b: Location, mode: str) -> int:
        raise NotImplementedError

    def miles(self, a: Location, b: Location, mode: str = "car") -> float:
        raise NotImplementedError

    def is_learned(self, a: Location, b: Location, mode: str) -> bool:
        """True when minutes(a, b, mode) comes from measured door-to-door times that already
        include slow periods (so the slow-period extra must not be added on top)."""
        return False


class EstimateTravel(TravelProvider):
    """Straight line x road factor, at a typical speed per mode (the prototype default)."""

    def minutes(self, a, b, mode):
        return travel_minutes(a, b, mode)

    def miles(self, a, b, mode="car"):
        return miles(a, b)


class MatrixTravel(TravelProvider):
    """Precomputed car travel between places (for example from road routing), keyed by
    (from, to) location. Any pair not in the table, and every other mode of travel, falls back
    to `fallback` (the estimate by default), so a partial table is safe.

    table[(a, b)] = (minutes, miles) for driving. The fixed overhead (parking) of the car
    estimate is added to the table's driving minutes, as in the estimate."""

    def __init__(self, table: dict, fallback: TravelProvider | None = None):
        self.table = table
        self.fallback = fallback or EstimateTravel()

    def minutes(self, a, b, mode):
        if mode == "car":
            hit = self.table.get((a, b))
            if hit is not None:
                return 0 if hit[1] < 0.03 else int(round(hit[0])) + MODES["car"][1]
        return self.fallback.minutes(a, b, mode)

    def miles(self, a, b, mode="car"):
        if mode == "car":
            hit = self.table.get((a, b))
            if hit is not None:
                return hit[1]
        return self.fallback.miles(a, b, mode)


MIN_LEARNED_MINUTES = 3


class LearnedTravel(TravelProvider):
    """Learned door-to-door car travel between known places, over a base provider.

    pairs[(a, b)] = minutes from previous check-out at `a` to next check-in at `b` (directional:
    a learned a->b says nothing about b->a). These minutes already include parking and walking
    to the door, so the per-trip overhead is NOT added again. A floor guards against bad logs (same-
    minute check-out and check-in): never below MIN_LEARNED_MINUTES and never below the base
    provider's minutes without the per-trip overhead, so a learned figure cannot make an impossible
    chain look feasible. Any other pair, and every mode other
    than "car", uses the base provider; miles always come from the base provider."""

    def __init__(self, base: TravelProvider, pairs: dict):
        self.base = base
        self.pairs = pairs

    def minutes(self, a, b, mode):
        if mode == "car" and a != b:
            hit = self.pairs.get((a, b))
            if hit is not None:
                floor = max(MIN_LEARNED_MINUTES, self.base.minutes(a, b, mode) - MODES["car"][1])
                return max(int(hit), floor)
        return self.base.minutes(a, b, mode)

    def is_learned(self, a, b, mode):
        return mode == "car" and a != b and (a, b) in self.pairs

    def miles(self, a, b, mode="car"):
        return self.base.miles(a, b, mode)
