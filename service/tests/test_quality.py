"""Plan-against-actual check from a visit times report (made-up names and times)."""

import io
import json
from datetime import datetime, timedelta

import openpyxl

from loidis_service.quality import check_visit_times

HEADER = ["Section", "Date", "Start", "Finish", "Duration", "Status", "Booking Type", "Client", "Carer",
          "Arrived", "Departed", "Punctuality", "Cancelled", "Team"]
D = datetime(2026, 11, 23)


def at(h, m=0, day=0):
    return D + timedelta(days=day, hours=h, minutes=m)


def row(client, carer, start, booked, late=None, stay=None, status=None, team="Zed Branch", typ="Morning Visit"):
    """late: minutes after the booked start the carer checked in (None: no check-in); stay: minutes on site."""
    arrived = start + timedelta(minutes=late) if late is not None else None
    departed = arrived + timedelta(minutes=stay) if arrived and stay is not None else None
    return [client, start, start, start + timedelta(minutes=booked), f"{booked // 60}:{booked % 60:02d}", status, typ,
            client, carer, arrived, departed, float(late) if late is not None else None, False, team]


def xlsx(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Visit Times"
    ws.append(["Visit Times report"])  # a title row above the header
    ws.append(HEADER)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


NAMES = ["Quillfeather, Mrs Ada", "Tumblewick, Mr Bram", "Zanzibar Pettigrew", "Marigold Fenwick"]


def sample():
    a, b = NAMES[0], NAMES[1]
    c1, c2 = NAMES[2], NAMES[3]
    return [
        row(a, c1, at(8), 30, late=-20, stay=30),                    # early 15+, as booked
        row(a, c1, at(9), 30, late=-10, stay=20),                    # early 6-14, 10 shorter (gap 30 min: not back-to-back with the 8:30 end? 30 min gap)
        row(a, c1, at(10), 30, late=0, stay=30),                     # on time
        row(b, c1, at(10, 30), 30, late=8, stay=45),                 # straight after a different client, 8 late, 15 longer
        row(b, c1, at(14), 60, late=12, stay=60),                    # 11-15 late
        row(b, c1, at(18), 60, late=20, stay=200),                   # 16-30 late, forgotten check-out
        row(b, c1, at(20), 30, late=40, stay=30),                    # over 30 late
        row(a, c2, at(8), 30, status="Missed"),                      # missed
        row(a, c2, at(12), 30),                                      # single carer, no check-in
        row(b, c2, at(10, 30), 30),                                  # second carer: c1 checked in to the same visit
        row(a, c2, at(8, 0, day=5), 30),                             # after the cut-off (future)
    ]


def test_buckets_and_stats():
    r = check_visit_times([xlsx(sample())], cutoff=at(23, 0, day=1))
    p = r["punctuality"]
    assert r["counts"]["past"] == 10 and r["counts"]["future"] == 1
    assert p["n"] == 7
    got = {b["key"]: b["n"] for b in p["buckets"]}
    assert got == {"early_15": 1, "early_6_14": 1, "on_time": 1, "late_6_10": 1, "late_11_15": 1, "late_16_30": 1, "late_over_30": 1}
    assert p["median"] == 8.0 and p["up_to_15"] == 5 and p["late_over_15"] == 2


def test_duration_forgotten_checkout_excluded():
    d = check_visit_times([xlsx(sample())], cutoff=at(23, 0, day=1))["duration"]
    assert d["forgotten_checkouts"] == 1 and d["n"] == 6  # 7 with a stay, one of them 140 minutes over
    got = {b["key"]: b["n"] for b in d["buckets"]}
    assert got["shorter_6_10"] == 1 and got["longer_over_10"] == 1 and got["as_booked"] == 4


def test_missed_and_no_checkin_split():
    c = check_visit_times([xlsx(sample())], cutoff=at(23, 0, day=1))["counts"]
    assert c["missed"] == 1
    assert c["no_checkin"] == 2 and c["no_checkin_single"] == 1 and c["no_checkin_second_carer"] == 1


def test_back_to_back_split():
    b = check_visit_times([xlsx(sample())], cutoff=at(23, 0, day=1))["back_to_back"]
    # only the 10:30 visit for Tumblewick follows a different client (Quillfeather 10:00-10:30) for the same carer
    assert b["back_to_back"]["n"] == 1 and b["back_to_back"]["median"] == 8.0
    assert b["other"]["n"] == 6


def test_breakdowns_and_visit_list():
    r = check_visit_times([xlsx(sample())], cutoff=at(23, 0, day=1))
    assert [g["key"] for g in r["by_team"]] == ["Zed Branch"] and r["by_team"][0]["missed"] == 1
    assert [g["key"] for g in r["by_window"]][:2] == ["07-10", "10-14"]
    assert r["by_day"][0]["key"] == "mon"
    v = r["visits"][0]
    assert set(v) == {"i", "date", "start", "team", "type", "punctuality", "duration_diff", "status", "back_to_back", "no_checkin"}
    assert len(r["visits"]) == 10


def test_plan_comparison_counts_only():
    csv = ("BookingId,ClientId,Date,Start,Finish,Duration,BookingType,ClientName,ClientReferenceCode,ExpectedCarers,Carers,IsCancelled,Team\n"
           "1,c1,23/11/2026,08:00:00,08:30:00,0:30,Morning Visit,Ada Quillfeather,R1,1,Zanzibar Pettigrew,False,Zed Branch\n"
           "2,c2,23/11/2026,10:30:00,11:00:00,0:30,Morning Visit,Bram Tumblewick,R2,1,Someone Else,False,Zed Branch\n")
    r = check_visit_times([xlsx(sample())], bookings=csv.encode(), cutoff=at(23, 0, day=1))
    p = r["plan"]
    assert p["same_carer"] == 1 and p["different_carer"] == 1 and p["no_plan_found"] == 5


def test_endpoint_returns_no_names(client):
    files = [("visit_times", ("a.xlsx", xlsx(sample()), "application/octet-stream"))]
    res = client.post("/quality/visit-times", files=files)
    assert res.status_code == 200, res.text
    body = res.json()
    text = json.dumps(body)
    for name in NAMES:
        for word in name.replace(",", "").split():
            if len(word) > 3:
                assert word not in text
    assert body["counts"]["with_arrival"] == 7


def test_endpoint_errors_have_no_values(client):
    assert client.post("/quality/visit-times", files=[("x", ("a", b"1"))]).status_code == 400
    res = client.post("/quality/visit-times", files=[("visit_times", ("a.xlsx", b"not a workbook"))])
    assert res.status_code == 422 and "error" in res.json()
