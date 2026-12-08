"""The settings file (docs/ENGINE_API.md, "Settings file"): read, validate, write, and the
warnings for rules that cannot be checked because an input is missing.

The file holds personal data. Error messages give counts and field names, never values.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date

from .config import DEFAULT_TEAM_REGIONS, REGION_ALIASES
from .errors import ServiceError

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
# Used for a carer whose own limits are not set (the coordinator's agency defaults, 2026-11-19;
# 60 h is above the Working Time Regulations' 48 h average unless the carer has opted out: to confirm).
DEFAULT_WEEKLY_MAX_HOURS = 60
DEFAULT_MAX_DAYS_WEEK = 5
MAX_DAYS_WEEK_LIMIT = 6  # the most the suggestion from booking history proposes (a day off a week)
WORKING_DAYS_MODES = ("preferred", "fixed")
# Pence charged when a carer is planned on a day outside their saved working days ("preferred"
# mode). Above a carer change plus continuity (1,000 + 1,000), far below an unfilled visit;
# measured on 23-29 Nov, see docs/DECISIONS.md (2026-11-24).
DEFAULT_OFF_PATTERN_DAY_PENCE = 1500
DEFAULT_DAY_SPREAD_PENCE = 0  # set after measuring on 23-29 Nov (docs/DECISIONS.md, 2026-11-24)

DEFAULT_AGENCY = {
    "move_window_minutes": 30,
    "move_cost_pence_per_min": 60,  # "Keep the time" (measured 2026-11-23; see docs/DECISIONS.md)
    "continuity_weight_pence": 1000,
    "hours_balance": "equal_share_within_team",
    "search_seconds_per_day": 10,  # Quick; the UI also offers 30 (Thorough); any 1-120 is valid
    "change_cost_pence": 1000,
    "pay_pence_per_hour": None,
    "mileage_pence_per_mile": None,
    "travel_time_paid": None,
    # added by the service (docs/ENGINE_API.md): which planning region each team belongs to
    "team_regions": {r: list(t) for r, t in DEFAULT_TEAM_REGIONS.items()},
    # added by the service: a start time that moves by no more than this is a note, not a change.
    # 15 is a placeholder to confirm with the coordinator.
    "arrival_tolerance_minutes": 15,
    # a moved visit starts on a multiple of this many minutes (the coordinator books on the quarter-hour)
    # "preferred": a carer may be planned on any day except leave and outside contract dates, at
    # off_pattern_day_pence per day outside their saved working days; "fixed": saved days only.
    "working_days_mode": "preferred",
    "off_pattern_day_pence": DEFAULT_OFF_PATTERN_DAY_PENCE,
    # pence per day a carer with a days-a-week limit has already worked this week, charged for
    # using them on another day (spreads days so weekends are not left short); see DECISIONS.md
    "day_spread_pence": DEFAULT_DAY_SPREAD_PENCE,
    # a visit may start up to this many minutes after its booked start when back-to-back travel
    # needs it, costed below moving a visit; never time-critical visits (docs/DECISIONS.md, 2026-11-24)
    "late_arrival_minutes": 15,  # the coordinator's way (docs/DECISIONS.md, 2026-11-26): up to 15 minutes late rather than move or lose a visit
    # pence per minute of a late arrival within the allowance; 0 to the move cost (a late minute stays no dearer than a moved one)
    "late_cost_pence_per_min": 45,
    # use the learned travel, slow-period and overrun figures (settings `learned_times`) when there are any
    "use_learned_times": True,
    "time_step_minutes": 15,  # the coordinator's way (docs/DECISIONS.md, 2026-11-26); a day with unfilled visits is retried with exact minutes for those visits only
    # morning, tea and bed visits are never late (the coordinator's rule): they may start up to
    # never_late_early_minutes early instead. Lunch and other visits keep late_arrival_minutes.
    "never_late_calls": True,
    "never_late_early_minutes": 15,
    # used only when the booking type does not say which call it is: [start, end), HH:MM
    "call_time_bands": {"morning": ["06:00", "11:30"], "tea": ["15:00", "18:45"], "bed": ["19:00", "22:00"]},
    # booking-type words (whole words, any case) naming each call; "other" names a different kind of visit
    "call_booking_type_words": {
        "morning": ["morning", "breakfast"],
        "tea": ["tea", "teatime"],
        "bed": ["bed", "bedtime"],
        "other": ["lunch", "respite", "domestic", "night", "sleep", "social", "shopping", "sit", "escort"],
    },
}
TIME_STEPS = (1, 5, 10, 15, 30)
LATE_ARRIVALS = (0, 5, 10, 15)
CALLS = ("morning", "tea", "bed")


_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _validate_never_late(agency: dict) -> None:
    """Fill defaults for the never-late settings (old files lack them) and validate them."""
    for key in ("never_late_calls", "never_late_early_minutes", "call_time_bands", "call_booking_type_words"):
        if agency.get(key) is None:
            agency[key] = json.loads(json.dumps(DEFAULT_AGENCY[key]))
    if not isinstance(agency["never_late_calls"], bool):
        raise ServiceError("agency.never_late_calls must be true or false.", 422)
    early = agency["never_late_early_minutes"]
    if not isinstance(early, int) or isinstance(early, bool) or not 0 <= early <= 60 or early % 5:
        raise ServiceError("agency.never_late_early_minutes must be 0 to 60 in steps of 5.", 422)
    bands = agency["call_time_bands"]
    if not isinstance(bands, dict) or set(bands) != set(CALLS):
        raise ServiceError("agency.call_time_bands must have morning, tea and bed.", 422)
    for call, band in bands.items():
        ok = (isinstance(band, (list, tuple)) and len(band) == 2
              and all(isinstance(t, str) and _HHMM.match(t) for t in band))
        if not ok or band[0] >= band[1]:
            raise ServiceError(f"agency.call_time_bands.{call} must be a start and a later end, as HH:MM.", 422)
    words = agency["call_booking_type_words"]
    if not isinstance(words, dict) or set(words) != {*CALLS, "other"}:
        raise ServiceError("agency.call_booking_type_words must have morning, tea, bed and other.", 422)
    clean = {}
    for key, lst in words.items():
        if not isinstance(lst, list) or not all(isinstance(w, str) and w.strip() for w in lst):
            raise ServiceError(f"agency.call_booking_type_words.{key} must be a list of words.", 422)
        clean[key] = [w.strip().lower() for w in lst]
    agency["call_booking_type_words"] = clean


SETTINGS_VERSION = 2  # 2 added client_schedules; version 1 files load with none


def normalise_team_regions(raw: object) -> dict[str, list[str]]:
    """{region: [CareLineLive teams]}. Reads the current shape ({region: [teams]}) and the old one
    ({team: region}); a region called "Dorset" (old files) becomes "Weymouth", with no warning."""
    out: dict[str, list[str]] = {}

    def add(region: str, team: str) -> None:
        region = REGION_ALIASES.get(region.strip().lower(), region.strip())
        if region and team.strip() and team.strip() not in out.setdefault(region, []):
            out[region].append(team.strip())

    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, (list, tuple)):
                for t in v:
                    add(str(k), str(t))
            elif isinstance(v, str):
                add(v, str(k))
    return {r: t for r, t in out.items() if t} or {r: list(t) for r, t in DEFAULT_TEAM_REGIONS.items()}


def norm_name(s: str) -> str:
    """Lower case, letters and single spaces only: how names are compared everywhere."""
    return re.sub(r"[^a-z ]", "", re.sub(r"\s+", " ", (s or "").lower().strip()))


END_OF_DAY = 23 * 60 + 59  # a block ending here (or at 24:00) runs to the end of the day


def hhmm_to_min(s: str) -> int:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", s)
    if not m or int(m[1]) > 24 or int(m[2]) > 59:
        raise ValueError("bad time")
    return int(m[1]) * 60 + int(m[2])


@dataclass
class CarerSettings:
    id: str
    name: str = ""
    teams: list[str] = field(default_factory=list)
    working_hours: dict[str, list[dict]] = field(default_factory=dict)
    weekly_max_hours: float | None = None  # None: DEFAULT_WEEKLY_MAX_HOURS
    max_days_week: int | None = None  # None: DEFAULT_MAX_DAYS_WEEK
    skills: list[str] = field(default_factory=list)
    dbs_expiry: date | None = None
    training_expiry: date | None = None
    # blank = no limit (later from CareLineLive /carers/{carer}/contracts start_date, finish_date)
    contract_start_date: date | None = None
    contract_finish_date: date | None = None
    active: bool = True
    # no working-hours blocks and True (the default): available 00:00-24:00 every day; the engine
    # chooses their hours. Explicit blocks always win. False with no blocks: not planned.
    available_any_time: bool = True

    def is_saved_day(self, day: int) -> bool:
        return bool(self.working_hours.get(DAYS[day]))

    def pattern_blocks(self) -> list[tuple[int, int]]:
        """The hours used on a day with no saved hours when working days are a preference: the
        blocks of the most common day pattern among the saved days (a tie goes to the earlier
        weekday). If every saved day is 00:00-23:59 that is the whole day."""
        counts: dict[tuple, int] = {}
        for d in range(7):
            if self.is_saved_day(d):
                key = tuple(sorted(self.blocks(d)))
                counts[key] = counts.get(key, 0) + 1
        if not counts:
            return []
        return list(max(counts, key=lambda k: counts[k]))  # max keeps the first of equals

    def blocks(self, day: int, preferred: bool = False) -> list[tuple[int, int]]:
        """Working blocks for a weekday as (start, end) minutes; a block that ends at or
        before its start runs into the next morning. `preferred`: a day with no saved hours
        gets the carer's usual pattern (`pattern_blocks`)."""
        if preferred and not self.is_saved_day(day):
            return self.pattern_blocks()
        out = []
        for b in self.working_hours.get(DAYS[day], []) or []:
            s, e = hhmm_to_min(b["start"]), hhmm_to_min(b["end"])
            if e <= s:
                e += 1440
            out.append((s, e))
        return out

    def blocks_through_midnight(self, day: int, next_day_ok: bool = True,
                                preferred: bool = False) -> list[tuple[int, int]]:
        """`blocks(day)`, with a block that runs to the end of the day (23:59 or later, up to
        24:00) stretched to 1440 plus the end of the next day's block that starts at 00:00, so a
        visit that starts late on `day` and ends after midnight (a waking night) fits when the
        carer is also available from 00:00 the next day. Sunday looks at Monday's pattern.
        `next_day_ok` False (the carer is on leave, away or out of contract the next date)
        leaves the blocks as they are. The next day's own block is not touched or chained."""
        out = self.blocks(day, preferred)
        if not next_day_ok:
            return out
        morning = [e for s, e in self.blocks((day + 1) % 7, preferred) if s == 0 and e <= 1440]
        if not morning:
            return out
        return [(s, 1440 + max(morning)) if END_OF_DAY <= e <= 1440 else (s, e) for s, e in out]

    def has_hours(self) -> bool:
        return any(self.working_hours.get(d) for d in DAYS)


@dataclass
class ClientSettings:
    id: str
    ref: str = ""
    team: str = ""
    gender_preference: str | None = None
    do_not_send: list[str] = field(default_factory=list)
    safeguarding_bar: list[str] = field(default_factory=list)
    required_skills: list[str] = field(default_factory=list)
    time_critical_booking_types: list[str] = field(default_factory=list)


@dataclass
class ScheduleVisit:
    id: str
    days: list[str]
    start: str  # HH:MM
    duration_min: int
    booking_type: str
    carers_needed: int = 1
    repeat: str = "weekly"  # weekly | fortnightly
    fortnight_anchor: date | None = None  # a Monday; fortnightly visits happen in weeks a whole number of fortnights from it
    # A proposed alternative time (e.g. a shared-carer clash fix). `start` stays the usual time;
    # drafts and clash detection use `start`, never this.
    suggested_start: str | None = None  # HH:MM
    suggested_reason: str | None = None

    def happens_in(self, week_start: date) -> bool:
        if self.repeat != "fortnightly" or self.fortnight_anchor is None:
            return True
        return (week_start - self.fortnight_anchor).days % 14 == 0

    def to_dict(self) -> dict:
        d = {
            "id": self.id, "days": list(self.days), "start": self.start, "duration_min": self.duration_min,
            "booking_type": self.booking_type, "carers_needed": self.carers_needed, "repeat": self.repeat,
            "fortnight_anchor": self.fortnight_anchor.isoformat() if self.fortnight_anchor else None,
        }
        if self.suggested_start:
            d["suggested_start"] = self.suggested_start
            if self.suggested_reason:
                d["suggested_reason"] = self.suggested_reason
        return d


@dataclass
class ClientSchedule:
    client_ref: str = ""
    confirmed: bool = False
    learned_from: list[str] = field(default_factory=list)  # week starts (Mondays) the schedule was learned from
    updated_at: str | None = None
    visits: list[ScheduleVisit] = field(default_factory=list)
    # Exact observed starts and their weeks; draft generation uses visits exclusively.
    observed_start_times: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "client_ref": self.client_ref, "confirmed": self.confirmed, "learned_from": list(self.learned_from),
            "updated_at": self.updated_at, "visits": [v.to_dict() for v in self.visits],
            "observed_start_times": [dict(h, weeks=list(h["weeks"])) for h in self.observed_start_times],
        }


def parse_client_schedules(raw: object) -> dict[str, ClientSchedule]:
    """Read `client_schedules`. Bad entries are counted, never echoed."""
    if raw in (None, {}):
        return {}
    if not isinstance(raw, dict):
        raise ServiceError("client_schedules in the settings file must be an object keyed by client id.", 422)
    out: dict[str, ClientSchedule] = {}
    bad = 0
    for cid, e in raw.items():
        if not isinstance(e, dict) or not isinstance(e.get("visits", []), list):
            bad += 1
            continue
        visits: list[ScheduleVisit] = []
        history: list[dict] = []
        raw_history = e.get("observed_start_times", [])
        if not isinstance(raw_history, list):
            bad += 1
            raw_history = []
        for h in raw_history:
            try:
                if not isinstance(h, dict) or h["day"] not in DAYS:
                    raise ValueError
                start = h["start"]
                if not isinstance(start, str) or not re.fullmatch(r"\d{2}:\d{2}", start) or hhmm_to_min(start) >= 1440:
                    raise ValueError
                if not isinstance(h["booking_type"], str) or not isinstance(h["weeks"], list) or not h["weeks"]:
                    raise ValueError
                weeks = [date.fromisoformat(w) for w in h["weeks"]]
                if any(w.weekday() != 0 or w.isoformat() != raw for w, raw in zip(weeks, h["weeks"])):
                    raise ValueError
                history.append({"day": h["day"], "booking_type": h["booking_type"], "start": start,
                                "weeks": sorted({w.isoformat() for w in weeks})})
            except (KeyError, TypeError, ValueError):
                bad += 1
        for i, v in enumerate(e.get("visits") or []):
            try:
                days = [str(d).lower() for d in v["days"]]
                if not days or any(d not in DAYS for d in days):
                    raise ValueError
                start = str(v["start"])
                if hhmm_to_min(start) >= 1440:
                    raise ValueError
                dur = v["duration_min"]
                need = v.get("carers_needed", 1)
                if isinstance(dur, bool) or not isinstance(dur, (int, float)) or not 1 <= dur <= 1440:
                    raise ValueError
                if isinstance(need, bool) or not isinstance(need, (int, float)) or need < 1:
                    raise ValueError
                repeat = v.get("repeat") or "weekly"
                if repeat not in ("weekly", "fortnightly"):
                    raise ValueError
                anchor = None
                if repeat == "fortnightly":
                    anchor = date.fromisoformat(str(v["fortnight_anchor"]))
                    if anchor.weekday() != 0:
                        raise ValueError
                sug = v.get("suggested_start")
                if sug is not None:
                    if not isinstance(sug, str) or not re.fullmatch(r"\d{2}:\d{2}", sug) or hhmm_to_min(sug) >= 1440:
                        raise ValueError
                reason = v.get("suggested_reason")
                visits.append(ScheduleVisit(
                    id=str(v.get("id") or f"v{i + 1}"), days=list(dict.fromkeys(days)), start=start,
                    duration_min=int(dur), booking_type=str(v.get("booking_type") or ""),
                    carers_needed=int(need), repeat=repeat, fortnight_anchor=anchor,
                    suggested_start=sug or None,
                    suggested_reason=reason[:200] if sug and isinstance(reason, str) and reason else None))
            except (KeyError, TypeError, ValueError):
                bad += 1
        out[str(cid)] = ClientSchedule(
            client_ref=str(e.get("client_ref") or ""), confirmed=e.get("confirmed") is True,
            learned_from=[str(x) for x in e.get("learned_from") or []],
            updated_at=e.get("updated_at") if isinstance(e.get("updated_at"), str) else None, visits=visits,
            observed_start_times=history)
    if bad:
        raise ServiceError(
            f"{bad} client schedule(s) or visit(s) in the settings file are not valid (days, start, "
            "duration_min, carers_needed, repeat, a Monday fortnight_anchor or observed_start_times).", 422)
    return out


@dataclass
class SettingsFile:
    saved_at: str | None = None
    agency: dict = field(default_factory=lambda: json.loads(json.dumps(DEFAULT_AGENCY)))
    carers: list[CarerSettings] = field(default_factory=list)
    clients: list[ClientSettings] = field(default_factory=list)
    carer_name_matches: list[dict] = field(default_factory=list)
    client_schedules: dict[str, ClientSchedule] = field(default_factory=dict)
    tolerance_defaulted: bool = True  # the file did not set agency.arrival_tolerance_minutes
    # figures learned from CareLineLive visit times reports (docs/ENGINE_API.md); None until applied
    learned_times: dict | None = None

    # --- lookups -------------------------------------------------------------------
    def carer(self, carer_id: str) -> CarerSettings | None:
        return next((c for c in self.carers if c.id == carer_id), None)

    def client(self, client_id: str) -> ClientSettings | None:
        return next((c for c in self.clients if c.id == client_id), None)

    def saved_matches(self) -> dict[str, str]:
        return {norm_name(m["booking_name"]): m["carer_id"] for m in self.carer_name_matches}

    @property
    def team_regions(self) -> dict[str, str]:
        """{CareLineLive team: planning region}, in region order (from agency.team_regions)."""
        return {t: r for r, teams in normalise_team_regions(self.agency.get("team_regions")).items() for t in teams}

    # --- (de)serialisation ---------------------------------------------------------
    def to_dict(self) -> dict:
        def carer(c: CarerSettings) -> dict:
            return {
                "id": c.id, "name": c.name, "teams": c.teams, "working_hours": c.working_hours,
                "weekly_max_hours": c.weekly_max_hours, "max_days_week": c.max_days_week, "skills": c.skills,
                "dbs_expiry": c.dbs_expiry.isoformat() if c.dbs_expiry else None,
                "training_expiry": c.training_expiry.isoformat() if c.training_expiry else None,
                "contract_start_date": c.contract_start_date.isoformat() if c.contract_start_date else None,
                "contract_finish_date": c.contract_finish_date.isoformat() if c.contract_finish_date else None,
                "active": c.active, "available_any_time": c.available_any_time,
            }

        def client(c: ClientSettings) -> dict:
            return {
                "id": c.id, "ref": c.ref, "team": c.team,
                "gender_preference": c.gender_preference, "do_not_send": c.do_not_send,
                "safeguarding_bar": c.safeguarding_bar, "required_skills": c.required_skills,
                "time_critical_booking_types": c.time_critical_booking_types,
            }

        out = {
            "version": SETTINGS_VERSION,
            "saved_at": self.saved_at,
            "agency": self.agency,
            "carers": [carer(c) for c in self.carers],
            "clients": [client(c) for c in self.clients],
            "carer_name_matches": self.carer_name_matches,
            "client_schedules": {cid: sc.to_dict() for cid, sc in self.client_schedules.items()},
        }
        if self.learned_times is not None:
            out["learned_times"] = self.learned_times
        return out

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    @staticmethod
    def from_json(data: bytes | str) -> "SettingsFile":
        try:
            raw = json.loads(data)
        except (ValueError, UnicodeDecodeError):
            raise ServiceError("The settings file is not valid JSON.", 422) from None
        return SettingsFile.from_dict(raw)

    @staticmethod
    def from_dict(raw: object) -> "SettingsFile":
        if not isinstance(raw, dict):
            raise ServiceError("The settings file is not a settings file.", 422)
        if raw.get("version") not in (1, 2):
            raise ServiceError("Unsupported settings file version (expected version 1 or 2).", 422)
        if not isinstance(raw.get("carers", []), list) or not isinstance(raw.get("clients", []), list):
            raise ServiceError("The settings file needs a carers list and a clients list.", 422)

        agency = json.loads(json.dumps(DEFAULT_AGENCY))
        tolerance_defaulted = True
        if isinstance(raw.get("agency"), dict):
            agency.update(raw["agency"])
            tolerance_defaulted = raw["agency"].get("arrival_tolerance_minutes") is None
            agency["arrival_tolerance_minutes"] = agency.get("arrival_tolerance_minutes") if not tolerance_defaulted else 15
        agency["team_regions"] = normalise_team_regions(agency.get("team_regions"))
        sec = agency.get("search_seconds_per_day")
        if not isinstance(sec, (int, float)) or isinstance(sec, bool) or not 1 <= sec <= 120:
            raise ServiceError("agency.search_seconds_per_day must be between 1 and 120.", 422)
        if agency.get("time_step_minutes") is None:
            agency["time_step_minutes"] = DEFAULT_AGENCY["time_step_minutes"]
        if agency["time_step_minutes"] not in TIME_STEPS or isinstance(agency["time_step_minutes"], bool):
            raise ServiceError("agency.time_step_minutes must be one of 1, 5, 10, 15 or 30.", 422)
        if agency.get("late_arrival_minutes") is None:
            agency["late_arrival_minutes"] = DEFAULT_AGENCY["late_arrival_minutes"]
        if agency["late_arrival_minutes"] not in LATE_ARRIVALS or isinstance(agency["late_arrival_minutes"], bool):
            raise ServiceError("agency.late_arrival_minutes must be one of 0, 5, 10 or 15.", 422)
        _validate_never_late(agency)
        move_cost = agency.get("move_cost_pence_per_min")
        given_late = raw["agency"].get("late_cost_pence_per_min") if isinstance(raw.get("agency"), dict) else None
        if given_late is None:  # missing: the default, kept within a lower move cost (Balance = 15)
            default_late = DEFAULT_AGENCY["late_cost_pence_per_min"]
            agency["late_cost_pence_per_min"] = (min(default_late, int(move_cost))
                                                 if isinstance(move_cost, (int, float)) and not isinstance(move_cost, bool) and move_cost >= 0
                                                 else default_late)
        late_cost = agency["late_cost_pence_per_min"]
        if (not isinstance(late_cost, int) or isinstance(late_cost, bool) or late_cost < 0
                or (isinstance(move_cost, (int, float)) and not isinstance(move_cost, bool) and late_cost > move_cost)):
            raise ServiceError("agency.late_cost_pence_per_min must be a whole number from 0 up to the move cost.", 422)
        if agency.get("working_days_mode") is None:
            agency["working_days_mode"] = DEFAULT_AGENCY["working_days_mode"]
        if agency["working_days_mode"] not in WORKING_DAYS_MODES:
            raise ServiceError('agency.working_days_mode must be "preferred" or "fixed".', 422)
        if agency.get("off_pattern_day_pence") is None:
            agency["off_pattern_day_pence"] = DEFAULT_AGENCY["off_pattern_day_pence"]
        if agency.get("use_learned_times") is None:
            agency["use_learned_times"] = DEFAULT_AGENCY["use_learned_times"]
        if not isinstance(agency["use_learned_times"], bool):
            raise ServiceError("agency.use_learned_times must be true or false.", 422)
        if agency.get("day_spread_pence") is None:
            agency["day_spread_pence"] = DEFAULT_AGENCY["day_spread_pence"]
        spread = agency["day_spread_pence"]
        if not isinstance(spread, (int, float)) or isinstance(spread, bool) or not 0 <= spread <= 100_000:
            raise ServiceError("agency.day_spread_pence must be between 0 and 100,000.", 422)
        off = agency["off_pattern_day_pence"]
        if not isinstance(off, (int, float)) or isinstance(off, bool) or not 0 <= off <= 1_000_000:
            raise ServiceError("agency.off_pattern_day_pence must be between 0 and 1,000,000.", 422)
        for key in ("move_window_minutes", "move_cost_pence_per_min", "continuity_weight_pence",
                    "search_seconds_per_day", "change_cost_pence", "arrival_tolerance_minutes"):
            if not isinstance(agency.get(key), (int, float)) or isinstance(agency.get(key), bool):
                raise ServiceError(f"The settings file has a bad value for agency.{key}.", 422)

        bad_hours = bad_date = bad_contract = bad_contract_order = 0
        carers: list[CarerSettings] = []
        for c in raw.get("carers", []):
            if not isinstance(c, dict) or not c.get("id"):
                raise ServiceError("A carer in the settings file has no id.", 422)
            wh: dict[str, list[dict]] = {}
            for d in DAYS:
                blocks = (c.get("working_hours") or {}).get(d) or []
                ok = []
                for b in blocks:
                    try:
                        hhmm_to_min(b["start"])
                        hhmm_to_min(b["end"])
                        ok.append({"start": b["start"], "end": b["end"]})
                    except (KeyError, TypeError, ValueError):
                        bad_hours += 1
                if ok:
                    wh[d] = ok
            dates = {}
            for k in ("dbs_expiry", "training_expiry"):
                v = c.get(k)
                try:
                    dates[k] = date.fromisoformat(v) if v else None
                except (TypeError, ValueError):
                    dates[k] = None
                    bad_date += 1
            contract = {}
            for k in ("contract_start_date", "contract_finish_date"):
                v = c.get(k)
                try:
                    contract[k] = date.fromisoformat(v) if v else None
                except (TypeError, ValueError):
                    contract[k] = None
                    bad_contract += 1
            if (contract["contract_start_date"] and contract["contract_finish_date"]
                    and contract["contract_finish_date"] < contract["contract_start_date"]):
                bad_contract_order += 1
            wmax = c.get("weekly_max_hours")
            dmax = c.get("max_days_week")
            carers.append(
                CarerSettings(
                    id=str(c["id"]), name=str(c.get("name") or ""), teams=list(c.get("teams") or []),
                    working_hours=wh,
                    weekly_max_hours=float(wmax) if isinstance(wmax, (int, float)) and wmax > 0 else None,
                    max_days_week=int(dmax) if isinstance(dmax, (int, float)) and not isinstance(dmax, bool)
                    and 1 <= dmax <= 7 and int(dmax) == dmax else None,
                    skills=list(c.get("skills") or []),
                    dbs_expiry=dates["dbs_expiry"], training_expiry=dates["training_expiry"],
                    contract_start_date=contract["contract_start_date"],
                    contract_finish_date=contract["contract_finish_date"],
                    active=c.get("active", True) is not False,
                    available_any_time=c.get("available_any_time", True) is not False,
                )
            )
        if bad_hours:
            raise ServiceError(f"{bad_hours} working-hours block(s) in the settings file are not HH:MM.", 422)
        if bad_date:
            raise ServiceError(f"{bad_date} DBS or training date(s) in the settings file are not YYYY-MM-DD.", 422)
        if bad_contract:
            raise ServiceError(
                f"{bad_contract} contract start or finish date(s) in the settings file are not YYYY-MM-DD.", 422)
        if bad_contract_order:
            raise ServiceError(
                f"{bad_contract_order} carer(s) in the settings file have a contract finish date before the start date.", 422)

        clients: list[ClientSettings] = []
        for c in raw.get("clients", []):
            if not isinstance(c, dict) or not c.get("id"):
                raise ServiceError("A client in the settings file has no id.", 422)
            gp = c.get("gender_preference")
            clients.append(
                ClientSettings(
                    id=str(c["id"]), ref=str(c.get("ref") or ""), team=str(c.get("team") or ""),
                    gender_preference=gp if gp in ("female", "male") else None,
                    do_not_send=[str(x) for x in c.get("do_not_send") or []],
                    safeguarding_bar=[str(x) for x in c.get("safeguarding_bar") or []],
                    required_skills=list(c.get("required_skills") or []),
                    time_critical_booking_types=list(c.get("time_critical_booking_types") or []),
                )
            )
        learned = raw.get("learned_times")
        if learned is not None and not isinstance(learned, dict):
            raise ServiceError("learned_times in the settings file must be an object.", 422)
        matches = [
            {"booking_name": str(m["booking_name"]), "carer_id": str(m["carer_id"])}
            for m in raw.get("carer_name_matches") or []
            if isinstance(m, dict) and m.get("booking_name") and m.get("carer_id")
        ]
        return SettingsFile(
            saved_at=raw.get("saved_at"), agency=agency, carers=carers, clients=clients,
            carer_name_matches=matches, tolerance_defaulted=tolerance_defaulted,
            client_schedules=parse_client_schedules(raw.get("client_schedules")),
            learned_times=learned,
        )


def settings_warnings(s: SettingsFile, week_start: date) -> list[dict]:
    """Rules not checked because an input is missing, or that need attention. Carer IDs and
    counts only. Same codes and wording as the web app's own check (lib/settings.ts)."""
    out: list[dict] = []
    active = [c for c in s.carers if c.active]

    def add(code: str, message: str) -> None:
        out.append({"code": code, "message": message})

    no_hours = [c for c in active if not c.has_hours() and not c.available_any_time]
    if no_hours:
        add("no_working_hours",
            f"{len(no_hours)} active carer(s) are marked not available and have no working hours, so "
            f"they will not be planned: "
            f"{', '.join(c.id for c in no_hours)}.")
    no_dbs = [c for c in active if not c.dbs_expiry]
    if no_dbs:
        add("no_dbs_date",
            f"DBS expiry is missing for {len(no_dbs)} carer(s), so the DBS rule is not checked "
            f"for them: {', '.join(c.id for c in no_dbs)}.")
    no_tr = [c for c in active if not c.training_expiry]
    if no_tr:
        add("no_training_date",
            f"Training expiry is missing for {len(no_tr)} carer(s), so the training rule is not "
            f"checked for them: {', '.join(c.id for c in no_tr)}.")
    expired = [
        c for c in active
        if (c.dbs_expiry and c.dbs_expiry < week_start) or (c.training_expiry and c.training_expiry < week_start)
    ]
    if expired:
        add("expired",
            f"DBS or training has expired for {len(expired)} carer(s); they will not be planned: "
            f"{', '.join(c.id for c in expired)}.")
    no_max = [c for c in active if c.weekly_max_hours is None]
    if no_max:
        add("no_weekly_max",
            f"Weekly maximum hours is not set for {len(no_max)} carer(s), so the default of "
            f"{DEFAULT_WEEKLY_MAX_HOURS} h is used for them: {', '.join(c.id for c in no_max)}.")
    a = s.agency
    if a.get("pay_pence_per_hour") is None or a.get("mileage_pence_per_mile") is None or a.get("travel_time_paid") is None:
        add("agency_defaults",
            "Pay rate, mileage rate or travel-time-paid are not set; standard rates are used to work out travel cost.")
    return out
