"""Learning from visit times reports (docs/ENGINE_API.md). Made-up names and times only."""

import io
import json
from datetime import date, datetime, timedelta

import pytest
from openpyxl import Workbook

from loidis_service.bookings import parse_bookings
from loidis_service.errors import ServiceError
from loidis_service.settings_file import SettingsFile
from loidis_service.visit_times import PEAK_MIN_MINUTES, PEAK_MIN_N, join_to_bookings, learn_times, name_key, parse_report

COLS = ["BookingId", "ClientId", "Date", "Start", "Finish", "Duration", "BookingType", "ClientName",
        "ClientReferenceCode", "ExpectedCarers", "Carers", "IsCancelled", "Team"]
MON = date(2026, 11, 23)
NAMES = {"cA": "Alderfield, Mrs Ann", "cB": "Bexley, Mr Bob", "cC": "Corley, Miss Cat"}
CARER_REPORT, CARER_BOOKING = "Quill, Dana", "Dana Quill"


def hm(m):
    return f"{m // 60:02d}:{m % 60:02d}:00"


def bookings_csv(visits):
    """visits: (client, day, start_min, dur_min, type)"""
    lines = [",".join(COLS)]
    for i, (c, d, s, dur, t) in enumerate(visits):
        lines.append(",".join([f"b{i}", c, d.strftime("%d/%m/%Y"), hm(s), hm(s + dur), f"{dur // 60}:{dur % 60:02d}", t,
                               f'"{NAMES[c]}"', "REF" + c, "1", CARER_BOOKING, "No", "Testteam"]))
    return "\n".join(lines).encode()


def at(d, minute, sec=0):
    return datetime(d.year, d.month, d.day, minute // 60, minute % 60, sec)


def xlsx(rows, pre=2, shuffle=False):
    """rows: dicts with client, day, start, dur, arr, dep (minutes or None), status, cancelled, type"""
    head = ["Section", "Date", "Start", "Finish", "Duration", "Status", "Booking Type", "Client", "Carer", "Arrived",
            "Departed", "Cancelled", "Team", "Extra"]
    if shuffle:
        head = head[::-1]
    wb = Workbook()
    ws = wb.active
    ws.title = "Visit Times"
    for i in range(pre):
        ws.append([f"title line {i}"])
    ws.append(head)
    for r in rows:
        v = {"Section": NAMES[r["client"]], "Client": NAMES[r["client"]], "Date": at(r["day"], r["start"]),
             "Start": at(r["day"], r["start"]), "Finish": at(r["day"], r["start"] + r["dur"]),
             "Duration": f"{r['dur'] // 60}:{r['dur'] % 60:02d}", "Status": r.get("status"),
             "Booking Type": r.get("type", "Morning Visit"), "Carer": CARER_REPORT,
             "Arrived": at(r["day"], r["arr"]) if r.get("arr") is not None else None,
             "Departed": at(r["day"], r["dep"]) if r.get("dep") is not None else None,
             "Cancelled": bool(r.get("cancelled")), "Team": "Testteam", "Extra": "x"}
        ws.append([v[h] for h in head])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def scenario(n_days=5):
    visits, rows = [], []
    for k in range(n_days):
        d = MON + timedelta(days=k)
        visits += [("cA", d, 540, 30, "Morning Visit"), ("cB", d, 585, 30, "Morning Visit")]
        # A: 40 min stay (10 over, 3 min late); B arrives 12 min after A's check-out, 10 min late, leaves early
        rows += [dict(client="cA", day=d, start=540, dur=30, arr=543, dep=583, status="Arrived"),
                 dict(client="cB", day=d, start=585, dur=30, arr=595, dep=610, status="Arrived")]
    return visits, rows


def run(rows, visits, locations=None):
    bookings = parse_bookings(bookings_csv(visits), allow_many_weeks=True)[0]
    return learn_times([parse_report(xlsx(rows))], bookings, locations)


def test_header_found_below_title_rows_and_any_column_order():
    visits, rows = scenario(1)
    for shuffle in (False, True):
        parsed = parse_report(xlsx(rows, pre=3, shuffle=shuffle))
        assert len(parsed) == 2 and parsed[0].start == at(MON, 540) and parsed[0].booked_min == 30
    with pytest.raises(ServiceError) as e:
        parse_report(b"not a workbook")
    assert "xlsx" in e.value.message
    wb = Workbook()
    wb.active.append(["Only", "Junk"])
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(ServiceError) as e:
        parse_report(buf.getvalue())
    assert "header" in e.value.message.lower()


def test_name_keys_ignore_order_case_and_titles():
    assert name_key("Quill, Dana") == name_key("dana QUILL")
    assert name_key("Alderfield, Mrs Ann") == name_key("Ann Alderfield")


def test_join_by_name_date_start_and_carer_tiebreak():
    visits, rows = scenario(2)
    bookings = parse_bookings(bookings_csv(visits), allow_many_weeks=True)[0]
    rep = parse_report(xlsx(rows))
    assert join_to_bookings(rep, bookings) == 4 and {r.client_id for r in rep} == {"cA", "cB"}
    # a visit at a time no booking has does not match; a retimed one matches through its original start
    rows[0]["start"] = 550
    rep = parse_report(xlsx(rows))
    assert join_to_bookings(rep, bookings) == 3
    rep[0].orig_start = at(MON, 540)
    assert join_to_bookings(rep, bookings) == 4
    assert join_to_bookings(parse_report(xlsx(scenario(1)[1])), []) == 0


def test_two_bookings_at_one_time_are_told_apart_by_carer():
    # two different clients can share a name key only by accident; the same client twice resolves by carer
    visits = [("cA", MON, 540, 30, "Morning Visit"), ("cA", MON, 540, 30, "Morning Visit")]
    bookings = parse_bookings(bookings_csv(visits).replace(b"b1,", b"b9,"), allow_many_weeks=True)[0]
    rep = parse_report(xlsx([dict(client="cA", day=MON, start=540, dur=30, arr=540, dep=570)]))
    assert join_to_bookings(rep, bookings) == 1 and rep[0].client_id == "cA"


def test_pair_travel_median_needs_three_and_waits_are_dropped():
    visits, rows = scenario(5)
    # day 5 becomes a long wait (110 min): dropped, so 4 samples of 12 remain
    rows[-1].update(arr=700, dep=715)
    learned, info = run(rows, visits)
    assert learned["pair_travel"] == [{"from": "cA", "to": "cB", "minutes": 12, "n": 4}]
    assert info["pairs_learned"] == 1
    learned, _ = run(rows[:4], visits)  # two samples only
    assert learned["pair_travel"] == []


def test_overruns_only_positive_n3_and_forgotten_checkouts_excluded():
    visits, rows = scenario(5)
    learned, info = run(rows, visits)
    assert learned["overruns"] == [{"client_id": "cA", "booking_type": "Morning Visit", "minutes": 10, "n": 5}]
    assert info["overruns_learned"] == 1  # B left 5 min early: never a negative overrun
    # a forgotten check-out (over 90 min from the booking) is left out, so n drops to 4
    rows[0].update(dep=543 + 300)
    learned, _ = run(rows, visits)
    assert learned["overruns"][0]["n"] == 4
    # only two clean samples: not learned
    learned, _ = run(rows[:4], visits)
    assert learned["overruns"] == []


def test_missed_cancelled_and_no_arrival_are_counted_not_learned():
    visits, rows = scenario(5)
    rows.append(dict(client="cA", day=MON, start=900, dur=30, status="Missed"))
    rows.append(dict(client="cA", day=MON, start=1000, dur=30, cancelled=True))
    rows.append(dict(client="cB", day=MON, start=1100, dur=30))
    visits += [("cA", MON, 900, 30, "Morning Visit")]
    learned, info = run(rows, visits)
    assert info["missed"] == 1 and info["cancelled"] == 1 and info["rows"] == 13
    assert learned["punctuality"]["n"] == 10  # arrived visits only
    assert info["matched"] == 11 and info["unmatched"] == 1  # the unbooked no-arrival row


def test_punctuality_numbers_and_allowance_suggestion():
    visits, rows = scenario(5)
    learned, _ = run(rows, visits)
    p = learned["punctuality"]
    # A: 3 min late, B: 10 min late (five of each)
    assert p["n"] == 10 and p["median"] == 6.5 and p["within_5"] == 0.5 and p["within_10"] == 1.0
    assert p["within_15"] == 1.0 and p["p90"] == 10.0
    assert p["by_window"] == [{"from": "07:00", "to": "10:00", "n": 10, "median": 6.5, "within_15": 1.0}]
    assert p["suggested_allowance"] == 10
    assert learned["source_weeks"] == ["2026-11-23"]


def test_peak_extra_uses_estimate_with_locations_else_lateness():
    visits, rows = scenario(20)
    locs = {"cA": (50.7100, -2.4400), "cB": (50.7200, -2.4400)}  # 1.1 km apart: estimate 6.8 min
    learned, _ = run(rows, visits, locs)
    assert learned["peak_extra_basis"] == "travel_estimate"
    assert learned["peak_extra"] == [{"team": None, "from": "07:00", "to": "10:00", "minutes": 5, "n": 20},
                                     {"team": "Testteam", "from": "07:00", "to": "10:00", "minutes": 5, "n": 20}]
    learned, _ = run(rows, visits, None)
    assert learned["peak_extra_basis"] == "lateness_back_to_back"
    assert learned["peak_extra"][0] == {"team": None, "from": "07:00", "to": "10:00", "minutes": 10, "n": 20}
    # fewer than PEAK_MIN_N trips in a window: nothing
    visits19, rows19 = scenario(19)
    learned, _ = run(rows19, visits19, locs)
    assert learned["peak_extra"] == []


def test_peak_extra_dropped_below_the_minutes_gate():
    assert (PEAK_MIN_N, PEAK_MIN_MINUTES) == (20, 5)
    visits, rows = scenario(20)
    locs = {"cA": (50.7100, -2.4400), "cB": (50.7300, -2.4400)}  # 2.2 km apart: extra about 2 min, under the gate
    learned, _ = run(rows, visits, locs)
    assert learned["peak_extra"] == []


def test_settings_round_trip_with_and_without_learned_times(files):
    base = json.loads(files["settings"])
    s = SettingsFile.from_dict(base)
    assert s.learned_times is None and "learned_times" not in s.to_dict()
    visits, rows = scenario(5)
    learned, _ = run(rows, visits)
    base["learned_times"] = learned
    s2 = SettingsFile.from_dict(base)
    assert s2.learned_times == learned and SettingsFile.from_json(s2.to_json()).learned_times == learned
    base["learned_times"] = "nope"
    with pytest.raises(ServiceError):
        SettingsFile.from_dict(base)


def test_endpoint_returns_counts_only(client):
    visits, rows = scenario(5)
    fs = [("bookings", ("b.csv", bookings_csv(visits), "text/csv")),
          ("visit_times", ("v1.xlsx", xlsx(rows), "application/octet-stream"))]
    r = client.post("/schedules/learn", files=fs)
    assert r.status_code == 200, r.text
    out = r.json()
    info = out["visit_times_info"]
    assert info == {"rows": 10, "matched": 10, "unmatched": 0, "weeks": 1, "missed": 0, "cancelled": 0,
                    "pairs_learned": 1, "overruns_learned": 1}
    assert out["learned_times"]["pair_travel"][0]["minutes"] == 12
    blob = json.dumps({"i": info, "l": out["learned_times"]})
    for word in ("Alderfield", "Bexley", "Quill", "Dana", "Ann", "Bob"):
        assert word not in blob
    bad = client.post("/schedules/learn", files=[fs[0], ("visit_times", ("v.xlsx", b"junk", "application/octet-stream"))])
    assert bad.status_code == 422 and "Visit times file 1" in bad.json()["error"]
    plain = client.post("/schedules/learn", files=[fs[0]]).json()
    assert "learned_times" not in plain and "visit_times_info" not in plain
