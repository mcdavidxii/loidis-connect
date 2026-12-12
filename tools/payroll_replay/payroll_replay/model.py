"""Data classes shared across modules."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional

from .util import clean, norm


@dataclass
class Issue:
    """A review item. `name` is the raw name as written in the input (None if not about a carer)."""

    item: str
    detail: str
    name: Optional[str] = None
    refs: tuple = ()  # booking ids this item is about, so a screen can list the visits one by one


class Issues:
    def __init__(self) -> None:
        self.items: List[Issue] = []

    def add(self, item: str, detail: str, name: Optional[str] = None, refs: tuple = ()) -> None:
        self.items.append(Issue(item, detail, name, tuple(refs)))


class Resolver:
    """Maps any spelling to one carer key, and remembers a display name per key."""

    def __init__(self) -> None:
        self.alias: Dict[str, str] = {}
        self.display: Dict[str, str] = {}

    def key(self, name: str) -> str:
        n = norm(name)
        return self.alias.get(n, n)

    def note(self, name: str) -> str:
        """Register a display name for the key; the first one seen wins."""
        k = self.key(name)
        self.display.setdefault(k, clean(name))
        return k


@dataclass
class Booking:
    booking_id: str
    day: date
    minutes: int
    btype: str
    carers: List[str]
    cancelled: bool
    teams: List[str]
    start: str
    source: str  # "file#row"
    client_id: str = ""  # API client id (optional ClientId column)
    client_name: str = field(default="", repr=False)  # journal matching and local UI only; never exported or logged

    def content(self) -> tuple:
        return (self.day, self.start, self.minutes, norm(self.btype),
                tuple(sorted(norm(c) for c in self.carers)), self.cancelled)


@dataclass
class Settings:
    buckets: Dict[str, str] = field(default_factory=lambda: {
        "waking night": "waking_night", "sleeping night": "sleep_in"})
    include_cancelled: bool = True
    hours_per_leave_day: Decimal = Decimal("7.5")
    # Money settings. The replay defaults below are only for historical replays; an upload-started run
    # builds Settings with these as None ("rate not set") unless the office typed a value in the tool.
    sleep_in_flat: Optional[Decimal] = Decimal("60")
    waking_night_rate: Optional[Decimal] = Decimal("14")
    on_call_per_day: Optional[Decimal] = Decimal("30")
    mileage_rate: Optional[Decimal] = Decimal("0.35")
    extra_mileage_rate: Optional[Decimal] = Decimal("0.45")
    # Payroll engine settings. Owner rule 2026-12-12: home legs are not paid.
    pay_home_legs: bool = False
    minimum_wage_rate: Optional[Decimal] = None  # no default: no verdict without it
    osrm_urls: Dict[str, str] = field(default_factory=lambda: {
        "dorset": "http://127.0.0.1:5001", "leeds": "http://127.0.0.1:5002"})
    team_regions: Dict[str, str] = field(default_factory=lambda: {
        "dorchester": "dorset", "weymouth": "dorset", "leeds": "leeds"})
    no_location_types: List[str] = field(default_factory=lambda: ["office"])
    # Suggestions (part 2)
    pair_day_min_visits: int = 5
    pair_day_min_share: Decimal = Decimal("0.8")
    journal_window_before: int = 15  # minutes before the visit start a note may be dated
    journal_window_after: int = 60  # minutes after the visit finish
    note_writer_min_share: Decimal = Decimal("0.66")  # one writer "clearly more" (2 of 3 notes)

    def bucket_for(self, booking_type: str) -> str:
        return self.buckets.get(norm(booking_type), "base")


@dataclass
class Adjustment:
    row: int
    name: str
    day: Optional[date]
    value: Decimal  # minutes for hours adjustments, miles for mileage
    kind: str = ""


@dataclass
class LeaveRow:
    row: int
    name: str
    hours: Decimal


@dataclass
class RotaRow:
    row: int
    name: str
    shifts: Decimal
    hours_per_shift: Decimal
    rate: Decimal
    on_call_days: Decimal


@dataclass
class MileageRow:
    row: int
    name: str
    booked: Decimal
    payable: Optional[Decimal]
    paid: Optional[Decimal]
    label: str = ""


@dataclass
class ExtraRow:
    row: int
    name: str
    day: Optional[date]
    miles: Decimal


@dataclass
class PayLine:
    key: str
    bucket: str
    quantity: Decimal
    unit: str
    rate: Optional[Decimal]
    amount: Optional[Decimal]
    notes: str = ""


@dataclass
class Inputs:
    period_start: date
    period_end: date
    settings: Settings
    resolver: Resolver
    issues: Issues
    bookings: List[Booking] = field(default_factory=list)  # deduped, all dates
    booking_rows_read: int = 0
    booking_files: int = 0
    conflicts: int = 0
    rates: Dict[str, List[tuple]] = field(default_factory=dict)  # key -> [(date, rate)]
    baseline: Dict[str, Decimal] = field(default_factory=dict)  # key -> minutes
    baseline_rows: Dict[str, tuple] = field(default_factory=dict)  # key -> (row, name)
    hours_adj: List[Adjustment] = field(default_factory=list)
    leave: List[LeaveRow] = field(default_factory=list)
    rota: List[RotaRow] = field(default_factory=list)
    mileage: List[MileageRow] = field(default_factory=list)
    mileage_adj: List[Adjustment] = field(default_factory=list)
    extra: List[ExtraRow] = field(default_factory=list)
    teams: List[str] = field(default_factory=list)
    has_baseline: bool = False
    has_mileage_report: bool = False
    mileage_mode: str = "office"  # "office" or "rules": which figure feeds the mileage pay line
    rules_miles: Dict[str, Decimal] = field(default_factory=dict)  # carer key -> rules-mode miles (known only)
    rules_unknown: set = field(default_factory=set)  # carer keys with carer-days but no known rules-mode miles
