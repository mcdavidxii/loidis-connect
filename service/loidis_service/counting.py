"""How many minutes a booking counts towards a carer's weekly hours.

One rule for the engine and for the preflight: `loidis_rota.models.Problem.counted_minutes`
(a sleep-in counts `Settings.sleep_in_counted_minutes` if set, anything else its full length).
Calling that method here, rather than copying it, keeps the two from drifting apart.
"""

from __future__ import annotations

from types import SimpleNamespace

from loidis_rota.models import Problem, Settings, Visit


def visit_kind(booking) -> str:
    """The engine visit kind for a booking. build.py currently plans every booking as "care",
    so this does too; if sleep-ins are ever recognised, change it here and both follow."""
    return "care"


def counted_minutes(duration: int, kind: str = "care", settings: Settings | None = None) -> int:
    visit = Visit("x", "x", 0, 0, 0, duration, kind=kind)
    return Problem.counted_minutes(SimpleNamespace(settings=settings or Settings()), visit)
