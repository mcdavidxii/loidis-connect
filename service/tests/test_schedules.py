"""Client schedules (learn, settings, draft run), the final check against the real week, and the team
rules (no team = not planned; Dorchester is its own area). Made-up data only."""

import csv
import io
import json
from datetime import date, timedelta

import pytest

from loidis_service import fake_data
from loidis_service.bookings import parse_bookings
from loidis_service.build import build
from loidis_service.cll import fetch_api_data, normalise
from loidis_service.errors import ServiceError
from loidis_service.schedules import scheduled_bookings
from loidis_service.settings_file import SettingsFile, normalise_team_regions

from conftest import client_names, wait_done

WEEKS = [fake_data.schedule_week_csv(i).encode() for i in range(4)]
CLIENT_LIST = fake_data.client_list_csv().encode()
DRAFT_WEEK = "2026-11-23"  # four weeks after the first learned week: the fortnightly client is in


def learn(client, files=None, client_list=CLIENT_LIST, settings=None):
    fs = [("bookings", (f"w{i}.csv", b, "text/csv")) for i, b in enumerate(files or WEEKS)]
    if client_list:
        fs.append(("client_list", ("clients.csv", client_list, "text/csv")))
    if settings:
        fs.append(("settings", ("s.json", settings, "application/json")))
    return client.post("/schedules/learn", files=fs)


# --------------------------------------------------------------------------- learning
def test_learn_weekly_fortnightly_one_offs_and_flags(client, logs):
    r = learn(client)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["weeks"] == ["2026-10-26", "2026-11-02", "2026-11-09", "2026-11-16"]
    sch = out["schedules"]

    def visits(cid):
        return {(tuple(v["days"]), v["start"], v["booking_type"]): v for v in sch[cid]["visits"]}

    # weekly, start times 07:59-08:01 rounded to 5 minutes, five weekdays merged into one visit
    c01 = sch["api-C01"]
    assert c01["confirmed"] is False and c01["client_ref"] == "CL-001" and c01["learned_from"] == out["weeks"]
    assert len(c01["visits"]) == 1
    v = c01["visits"][0]
    assert v["days"] == ["mon", "tue", "wed", "thu", "fri"] and v["start"] == "08:00" and v["duration_min"] == 45
    assert v["repeat"] == "weekly" and v["fortnight_anchor"] is None and v["carers_needed"] == 1
    assert c01["display_name"] == "Fakeley, A"
    # two visits of the same client stay apart when their time or type differ; same time merges days
    v2 = visits("api-C02")
    assert set(v2) == {(("mon", "wed"), "20:30", "Bed Visit"), (("tue",), "12:30", "Lunch Visit")}
    # double-up
    assert sch["api-C04"]["visits"][0]["carers_needed"] == 2 and len(sch["api-C04"]["visits"][0]["days"]) == 7
    # fortnightly: in weeks 0 and 2 only; the anchor is the first week it was seen
    c03 = sch["api-C03"]["visits"][0]
    assert c03["repeat"] == "fortnightly" and c03["fortnight_anchor"] == "2026-10-26" and c03["days"] == ["thu"]
    # a cancelled booking is ignored (C05 has a cancelled Tuesday visit every week)
    assert sch["api-C05"]["visits"][0]["days"] == ["mon"]
    # a one-off is listed, not added
    assert [o["client_ref"] for o in out["one_offs"]] == ["CL-009"] and "api-C09" not in sch
    o = out["one_offs"][0]
    assert (o["date"], o["start"], o["duration_min"], o["booking_type"]) == ("2026-11-06", "14:00", 30, "Tea Visit")
    assert o["display_name"] == "Testwick, I" and o["client_id"] == "api-C09"
    # flags
    flags = {(f["client_ref"], f["kind"]): f for f in out["flags"]}
    ch = flags[("CL-006", "changed")]
    assert ch["detail"] == "Schedule changed in CareLineLive on 12/11/2026 – check their visits"
    assert ch["client_id"] == "api-C06" and ch["display_name"]
    assert ("CL-007", "suspended") in flags
    assert ("CL-008", "no_bookings_in_period") in flags
    assert ("CL-001", "changed") not in flags
    assert out["counts"]["schedules"] == len(sch) == 8 and out["counts"]["fortnightly"] == 1
    assert out["counts"]["one_offs"] == 1 and out["counts"]["weeks"] == 4
    # nothing personal in the logs
    joined = "\n".join(logs.lines)
    assert not [n for n in client_names() if n in joined]


def test_learn_accepts_many_weeks_in_one_file_and_without_a_client_list(client):
    rows = list(csv.reader(io.StringIO(WEEKS[0].decode())))
    for w in WEEKS[1:]:
        rows += list(csv.reader(io.StringIO(w.decode())))[1:]
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\r\n").writerows(rows)
    r = learn(client, files=[buf.getvalue().encode()], client_list=None)
    assert r.status_code == 200 and len(r.json()["weeks"]) == 4 and r.json()["flags"] == []
    # one week alone: everything is weekly (it is in at least half the weeks supplied)
    one = learn(client, files=[WEEKS[0]], client_list=None).json()
    assert one["one_offs"] == [] and one["schedules"]["api-C03"]["visits"][0]["repeat"] == "weekly"


def test_learn_two_weeks_is_not_fortnightly_and_errors_are_plain(client):
    two = learn(client, files=[WEEKS[0], WEEKS[1]], client_list=None).json()
    # C03 is only in week 0 of 2: half the weeks, so weekly; fortnightly needs 3 weeks supplied
    assert two["schedules"]["api-C03"]["visits"][0]["repeat"] == "weekly"
    assert learn(client, files=[b"nope"], client_list=None).status_code == 422
    r = client.post("/schedules/learn", files=[("client_list", ("c.csv", CLIENT_LIST, "text/csv"))])
    assert r.status_code == 400
    bad = learn(client, client_list=b"Name,Team\r\nx,y\r\n")
    assert bad.status_code == 422 and "ClientReferenceCode" in bad.json()["error"]


def test_runs_still_take_only_one_week(client, files):
    both = WEEKS[0].decode() + "\n".join(WEEKS[1].decode().splitlines()[1:]) + "\r\n"
    r = client.post("/runs", data={"mode": "new"}, files={"bookings": ("b.csv", both.encode(), "text/csv"),
                                                          "settings": ("s.json", files["settings"], "application/json")})
    assert r.status_code == 422 and "different weeks" in r.json()["error"]


# --------------------------------------------------------------------------- settings file
def schedules_settings(files, confirm=True, **over):
    d = json.loads(files["settings"])
    d["version"] = 2
    learned = learn_dict()
    d["client_schedules"] = {}
    for cid, sc in learned["schedules"].items():
        sc = {k: v for k, v in sc.items() if k != "display_name"}
        sc["confirmed"] = confirm
        d["client_schedules"][cid] = sc
    d["client_schedules"].update(over)
    return d


def learn_dict():
    from loidis_service.schedules import learn as _learn

    return _learn(WEEKS, CLIENT_LIST, None)


def test_settings_version_two_round_trip_and_old_files(files):
    d = schedules_settings(files)
    s = SettingsFile.from_dict(d)
    assert s.to_dict()["version"] == 2
    assert SettingsFile.from_dict(s.to_dict()).to_dict() == s.to_dict()
    assert s.client_schedules["api-C03"].visits[0].fortnight_anchor == date(2026, 10, 26)
    assert s.to_dict()["client_schedules"]["api-C01"]["visits"][0]["days"] == ["mon", "tue", "wed", "thu", "fri"]
    old = SettingsFile.from_json(files["settings"])  # a version 1 file
    assert json.loads(files["settings"])["version"] == 1 and old.client_schedules == {}
    assert old.to_dict()["client_schedules"] == {}


def test_suggested_time_round_trip_and_old_files_load(files):
    d = schedules_settings(files, confirm=True)
    v0 = d["client_schedules"]["api-C01"]["visits"][0]
    assert "suggested_start" not in v0  # old files carry neither field
    s = SettingsFile.from_dict(d)
    v = s.client_schedules["api-C01"].visits[0]
    assert v.suggested_start is None and v.suggested_reason is None
    assert "suggested_start" not in v.to_dict() and "suggested_reason" not in v.to_dict()
    v0["suggested_start"] = "10:44"
    v0["suggested_reason"] = "Shared-carer clash with another client's Morning Visit on Monday"
    s2 = SettingsFile.from_dict(d)
    out = s2.client_schedules["api-C01"].visits[0].to_dict()
    assert out["suggested_start"] == "10:44" and out["start"] == v0["start"] and out["suggested_reason"].startswith("Shared-carer")
    assert SettingsFile.from_dict(s2.to_dict()).to_dict() == s2.to_dict()
    d["client_schedules"]["api-C01"]["visits"][0]["suggested_start"] = "25:00"
    with pytest.raises(ServiceError):
        SettingsFile.from_dict(d)


def test_drafts_use_the_usual_start_not_the_suggestion(files):
    d = schedules_settings(files, confirm=True)
    v0 = d["client_schedules"]["api-C01"]["visits"][0]
    usual = v0["start"]
    v0["suggested_start"] = "03:17"
    v0["suggested_reason"] = "Shared-carer clash with another client's Morning Visit on Monday"
    bs, _ = scheduled_bookings(SettingsFile.from_dict(d), date(2026, 11, 23))
    mine = [b for b in bs if b.client_id == "api-C01"]
    h, m = usual.split(":")
    assert mine and all(b.start != 3 * 60 + 17 for b in mine)
    assert any(b.start == int(h) * 60 + int(m) for b in mine)


def test_bad_schedules_are_counted_not_echoed(files):
    d = schedules_settings(files)
    d["client_schedules"]["api-C03"]["visits"][0]["fortnight_anchor"] = "2026-10-27"  # not a Monday
    d["client_schedules"]["api-C01"]["visits"][0]["days"] = ["funday"]
    with pytest.raises(ServiceError) as e:
        SettingsFile.from_dict(d)
    assert e.value.status == 422 and "2 client schedule(s)" in e.value.message and "funday" not in e.value.message


def test_fortnightly_weeks_and_confirmed_only(files):
    s = SettingsFile.from_dict(schedules_settings(files, confirm=True))
    wk = {w: {b.client_id for b in scheduled_bookings(s, date.fromisoformat(w))[0]} for w in ("2026-11-23", "2026-11-30")}
    assert "api-C03" in wk["2026-11-23"] and "api-C03" not in wk["2026-11-30"]  # every second week
    assert {"api-C01", "api-C04"} <= wk["2026-11-23"] & wk["2026-11-30"]
    bs, info = scheduled_bookings(s, date(2026, 11, 23), {"CL-007"})
    assert "api-C07" not in {b.client_id for b in bs} and info["suspended"] == 1
    assert all(b.booking_id.startswith("DRAFT-") and b.generated and not b.carer_names for b in bs)
    s2 = SettingsFile.from_dict(schedules_settings(files, confirm=False))
    bs, info = scheduled_bookings(s2, date(2026, 11, 23))
    assert bs == [] and info["unconfirmed"] == len(s2.client_schedules)


# --------------------------------------------------------------------------- the draft run
@pytest.fixture(scope="module")
def draft(client, files):
    d = schedules_settings(files)
    d["agency"]["search_seconds_per_day"] = 1
    d["client_schedules"]["api-C06"]["confirmed"] = False  # one unconfirmed schedule
    settings = json.dumps(d).encode()
    r = client.post("/runs", data={"source": "schedules", "week_start": DRAFT_WEEK, "mode": "new"},
                    files={"settings": ("s.json", settings, "application/json"),
                           "client_list": ("c.csv", CLIENT_LIST, "text/csv")})
    assert r.status_code == 201, r.text
    run_id = r.json()["run_id"]
    body = wait_done(client, run_id)
    assert body["status"] == "done", body
    return {"id": run_id, "result": body["result"], "settings": settings}


def test_draft_run_result(client, draft):
    res = draft["result"]
    assert res["draft"] is True and res["mode"] == "new" and res["draft_check"] is None
    assert any(n["message"] == "Draft from client schedules – bookings for this week are not generated in CareLineLive yet."
               for n in res["notices"])
    visits = [v for t in res["teams"].values() for v in t["visits"]]
    assert visits and all(v["booking_id"] is None and v["id"].startswith("DRAFT-") for v in visits)
    assert all(v["current_assigned"] == [] for v in visits)
    assert {t["week_start"] for t in res["teams"].values()} == {DRAFT_WEEK}
    assert list(res["teams"]) == ["Leeds", "Dorchester"]  # no Weymouth client has a schedule here
    ids = {t["id"] for t in [c for rep in res["teams"].values() for c in rep["clients"]]}
    assert "api-C07" not in ids and "api-C06" not in ids  # suspended, and unconfirmed
    assert "api-C03" in ids  # the fortnightly client is in this week
    w = {x["code"]: x["message"] for x in res["warnings"]}
    assert w["schedule_unconfirmed"].startswith("1 client schedule(s) are not confirmed")
    assert "clients have no schedule yet, so they are not in this draft" in w["schedule_missing"]
    assert any(n["code"] == "clients_suspended" for n in res["notices"])
    assert res["changes"] == [] and res["change_summary"] is None


def test_draft_run_for_a_past_week(client, files, draft):
    past = "2026-10-12"  # a Monday six weeks before DRAFT_WEEK (same fortnight, so the fortnightly client is in)
    assert date.fromisoformat(past).weekday() == 0
    r = client.post("/runs", data={"source": "schedules", "week_start": past, "mode": "new"},
                    files={"settings": ("s.json", draft["settings"], "application/json"),
                           "client_list": ("c.csv", CLIENT_LIST, "text/csv")})
    assert r.status_code == 201, r.text
    body = wait_done(client, r.json()["run_id"])
    assert body["status"] == "done", body
    res = body["result"]
    assert res["draft"] is True
    assert {t["week_start"] for t in res["teams"].values()} == {past}
    days = {v["day"] for t in res["teams"].values() for v in t["visits"]}
    assert days and days <= set(range(7))  # visit days are offsets from the (past) Monday
    rows = list(csv.DictReader(io.StringIO(client.get(f"/runs/{r.json()['run_id']}/export/allocation.csv").content.decode("utf-8-sig"))))
    dates = {x["Date"] for x in rows}
    assert rows and all(d[-4:] == "2026" and d[3:5] == "10" for d in dates), dates


def test_draft_exports_say_not_generated_yet(client, draft):
    r = client.get(f"/runs/{draft['id']}/export/allocation.csv")
    assert r.status_code == 200
    rows = list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows and {x["Booking ID"] for x in rows} == {"not generated yet"}
    assert client.get(f"/runs/{draft['id']}/export/changes.csv").status_code == 200
    assert client.get(f"/runs/{draft['id']}/export/notes.csv").status_code == 200


def test_schedule_run_refusals(client, files, draft):
    s = ("s.json", draft["settings"], "application/json")
    base = {"source": "schedules", "week_start": DRAFT_WEEK}
    r = client.post("/runs", data={**base, "mode": "improve"}, files={"settings": s})
    assert r.status_code == 422 and "can only make a new rota" in r.json()["error"]
    assert client.post("/runs", data={"source": "schedules", "mode": "new"}, files={"settings": s}).status_code == 400
    assert client.post("/runs", data={**base, "week_start": "2026-11-24", "mode": "new"}, files={"settings": s}).status_code == 400
    assert client.post("/runs", data={**base, "mode": "new"}, files={"x": ("x", b"1")}).status_code == 422  # no settings
    # a week with nothing to plan: every schedule unconfirmed
    d = schedules_settings(files, confirm=False)
    r = client.post("/runs", data={**base, "mode": "new"},
                    files={"settings": ("s.json", json.dumps(d).encode(), "application/json")})
    assert r.status_code == 422 and "No confirmed client schedule" in r.json()["error"]


# --------------------------------------------------------------------------- final check against the real week
def real_week_rows(drop=(), add=(), retime=()):
    """The 'real' bookings of the draft week: the schedule pattern of week 3 moved forward four weeks,
    for the clients that are in the draft. Edits: drop a (client, weekday), add a booking, retime."""
    rows = []
    for r in fake_data.schedule_rows(3):
        if r["cancelled"] or r["client"] in ("C06", "C07", "C09"):
            continue
        r = dict(r, date=r["date"] + timedelta(days=7), start=round(r["start"] / 5) * 5)
        if r["client"] == "C03":
            continue
        if (r["client"], r["date"].weekday()) in drop:
            continue
        for (cl, wd), new in retime:
            if (r["client"], r["date"].weekday()) == (cl, wd):
                r["start"] = new
        rows.append(r)
    # C03 is fortnightly: in the draft week (Thursday 16:30)
    rows.append({"client": "C03", "date": date(2026, 11, 26), "start": 16 * 60 + 30, "duration": 30,
                 "type": "Tea Visit", "need": 1, "cancelled": False})
    rows += list(add)
    return rows


@pytest.fixture(scope="module")
def checked(client, files, draft):
    alloc = client.get(f"/runs/{draft['id']}/export/allocation.csv").content
    extra = {"client": "C01", "date": date(2026, 11, 28), "start": 10 * 60, "duration": 45, "type": "Morning Visit",
             "need": 1, "cancelled": False}
    rows = real_week_rows(drop={("C10", 4)}, add=[extra], retime={(("C05", 0), 9 * 60 + 45)})
    real = fake_data.rows_csv(rows).encode()
    n_real = len(rows)
    settings = draft["settings"]
    r = client.post("/runs", data={"mode": "new", "change_cost_pence": "1000"},
                    files={"bookings": ("b.csv", real, "text/csv"), "settings": ("s.json", settings, "application/json"),
                           "draft": ("allocation.csv", alloc, "text/csv")})
    assert r.status_code == 201, r.text
    body = wait_done(client, r.json()["run_id"])
    assert body["status"] == "done", body
    return {"result": body["result"], "n_real": n_real, "rows": rows}


def test_draft_check_added_removed_retimed(checked):
    res = checked["result"]
    assert res["mode"] == "improve" and res["draft"] is False  # a draft file forces improve mode
    dc = res["draft_check"]
    assert [x["date"] for x in dc["added"]] == ["2026-11-28"] and dc["added"][0]["start"] == "10:00"
    assert dc["added"][0]["client"] == "Fakeley, A" and dc["added"][0]["booking_type"] == "Morning Visit"
    assert [(x["date"], x["start"]) for x in dc["removed"]] == [("2026-11-27", "17:00")]
    assert dc["removed"][0]["booking_type"] == "Tea Visit"
    assert [(x["date"], x["start"], x["draft_start"]) for x in dc["retimed"]] == [("2026-11-23", "09:45", "09:00")]
    assert "45 min later" in dc["retimed"][0]["summary"]
    assert dc["matched"] == checked["n_real"] - 2  # the added and the retimed one are not exact matches
    assert all(x["summary"] for k in ("added", "removed", "retimed") for x in dc[k]) and dc["summary"]
    assert "not in the draft" in dc["added"][0]["summary"] and "not in the real week" in dc["removed"][0]["summary"]
    # improve mode starts from the draft plan: the matched visits carry the draft's carers
    visits = [v for t in res["teams"].values() for v in t["visits"]]
    assert sum(1 for v in visits if v["current_assigned"]) > 0.7 * len(visits)
    assert all(v["booking_id"] for v in visits)  # the real week has booking ids
    assert res["change_summary"] is not None


# --------------------------------------------------------------------------- team rules
def _api_without_teams(*carer_ids):
    raw = fake_data.fake_api_raw()
    for c in raw["carers"]:
        if c["id"] in carer_ids:
            c["relationships"]["teams"] = {"data": []}
    return normalise(raw)


def _settings_no_teams(files, *carer_ids):
    d = json.loads(files["settings"])
    for c in d["carers"]:
        if c["id"] in carer_ids:
            c["teams"] = []
    return SettingsFile.from_dict(d)


def test_active_carer_with_no_team_is_placed_by_their_visits(files):
    """The Active tick decides who is planned (2026-11-19); a team only places a carer in a region."""
    rows = parse_bookings(files["bookings"])[0]
    k7 = fake_data.booking_name(next(c for c in fake_data.agency()[0] if c.id == "K007"))
    assert any(k7 in b.carer_names for b in rows)
    for mode in ("new", "improve"):
        s = _settings_no_teams(files, "K007")
        b = build(rows, _api_without_teams("K007"), s, mode, 1000, {}, None)
        assert "K007" in {c.id for r in b.regions for c in r.problem.carers}
        assert not any(w["code"] == "carer_no_team" for w in b.warnings)


def test_active_carer_with_no_team_and_no_visits_is_left_out_with_a_warning(files):
    rows = parse_bookings(files["bookings"])[0]
    d = json.loads(files["settings"])
    d["carers"].append({"id": "K999", "name": "Made Up Carer", "teams": [], "working_hours": {}, "active": True})
    b = build(rows, _api_without_teams(), SettingsFile.from_dict(d), "new", 0, {}, None)
    assert "K999" not in {c.id for r in b.regions for c in r.problem.carers}
    w = next(w for w in b.warnings if w["code"] == "carer_no_team")
    assert w["message"].startswith("1 carer has no team and no visits this week") and "K999" in w["message"]


def test_unticked_carer_is_not_planned_even_with_a_team(files):
    rows = parse_bookings(files["bookings"])[0]
    d = json.loads(files["settings"])
    next(c for c in d["carers"] if c["id"] == "K007")["active"] = False
    b = build(rows, fetch_api_data(), SettingsFile.from_dict(d), "new", 0, {}, None)
    planned = {c.id for r in b.regions for c in r.problem.carers if c.availability}
    assert "K007" not in planned


def test_carer_team_from_settings_counts_and_inactive_no_team_is_quiet(files):
    rows = parse_bookings(files["bookings"])[0]
    # no team in CareLineLive but one in the settings file: planned, no warning
    s = SettingsFile.from_json(files["settings"])
    b = build(rows, _api_without_teams("K013"), s, "new", 0, {}, None)
    assert "K013" in {c.id for r in b.regions for c in r.problem.carers}
    assert not any(w["code"] == "carer_no_team" for w in b.warnings)
    # an inactive carer with no team and no visits does not raise the warning
    d = json.loads(files["settings"])
    k13 = next(c for c in d["carers"] if c["id"] == "K013")
    k13["teams"], k13["active"] = [], False
    b = build(rows, _api_without_teams("K013"), SettingsFile.from_dict(d), "new", 0, {}, None)
    assert not any(w["code"] == "carer_no_team" for w in b.warnings)


def test_dorchester_is_its_own_area_and_dorset_is_an_old_name_for_weymouth(files):
    assert normalise_team_regions(None) == {
        "Leeds": ["Leeds"], "Weymouth": ["Weymouth"], "Dorchester": ["Dorchester"]}
    old = {"Leeds": "Leeds", "Dorchester": "Dorset", "Weymouth": "Dorset"}
    # an old file naming a Dorset region keeps its combined shape, mapped to Weymouth (not migrated)
    assert normalise_team_regions(old) == {"Leeds": ["Leeds"], "Weymouth": ["Dorchester", "Weymouth"]}
    assert normalise_team_regions({"Dorset": ["Weymouth", "Dorchester"], "Leeds": ["Leeds"]}) == {
        "Weymouth": ["Weymouth", "Dorchester"], "Leeds": ["Leeds"]}
    rows = parse_bookings(files["bookings"])[0]
    d = json.loads(files["settings"])
    d["agency"]["team_regions"] = old  # a settings file saved before the change
    b = build(rows, fetch_api_data(), SettingsFile.from_dict(d), "new", 0, {}, None)
    assert [r.name for r in b.regions] == ["Leeds", "Weymouth"]
    assert not any(w["code"] == "unmapped_team" for w in b.warnings)
    region = next(r for r in b.regions if r.name == "Weymouth")
    assert {"K007", "K010"} <= set(region.problem.carer_by_id)
    # with the new default, Dorchester is its own area with its own carers
    d["agency"]["team_regions"] = None
    b = build(rows, fetch_api_data(), SettingsFile.from_dict(d), "new", 0, {}, None)
    assert [r.name for r in b.regions] == ["Leeds", "Weymouth", "Dorchester"]
    dor = next(r for r in b.regions if r.name == "Dorchester")
    wey = next(r for r in b.regions if r.name == "Weymouth")
    assert {t for b_ in rows for t in b_.teams if b_.client_id in dor.client_ref} == {"Dorchester"}
    assert {t for b_ in rows for t in b_.teams if b_.client_id in wey.client_ref} == {"Weymouth"}
    assert {"K007", "K008", "K009"} <= set(dor.problem.carer_by_id)


# --------------------------------------------------------------------------- tolerant learning
def _rows(client_id, week_days, start=8 * 60, dur=30, typ="Morning Visit", need=1):
    """week_days: [(week index, weekday, start offset in minutes)] for one fake client."""
    return [{"client": client_id, "date": fake_data.SCHEDULE_WEEKS[w] + timedelta(days=d), "start": start + off,
             "duration": dur, "type": typ, "need": need, "cancelled": False} for w, d, off in week_days]


def _learn_rows(client, rows_by_week):
    files = [fake_data.rows_csv(r).encode() for r in rows_by_week]
    return learn(client, files=files, client_list=None).json()


def test_a_visit_moved_ten_to_fifteen_minutes_stays_weekly(client):
    wk = [_rows("C01", [(i, 0, off)]) for i, off in enumerate([0, 15, -10])]
    out = _learn_rows(client, wk)
    v = out["schedules"]["api-C01"]["visits"]
    assert len(v) == 1 and v[0]["repeat"] == "weekly" and v[0]["start"] == "08:00" and out["one_offs"] == []
    assert out["counts"]["irregular"] == 0


def test_slot_values_are_median_start_most_common_duration_and_carers(client):
    rows = [
        _rows("C01", [(0, 0, 20)], dur=30, need=1), _rows("C01", [(1, 0, 0)], dur=45, need=2),
        _rows("C01", [(2, 0, 25)], dur=45, need=1), _rows("C01", [(3, 0, 0)], dur=30, need=2)]
    v = _learn_rows(client, rows)["schedules"]["api-C01"]["visits"][0]
    assert v["start"] == "08:10" and v["duration_min"] == 30 and v["carers_needed"] == 2  # ties: the latest week


def test_slot_missing_in_one_of_three_weeks_is_weekly_and_fortnightly_needs_four_weeks(client):
    three = [_rows("C01", [(0, 1, 0)]), [], _rows("C01", [(2, 1, 0)])]
    three[1] = _rows("C02", [(1, 1, 0)])  # a week with other bookings only
    out = _learn_rows(client, three)
    assert out["schedules"]["api-C01"]["visits"][0]["repeat"] == "weekly"
    four = [_rows("C01", [(0, 1, 0)]), _rows("C02", [(1, 1, 0)]), _rows("C01", [(2, 1, 0)]), _rows("C02", [(3, 1, 0)])]
    v = _learn_rows(client, four)["schedules"]["api-C01"]["visits"][0]
    assert v["repeat"] == "fortnightly" and v["fortnight_anchor"] == "2026-10-26"


def test_irregular_slots_are_counted_and_listed_with_plain_text(client):
    wk = [_rows("C01", [(0, 0, 0), (0, 3, 0)]) + _rows("C04", [(0, 0, 0)]), _rows("C01", [(1, 0, 0)]) + _rows("C04", [(1, 0, 0)]),
          _rows("C01", [(2, 0, 0)]) + _rows("C04", [(2, 0, 0)]), _rows("C01", [(3, 0, 0)]) + _rows("C04", [(3, 0, 0)])]
    out = _learn_rows(client, wk)
    assert out["counts"]["irregular"] == 1 and out["counts"]["one_offs"] == 1  # the Thursday visit, once in four weeks
    assert out["one_offs"][0]["date"] == "2026-10-29"
    assert "fewer than half of the weeks" in out["one_offs"][0]["detail"]
    assert out["schedules"]["api-C01"]["visits"][0]["days"] == ["mon"]


def test_slot_that_moves_more_than_thirty_minutes_is_flagged_changed_in_period(client, logs):
    wk = [_rows("C01", [(0, 0, 0)]), _rows("C01", [(1, 0, 0)]), _rows("C01", [(2, 0, 90)]), _rows("C01", [(3, 0, 90)])]
    out = _learn_rows(client, wk)
    f = [x for x in out["flags"] if x["kind"] == "changed_in_period"]
    assert len(f) == 1 and "08:00 to 09:30" in f[0]["detail"] and f[0]["client_ref"] == "CL-001"
    assert {k: f[0][k] for k in ("day", "booking_type", "change", "from_start", "to_start", "week")} == {
        "day": "mon", "booking_type": "Morning Visit", "change": "moved",
        "from_start": "08:00", "to_start": "09:30", "week": "2026-11-09"}
    assert out["counts"]["changed_in_period"] == 1
    v = out["schedules"]["api-C01"]["visits"]
    assert [x["start"] for x in v] == ["09:30"] and v[0]["repeat"] == "weekly"  # only the later time is kept
    assert out["one_offs"] == [] and out["counts"]["irregular"] == 0  # the old time is not listed as irregular
    # a later slot in 2 weeks of 3 (weeks 2 and 3 at 09:30) replaces the earlier one
    wk2 = [_rows("C01", [(0, 0, 0)]), _rows("C01", [(1, 0, 90)]), _rows("C01", [(2, 0, 90)])]
    v2 = _learn_rows(client, wk2)["schedules"]["api-C01"]["visits"]
    assert [x["start"] for x in v2] == ["09:30"] and v2[0]["repeat"] == "weekly"


def test_a_single_later_week_at_a_new_time_is_a_one_off_not_a_replacement(client):
    wk = [_rows("C01", [(0, 0, 0)]), _rows("C01", [(1, 0, 0)]), _rows("C01", [(2, 0, 0)]), _rows("C01", [(3, 0, 90)])]
    out = _learn_rows(client, wk)
    v = out["schedules"]["api-C01"]["visits"]
    assert [x["start"] for x in v] == ["08:00"] and v[0]["repeat"] == "weekly"  # the earlier slot stays
    assert [(o["date"], o["start"]) for o in out["one_offs"]] == [("2026-11-16", "09:30")]
    assert out["counts"]["irregular"] == 1
    assert out["schedules"]["api-C01"]["observed_start_times"] == [
        {"day": "mon", "booking_type": "Morning Visit", "start": "08:00",
         "weeks": ["2026-10-26", "2026-11-02", "2026-11-09"]},
        {"day": "mon", "booking_type": "Morning Visit", "start": "09:30", "weeks": ["2026-11-16"]}]
    f = [x for x in out["flags"] if x["kind"] == "changed_in_period"]
    assert len(f) == 1 and f[0]["detail"] == (
        "Monday Morning Visit: at 09:30 instead of the usual 08:00 in the week of 16/11 – "
        "a one-off or a new time? Check their visits")
    assert (f[0]["day"], f[0]["change"], f[0]["from_start"], f[0]["to_start"], f[0]["week"]) == (
        "mon", "one_week", "08:00", "09:30", "2026-11-16")


def test_observed_times_keep_exact_minutes_and_merge_history():
    from loidis_service.schedules import learn as learn_schedule

    first = learn_schedule([fake_data.rows_csv(_rows("C01", [(0, 0, 1)])).encode()], None, None)
    settings = SettingsFile.from_dict({"version": 2, "client_schedules": first["schedules"]})
    second = learn_schedule([fake_data.rows_csv(_rows("C01", [(1, 0, 90)])).encode()], None, settings)
    sc = second["schedules"]["api-C01"]
    assert [v["start"] for v in sc["visits"]] == ["09:30"]
    assert sc["observed_start_times"] == [
        {"day": "mon", "booking_type": "Morning Visit", "start": "08:01", "weeks": ["2026-10-26"]},
        {"day": "mon", "booking_type": "Morning Visit", "start": "09:30", "weeks": ["2026-11-02"]}]
    loaded = SettingsFile.from_dict({"version": 2, "client_schedules": second["schedules"]})
    assert loaded.client_schedules["api-C01"].to_dict()["observed_start_times"] == sc["observed_start_times"]


def test_weekly_visit_with_same_parity_retimings_does_not_gain_fortnightly_visit():
    from loidis_service.schedules import learn as learn_schedule

    monday = date(2026, 8, 31)
    starts = [555, 555, 615, 555, 590, 555, 555, 555, 555]
    rows = [{"client": "C01", "date": monday + timedelta(weeks=i, days=2), "start": start,
             "duration": 30, "type": "Morning Visit", "need": 1, "cancelled": False}
            for i, start in enumerate(starts)]
    out = learn_schedule([fake_data.rows_csv(rows).encode()], None, None)
    schedule = out["schedules"]["api-C01"]
    assert [(v["start"], v["repeat"]) for v in schedule["visits"]] == [("09:15", "weekly")]
    assert out["counts"]["fortnightly"] == 0
    assert all("time variation" in o["detail"] for o in out["one_offs"])
    assert [(o["start"], o["date"]) for o in out["one_offs"]] == [
        ("10:15", "2026-09-16"), ("09:50", "2026-09-30")]
    assert schedule["observed_start_times"] == [
        {"day": "wed", "booking_type": "Morning Visit", "start": start,
         "weeks": [(monday + timedelta(weeks=i)).isoformat() for i, value in enumerate(starts)
                   if value == minutes]}
        for start, minutes in [("09:15", 555), ("09:50", 590), ("10:15", 615)]]


@pytest.mark.parametrize("weekly_weeks", [[], [0, 1, 2, 3, 4, 5, 6, 7]])
def test_fortnightly_visit_survives_without_weekly_baseline_or_with_one_shared_date(weekly_weeks):
    from loidis_service.schedules import learn as learn_schedule

    monday = date(2026, 8, 31)
    # Weeks 6 and 8 (inside the last four weeks) establish the alternate time. The weekly visit shares only
    # week 6, which is sufficient evidence of a genuinely additional visit.
    rows = [{"client": "C01", "date": monday + timedelta(weeks=i, days=2), "start": start,
             "duration": 30, "type": "Morning Visit", "need": 1, "cancelled": False}
            for start, indices in [(555, weekly_weeks), (615, [6, 8])] for i in indices]
    # Supply the whole observed window even when this client is only fortnightly.
    rows += [{"client": "C02", "date": monday + timedelta(weeks=i), "start": 480,
              "duration": 30, "type": "Morning Visit", "need": 1, "cancelled": False}
             for i in range(9)]
    out = learn_schedule([fake_data.rows_csv(rows).encode()], None, None)
    visits = out["schedules"]["api-C01"]["visits"]
    assert ("10:15", "fortnightly") in [(v["start"], v["repeat"]) for v in visits]
    assert len(visits) == (2 if weekly_weeks else 1)


def test_true_alternating_times_without_weekly_baseline_are_both_fortnightly():
    from loidis_service.schedules import learn as learn_schedule

    rows = [{"client": "C01", "date": date(2026, 8, 31) + timedelta(weeks=i, days=2),
             "start": 555 if i % 2 else 615, "duration": 30, "type": "Morning Visit",
             "need": 1, "cancelled": False} for i in range(8)]
    out = learn_schedule([fake_data.rows_csv(rows).encode()], None, None)
    assert [(v["start"], v["repeat"]) for v in out["schedules"]["api-C01"]["visits"]] == [
        ("09:15", "fortnightly"), ("10:15", "fortnightly")]


@pytest.mark.parametrize("evening_weeks, extra_weekly, expected", [
    ([7, 8, 11], False, ["19:30"]),
    ([8, 11], False, ["19:30"]),  # equal support: the most recently seen time wins
    ([7, 11], False, ["18:30"]),  # shortened-window weekly also suppresses a parity-only retiming
    ([7, 8, 11], True, ["18:30", "19:30"]),
])
def test_overlapping_weekly_retimings_choose_supported_time_and_keep_extra_visit(
        evening_weeks, extra_weekly, expected):
    from loidis_service.schedules import learn as learn_schedule

    monday = date(2026, 8, 31)
    patterns = [(840, [0, 1, 3, 4, 5, 6]), (615, [2]),
                (1170, evening_weeks), (1110, [7, 9, 10] if extra_weekly else [9, 10])]
    rows = [{"client": "C01", "date": monday + timedelta(weeks=i, days=2),
             "start": start, "duration": 30, "type": "Morning Visit", "need": 1, "cancelled": False}
            for start, indices in patterns for i in indices]
    rows += [{"client": "C02", "date": monday + timedelta(weeks=i), "start": 480,
              "duration": 30, "type": "Morning Visit", "need": 1, "cancelled": False}
             for i in range(12)]
    out = learn_schedule([fake_data.rows_csv(rows).encode()], None, None)
    schedule = out["schedules"]["api-C01"]
    assert [(v["start"], v["repeat"]) for v in schedule["visits"]] == [
        (start, "weekly") for start in expected]
    assert [h["start"] for h in schedule["observed_start_times"]] == ["10:15", "14:00", "18:30", "19:30"]
    assert sum(len(h["weeks"]) for h in schedule["observed_start_times"]) == sum(
        len(indices) for _, indices in patterns)
    displaced = "19:30" if expected == ["18:30"] else "18:30"
    variations = [o for o in out["one_offs"] if o["start"] == displaced]
    assert len(variations) == (0 if extra_weekly else 2)
    assert all("time variation" in o["detail"] for o in variations)
    review_flags = [f for f in out["flags"] if "overlaps another weekly time" in f["detail"]]
    assert len(review_flags) == (0 if extra_weekly or displaced == "19:30" else 1)
    assert all(f["kind"] == "changed_in_period" and "18:30" in f["detail"] for f in review_flags)


@pytest.mark.parametrize("phased", [True, False])
def test_weekly_precedence_respects_retired_and_multiple_weekly_patterns(phased):
    from loidis_service.schedules import learn as learn_schedule

    patterns = [(555, [0, 1, 2, 3]), (615, [4, 6])] if phased else [
        (480, list(range(8))), (555, [0, 1, 3, 5, 6, 7]), (615, [2, 4])]
    rows = [{"client": "C01", "date": date(2026, 8, 31) + timedelta(weeks=i, days=2),
             "start": start, "duration": 30, "type": "Morning Visit", "need": 1, "cancelled": False}
            for start, indices in patterns for i in indices]
    rows += [{"client": "C02", "date": date(2026, 8, 31) + timedelta(weeks=i), "start": 480,
              "duration": 30, "type": "Morning Visit", "need": 1, "cancelled": False}
             for i in range(8)]
    out = learn_schedule([fake_data.rows_csv(rows).encode()], None, None)
    visits = [(v["start"], v["repeat"]) for v in out["schedules"]["api-C01"]["visits"]]
    assert visits == ([("10:15", "fortnightly")] if phased else [("08:00", "weekly"), ("09:15", "weekly")])


@pytest.mark.parametrize("offsets, selected", [([0, 0, 90, 90], "09:30"), ([0, 0, 0, 90], "08:00")])
def test_observed_times_retain_discarded_cluster_and_single_later(offsets, selected):
    from loidis_service.schedules import learn as learn_schedule

    files = [fake_data.rows_csv(_rows("C01", [(i, 0, offset)])).encode() for i, offset in enumerate(offsets)]
    out = learn_schedule(files, None, None)
    schedule = out["schedules"]["api-C01"]
    assert [v["start"] for v in schedule["visits"]] == [selected]
    history = schedule["observed_start_times"]
    assert [h["start"] for h in history] == ["08:00", "09:30"]
    assert sum(len(h["weeks"]) for h in history) == 4
    assert history[-1]["weeks"][-1] == "2026-11-16"


@pytest.mark.parametrize("history", [None, {}, [{"day": "mon", "booking_type": "Visit", "start": "25:00", "weeks": ["2026-10-26"]}],
                                     [{"day": "mon", "booking_type": "Visit", "start": "08:00", "weeks": ["2026-10-27"]}]])
def test_invalid_observed_times_are_rejected_without_values(history):
    with pytest.raises(ServiceError) as error:
        SettingsFile.from_dict({"version": 2, "client_schedules": {"synthetic": {"observed_start_times": history}}})
    assert error.value.status == 422
    assert "synthetic" not in error.value.message


def _shared_pair_csv(mode="shared"):
    rows = []
    for week in range(2):
        rows += _rows("C01", [(week, 0, 0)], start=1110 + week * 30, dur=60)
        rows += _rows("C02", [(week, 0, 0)], start=1170, dur=30)
    parsed = list(csv.DictReader(io.StringIO(fake_data.rows_csv(rows))))
    for i, row in enumerate(parsed):
        row["Carers"] = "Synthetic Worker" if i % 2 == 0 else "  SYNTHETIC   WORKER "
        row["AllocatedCarers"] = "1"
        if mode == "different" and i % 2:
            row["Carers"] = "Another Worker"
        if mode == "one_date" and i == 3:
            row["Carers"] = "Another Worker"
        if mode == "cancelled" and i == 3:
            row["IsCancelled"] = "Yes"
        if mode == "touching" and i % 2:
            row["Start"], row["Finish"] = "19:45:00", "20:15:00"
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(parsed[0]))
    writer.writeheader()
    writer.writerows(parsed)
    return buffer.getvalue().encode()


def test_shared_carer_overlap_is_advisory_for_both_clients():
    from loidis_service.schedules import learn as learn_schedule

    source = _shared_pair_csv()
    out = learn_schedule([source, source], None, None)  # duplicate uploads are not extra evidence
    flags = [f for f in out["flags"] if f["kind"] == "shared_carer_overlap"]
    assert [(f["client_id"], f["related_client_id"]) for f in flags] == [
        ("api-C01", "api-C02"), ("api-C02", "api-C01")]
    assert [(f["day"], f["start"], f["duration_min"], f["related_start"], f["related_duration_min"], f["overlap_min"])
            for f in flags] == [("mon", "18:45", 60, "19:30", 30, 15), ("mon", "19:30", 30, "18:45", 60, 15)]
    assert all(f["booking_type"] for f in flags)
    assert flags[0]["related_booking_type"] == flags[1]["booking_type"]
    assert flags[1]["related_booking_type"] == flags[0]["booking_type"]
    assert all(f["shared_dates"] == 2 for f in flags)
    assert "Monday 18:45–19:45 and 19:30–20:00 overlap by 15 minutes" in flags[0]["detail"]
    assert "2 distinct dates" in flags[0]["detail"]
    assert "separate carers" in flags[0]["detail"]
    assert all("Worker" not in f["detail"] and "api-" not in f["detail"] for f in flags)
    assert out["counts"]["flags"] == 2
    assert all(len(s["visits"]) == 1 for s in out["schedules"].values())


@pytest.mark.parametrize("mode", ["different", "one_date", "cancelled", "touching"])
def test_shared_carer_overlap_requires_repeated_live_evidence_and_positive_overlap(mode):
    from loidis_service.schedules import learn as learn_schedule

    out = learn_schedule([_shared_pair_csv(mode)], None, None)
    assert not [f for f in out["flags"] if f["kind"] == "shared_carer_overlap"]


@pytest.mark.parametrize("change", ["separate_times", "opposite_parity", "same_times"])
def test_shared_carer_overlap_uses_preserved_confirmed_visits(change):
    from loidis_service.schedules import learn as learn_schedule

    source = _shared_pair_csv()
    learned = learn_schedule([source], None, None)
    saved = learned["schedules"]
    for cid, schedule in saved.items():
        schedule["confirmed"] = True
        if change == "opposite_parity":
            schedule["visits"][0].update(repeat="fortnightly", fortnight_anchor=(
                "2026-10-26" if cid == "api-C01" else "2026-11-02"))
    if change == "separate_times":
        saved["api-C02"]["visits"][0]["start"] = "20:00"
    out = learn_schedule([source], None, SettingsFile.from_dict({"version": 2, "client_schedules": saved}))
    assert len([f for f in out["flags"] if f["kind"] == "shared_carer_overlap"]) == (2 if change == "same_times" else 0)


def test_shared_carer_on_other_same_type_slot_does_not_supply_overlap_evidence():
    from loidis_service.schedules import learn as learn_schedule

    parsed = list(csv.DictReader(io.StringIO(_shared_pair_csv("different").decode())))
    extra = list(csv.DictReader(io.StringIO(fake_data.rows_csv(
        _rows("C02", [(0, 0, 0), (1, 0, 0)], start=900)).strip())))
    for row in extra:
        row["Carers"], row["AllocatedCarers"] = "Synthetic Worker", "1"
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(parsed[0]))
    writer.writeheader()
    writer.writerows(parsed + extra)
    out = learn_schedule([buffer.getvalue().encode()], None, None)
    assert len(out["schedules"]["api-C02"]["visits"]) == 2
    assert not [f for f in out["flags"] if f["kind"] == "shared_carer_overlap"]


def test_add_clash_distances_numbers_only_and_missing_location():
    from loidis_service.schedules import add_clash_distances

    def flag(cid, rid):
        return {"kind": "shared_carer_overlap", "client_id": cid, "related_client_id": rid}

    flags = [flag("a", "b"), flag("b", "a"), flag("a", "c"), {"kind": "changed", "client_id": "a"}]
    # made-up points about 200 m apart (0.0018 degrees of latitude)
    locs = {"a": (50.7100, -2.4400), "b": (50.7118, -2.4400)}
    assert add_clash_distances(flags, locs) == 2
    for f in flags[:2]:
        assert 0.1 <= f["distance_km"] <= 0.3
        assert 0 < f["travel_min_car"] <= 8
        assert f["travel_min_foot"] >= 2
        assert set(f) == {"kind", "client_id", "related_client_id", "distance_km", "travel_min_car", "travel_min_foot"}
    assert "distance_km" not in flags[2] and "travel_min_car" not in flags[2]
    assert "distance_km" not in flags[3]


def _slot(cid, weekday, carers_by_date):
    return {"client_id": cid, "weekday": weekday, "booking_type": "t", "start": 0, "duration": 30,
            "repeat": "weekly", "anchor": date(2026, 10, 5),
            "carers": {date(2026, 10, d): set(c) for d, c in carers_by_date.items()}}


def test_shared_carer_links_count_dates_per_pair_and_weekday():
    from loidis_service.schedules import shared_carer_links

    slots = [
        _slot("b", 1, {6: ["x"], 13: ["x"], 20: ["y"]}),
        _slot("a", 1, {6: ["x"], 13: ["x", "z"], 20: ["z"]}),
        _slot("a", 1, {27: ["x"]}),          # second slot same day: its date adds evidence
        _slot("c", 1, {6: ["x"]}),            # only one shared date with a
        _slot("a", 2, {7: ["x"], 14: ["x"]}),  # different weekday (wed) ...
        _slot("b", 2, {7: ["x"]}),            # ... only one shared date there
    ]
    links = shared_carer_links(slots)
    assert links == [{"client_id": "a", "related_client_id": "b", "day": "tue", "shared_dates": 2}]
    slots.append(_slot("b", 2, {14: ["x"]}))
    assert {(l["day"], l["client_id"], l["related_client_id"], l["shared_dates"]) for l in shared_carer_links(slots)} == {
        ("tue", "a", "b", 2), ("wed", "a", "b", 2)}


def test_learn_returns_carer_links_without_names():
    from loidis_service.schedules import learn as learn_schedule

    out = learn_schedule([_shared_pair_csv()], None, None)
    assert out["carer_links"] == [{"client_id": "api-C01", "related_client_id": "api-C02", "day": "mon", "shared_dates": 2}]


def test_add_clash_distances_fills_carer_links():
    from loidis_service.schedules import add_clash_distances

    links = [{"client_id": "a", "related_client_id": "b", "day": "tue", "shared_dates": 2},
             {"client_id": "a", "related_client_id": "c", "day": "tue", "shared_dates": 2}]
    locs = {"a": (50.7100, -2.4400), "b": (50.7118, -2.4400)}
    assert add_clash_distances(links, locs) == 1
    assert {"distance_km", "travel_min_car", "travel_min_foot"} <= set(links[0])
    assert "distance_km" not in links[1]


# --------------------------------------------------------------------------- carer weekdays (made-up names)
def _carer_rows(week_days, carers, cancelled=False, client="C01"):
    return [{**r, "carers": carers, "cancelled": cancelled} for r in _rows(client, week_days)]


def _cw_settings(**extra):
    return SettingsFile.from_dict({"version": 2, "carers": [
        {"id": "k1", "name": "Alex Madeup"}, {"id": "k2", "name": "Sam Pretend"},
        {"id": "k3", "name": "Pat Twin"}, {"id": "k4", "name": "Pat  twin"}], **extra})


def _cw(rows_by_week, settings):
    from loidis_service.schedules import learn as learn_schedule

    return learn_schedule([fake_data.rows_csv(r).encode() for r in rows_by_week], None, settings)


def test_carer_weekdays_count_distinct_weeks_and_hours():
    wk = [_carer_rows([(i, 0, 0), (i, 0, 120), (i, 2, 0)], ["Alex Madeup"]) for i in range(3)]
    wk[1] += _carer_rows([(1, 3, 0)], ["Alex Madeup"], cancelled=True)  # cancelled: ignored
    out = _cw(wk, _cw_settings())
    [e] = out["carer_weekdays"]
    assert e["carer_id"] == "k1" and e["weeks_supplied"] == 3 and e["weeks_worked"] == 3
    assert e["weekday_weeks"] == {"mon": 3, "wed": 3}  # two visits on one day count once
    assert e["avg_hours_per_week_worked"] == 1.5  # three 30-minute visits a week
    assert out["carer_weekdays_unmatched"] == 0


def test_carer_weekdays_partial_weeks_saved_match_and_unmatched_count():
    wk = [_carer_rows([(0, 1, 0)], ["Alex Madeup", "Sam Pretend", "Nobody Known", "Pat Twin"]),
          _carer_rows([(1, 4, 0)], ["Sam Pretend", "Other Stranger", "Nobody Known"]),
          _carer_rows([(2, 1, 0)], ["Sam Pretend"])]
    out = _cw(wk, _cw_settings(carer_name_matches=[{"booking_name": "Nobody Known", "carer_id": "k1"}]))
    by = {e["carer_id"]: e for e in out["carer_weekdays"]}
    assert by["k2"]["weekday_weeks"] == {"tue": 2, "fri": 1} and by["k2"]["weeks_worked"] == 3
    assert by["k1"]["weekday_weeks"] == {"tue": 1, "fri": 1} and by["k1"]["weeks_worked"] == 2  # saved match
    assert set(by) == {"k1", "k2"}
    # "Other Stranger" has no match; "Pat Twin" is ambiguous (two settings carers share the name)
    assert out["carer_weekdays_unmatched"] == 2


def test_carer_weekdays_empty_without_settings():
    out = _cw([_carer_rows([(0, 0, 0)], ["Alex Madeup"])], None)
    assert out["carer_weekdays"] == [] and out["carer_weekdays_unmatched"] == 0


def test_client_activity_lists_every_client_seen_with_ids_and_weeks_only(client):
    rows = [_rows("C01", [(0, 0, 0), (1, 0, 0), (2, 0, 0)]), _rows("C02", [(1, 2, 0)]), _rows("C02", [(2, 2, 0)])]
    rows = [rows[0][:1] + rows[1], rows[0][1:2] + rows[2], rows[0][2:]]
    out = _learn_rows(client, rows)
    act = {a["client_id"]: a for a in out["client_activity"]}
    w = [d.isoformat() for d in fake_data.SCHEDULE_WEEKS[:3]]
    assert set(act) == {"api-C01", "api-C02"}
    assert act["api-C01"] == {"client_id": "api-C01", "first_week": w[0], "last_week": w[2], "weeks_booked": 3}
    assert act["api-C02"]["first_week"] == w[1] and act["api-C02"]["weeks_booked"] == 2


def test_fortnightly_evidence_counts_weeks_seen_and_expected(client):
    start = fake_data.SCHEDULE_WEEKS[0]

    def row(cid, w):
        return {"client": cid, "date": start + timedelta(weeks=w, days=1), "start": 480, "duration": 30,
                "type": "Morning Visit", "need": 1, "cancelled": False}
    # C01 seen on weeks 0, 2, 6 but not 4: 3 of 4 expected; C02 is weekly
    wk = [fake_data.rows_csv([row("C02", i)] + ([row("C01", i)] if i in (0, 2, 6) else [])).encode()
          for i in range(7)]
    out = learn(client, files=wk, client_list=None).json()
    v = out["schedules"]["api-C01"]["visits"][0]
    assert v["repeat"] == "fortnightly"
    assert out["visit_evidence"]["api-C01"][v["id"]] == {"weeks_seen": 3, "weeks_expected": 4}
    assert "evidence" not in v
    assert "api-C02" not in out["visit_evidence"]


# --------------------------------------------------------------------------- recent weeks rule
def _wk_rows(cid, weeks, day=1, start=480, dur=30, need=1, typ="Morning Visit"):
    d0 = fake_data.SCHEDULE_WEEKS[0]
    return [{"client": cid, "date": d0 + timedelta(weeks=w, days=day), "start": start, "duration": dur,
             "type": typ, "need": need, "cancelled": False} for w in weeks]


def _learn_weeks(client, n_weeks, *row_sets):
    """One file per week; an anchor client C12 is booked every week so every week is covered."""
    rows = [r for rs in row_sets for r in rs] + _wk_rows("C12", range(n_weeks), day=0, start=600)
    files = []
    d0 = fake_data.SCHEDULE_WEEKS[0]
    for w in range(n_weeks):
        lo, hi = d0 + timedelta(weeks=w), d0 + timedelta(weeks=w + 1)
        files.append(fake_data.rows_csv([r for r in rows if lo <= r["date"] < hi]).encode())
    return learn(client, files=files, client_list=None).json()


def _visits(out, cid):
    return out["schedules"].get(cid, {}).get("visits", [])


def test_visit_started_three_weeks_ago_is_learned_as_recent(client):
    out = _learn_weeks(client, 10, _wk_rows("C01", [7, 8, 9]), _wk_rows("C02", range(10), day=2))
    v = _visits(out, "api-C01")
    assert len(v) == 1 and v[0]["days"] == ["tue"] and v[0]["repeat"] == "weekly"
    assert out["visit_rules"]["api-C01"][v[0]["id"]]["rule"] == "recent"
    assert out["visit_rules"]["api-C02"]["v1"]["rule"] == "long-run"
    assert out["counts"]["recent_only"] == 1 and out["notes"] == [] and len(out["recent_weeks"]) == 4


def test_two_of_last_four_and_under_half_overall_is_not_learned(client):
    out = _learn_weeks(client, 10, _wk_rows("C01", [6, 9]))
    assert _visits(out, "api-C01") == [] and out["counts"]["possibly_ended"] == 0


def test_long_run_visit_absent_from_last_four_weeks_is_possibly_ended(client):
    out = _learn_weeks(client, 10, _wk_rows("C01", range(0, 6)))
    assert _visits(out, "api-C01") == []
    pe = out["possibly_ended"]["api-C01"]["items"]
    assert pe == [{"day": "tue", "booking_type": "Morning Visit", "start": "08:00", "repeat": "weekly",
                   "last_seen_week": (fake_data.SCHEDULE_WEEKS[0] + timedelta(weeks=5)).isoformat(), "weeks_seen": 6}]
    assert out["counts"]["possibly_ended"] == 1


def test_carers_needed_changed_in_last_four_weeks_is_learned_from_recent(client):
    rows = _wk_rows("C01", range(0, 6), need=1) + _wk_rows("C01", range(6, 10), need=2)
    v = _visits(_learn_weeks(client, 10, rows), "api-C01")
    assert len(v) == 1 and v[0]["carers_needed"] == 2


def test_start_moved_recently_is_learned_at_the_recent_time(client):
    rows = _wk_rows("C01", range(0, 6), start=480) + _wk_rows("C01", range(6, 10), start=495)
    v = _visits(_learn_weeks(client, 10, rows), "api-C01")
    assert len(v) == 1 and v[0]["start"] == "08:15"


def test_fewer_than_four_weeks_uses_the_old_rule_and_says_so(client):
    out = _learn_weeks(client, 3, _wk_rows("C01", [0, 1, 2]), _wk_rows("C02", [2]))
    assert len(_visits(out, "api-C01")) == 1 and _visits(out, "api-C02") == []
    assert len(out["notes"]) == 1 and out["recent_weeks"] == [] and out["possibly_ended"] == {}


def test_fortnightly_is_still_detected_and_flagged_when_it_has_ended(client):
    live = _wk_rows("C01", [0, 2, 4, 6, 8])
    out = _learn_weeks(client, 10, live)
    v = _visits(out, "api-C01")
    assert len(v) == 1 and v[0]["repeat"] == "fortnightly"
    ended = _learn_weeks(client, 10, _wk_rows("C01", [0, 2, 4]))
    assert _visits(ended, "api-C01") == []
    assert ended["possibly_ended"]["api-C01"]["items"][0]["repeat"] == "fortnightly"


# --------------------------------------------------------------------------- varying time fallback
def _timed_rows(cid, week_starts, typ="Bed Visit", day=1):
    """week_starts: list of (week, start minute); one booking each."""
    rows = []
    for w, s in week_starts:
        rows += _wk_rows(cid, [w], day=day, start=s, typ=typ)
    return rows


def _varying_pattern():
    # 13 of 25 weeks; all four recent weeks (21-24); 19:15 x4, 19:45 x2, 20:00 x6, 20:30 x1
    ws = [(w, 1155) for w in (0, 3, 6, 9)] + [(w, 1200) for w in (1, 4, 7, 10, 13)]
    ws += [(21, 1185), (22, 1185), (23, 1200), (24, 1230)]
    return ws


def test_varying_booking_times_become_one_weekly_visit_and_are_flagged(client):
    out = _learn_weeks(client, 25, _timed_rows("C01", _varying_pattern()))
    v = _visits(out, "api-C01")
    assert len(v) == 1 and v[0]["days"] == ["tue"] and v[0]["repeat"] == "weekly"
    assert v[0]["booking_type"] == "Bed Visit"
    assert v[0]["start"] == "19:50"  # median of the recent starts 19:45, 19:45, 20:00, 20:30
    assert not [o for o in out["one_offs"] if o["client_id"] == "api-C01"]
    assert out["visit_rules"]["api-C01"][v[0]["id"]]["rule"] == "varying_time"
    flags = [f for f in out["flags"] if f["client_id"] == "api-C01" and f["change"] == "variation"]
    assert len(flags) == 1 and flags[0]["kind"] == "changed_in_period"
    assert flags[0]["from_start"] == "19:15" and flags[0]["to_start"] == "19:50" and flags[0]["week"] is None
    assert "19:15 to 20:30" in flags[0]["detail"] and "planned as one weekly visit at 19:50" in flags[0]["detail"]
    assert out["counts"]["weekly"] >= 1 and out["counts"]["possibly_ended"] == 0


def test_two_separate_visits_on_one_date_do_not_use_the_varying_time_fallback(client):
    # two lunch visits on the same day in several weeks, each only in 4 of 10 weeks (not recent)
    rows = _timed_rows("C01", [(w, 720) for w in (0, 1, 2, 3)] + [(w, 840) for w in (0, 1, 2, 3)], typ="Lunch Visit")
    out = _learn_weeks(client, 10, rows)
    assert _visits(out, "api-C01") == []
    assert len([o for o in out["one_offs"] if o["client_id"] == "api-C01"]) == 8
    assert not [f for f in out["flags"] if f.get("change") == "variation"]


def test_varying_times_with_too_few_weeks_even_combined_are_not_added(client):
    out = _learn_weeks(client, 25, _timed_rows("C01", [(10, 1155), (24, 1260)]))
    assert _visits(out, "api-C01") == []
    assert len([o for o in out["one_offs"] if o["client_id"] == "api-C01"]) == 2
    assert not [f for f in out["flags"] if f.get("change") == "variation"]


def test_a_day_with_a_qualifying_slot_is_unchanged_by_the_fallback(client):
    # 20:00 in 20 of 25 weeks (weekly); one stray 19:00 booking in a recent week
    ws = [(w, 1200) for w in range(5, 25)] + [(2, 1140)]
    out = _learn_weeks(client, 25, _timed_rows("C01", ws))
    v = _visits(out, "api-C01")
    assert len(v) == 1 and v[0]["start"] == "20:00" and v[0]["repeat"] == "weekly"
    assert out["visit_rules"]["api-C01"][v[0]["id"]]["rule"] == "long-run"
    assert not [f for f in out["flags"] if f.get("change") == "variation"]
    # the earlier stray time is treated as replaced by the later weekly one (existing behaviour): no one-off
    assert [o for o in out["one_offs"] if o["client_id"] == "api-C01"] == []
