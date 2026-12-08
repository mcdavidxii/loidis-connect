"""Export options: the pure filter on a result, and the query parameters on the CSV endpoints.
Made-up data only."""

import csv
import io

from loidis_service.result import (ExportFilter, allocation_csv, changes_csv, entry_csv, filter_result,
                                   notes_csv, parse_export_filter)


def visit(vid, client, day, assigned, current, start=540, preferred=540, need=1):
    return {"id": vid, "carers_needed": need, "booking_id": f"B{vid}", "client_id": client, "day": day, "preferred_start": preferred,
            "duration": 30, "booking_type": "Morning", "assigned": assigned, "current_assigned": current,
            "start": start if assigned else None, "unfilled_reason": None}


def made_up(mode="improve"):
    rep = lambda clients, carers, visits: {  # noqa: E731
        "week_start": "2026-11-16", "clients": [{"id": c, "ref": c, "display_name": f"Client {c}"} for c in clients],
        "carers": [{"id": k, "name": f"Carer {k}"} for k in carers], "visits": visits}
    return {
        "mode": mode, "arrival_tolerance_minutes": 5,
        "teams": {
            "North": rep(["c1", "c2"], ["k1", "k2"], [
                visit(1, "c1", 0, ["k1"], ["k1"]),                  # unchanged, Monday
                visit(2, "c1", 1, ["k2"], ["k1"]),                  # carer changes, Tuesday
                visit(3, "c2", 1, ["k1"], ["k1"], start=550),       # time changes, Tuesday
                visit(4, "c2", 2, [], []),                          # unallocated, Wednesday
            ]),
            "South": rep(["c3"], ["k3"], [visit(5, "c3", 0, ["k3"], ["k3"])]),
        },
        "changes": [
            {"booking_id": "B2", "date": "2026-11-17", "from_carers": ["Carer k1"], "to_carers": ["Carer k2"],
             "new_start": None, "forced_by_rules": False, "new_time_needed": False, "reason": "test"},
        ],
        "time_notes": [
            {"booking_id": "B3", "date": "2026-11-17", "carer": "Carer k1", "booked_start": "09:00",
             "new_start": "09:10", "kind": "time_note", "reason": "test"},
        ],
    }


def ids(res):
    return sorted(v["id"] for r in res["teams"].values() for v in r["visits"])


def test_no_filter_is_the_same_object():
    res = made_up()
    f = parse_export_filter(res)
    assert not f.active and filter_result(res, f) is res
    assert allocation_csv(filter_result(res, f)) == allocation_csv(res)


def test_each_filter():
    res = made_up()
    assert ids(filter_result(res, parse_export_filter(res, teams="South"))) == [5]
    assert ids(filter_result(res, parse_export_filter(res, clients="c1,c3"))) == [1, 2, 5]
    assert ids(filter_result(res, parse_export_filter(res, carers="k1"))) == [1, 3]
    assert ids(filter_result(res, parse_export_filter(res, days="tue,Wed"))) == [2, 3, 4]
    assert ids(filter_result(res, parse_export_filter(res, changes_only="1"))) == [2, 3]
    both = filter_result(res, parse_export_filter(res, teams="North", days="tue", carers="k2"))
    assert ids(both) == [2]


def test_carer_filter_falls_back_to_current_carer_for_unfilled_visits():
    res = made_up()
    res["teams"]["North"]["visits"][3]["current_assigned"] = ["k2"]
    assert ids(filter_result(res, parse_export_filter(res, carers="k2"))) == [2, 4]


def test_unknown_values_are_ignored():
    res = made_up()
    f = parse_export_filter(res, teams="Nowhere", clients="zzz", carers="", days="funday")
    assert not f.active
    f = parse_export_filter(res, teams="South,Nowhere", days="mon,xyz")
    assert f.teams == {"South"} and f.days == {0}


def test_changes_only_is_improve_mode_only():
    res = made_up("new")
    f = parse_export_filter(res, changes_only="1")
    assert f.changes_only is False and not f.active


def test_changes_and_notes_follow_the_kept_visits():
    res = made_up()
    only_c2 = filter_result(res, parse_export_filter(res, clients="c2"))
    assert only_c2["changes"] == [] and [n["booking_id"] for n in only_c2["time_notes"]] == ["B3"]
    assert len(list(csv.reader(io.StringIO(changes_csv(only_c2))))) == 1  # header only
    assert len(list(csv.reader(io.StringIO(notes_csv(only_c2))))) == 2
    assert ExportFilter().active is False


def test_filtered_csvs_hold_only_the_selection():
    res = made_up()
    sel = filter_result(res, parse_export_filter(res, clients="c1", days="mon"))
    rows = list(csv.reader(io.StringIO(entry_csv(sel, "client"))))
    assert len(rows) == 2 and rows[1][0] == "Client c1" and rows[1][1] == "Mon"
    rows = list(csv.reader(io.StringIO(entry_csv(sel, "carer"))))
    assert len(rows) == 2 and rows[1][0] == "Carer k1"
    assert len(list(csv.reader(io.StringIO(allocation_csv(sel))))) == 2


# --------------------------------------------------------------------------- unfilled double-ups
def _csv(text):
    return list(csv.reader(io.StringIO(text)))[1:]


def doubleup_result(assigned, need=2, reason=None):
    v = visit(9, "c1", 0, assigned, [], need=need)
    v["unfilled_reason"] = reason
    rep = {"week_start": "2026-11-16", "clients": [{"id": "c1", "ref": "c1", "display_name": "Client c1"}],
           "carers": [{"id": "k1", "name": "Carer k1"}, {"id": "k2", "name": "Carer k2"}], "visits": [v]}
    return {"mode": "improve", "arrival_tolerance_minutes": 5, "teams": {"North": rep}, "changes": [],
            "time_notes": []}


def test_unfilled_double_up_shows_two_unallocated_rows():
    res = doubleup_result([], reason="No one free")
    rows = _csv(allocation_csv(res))
    assert [r[2] for r in rows] == ["Unallocated", "Unallocated"]
    assert all(r[9] == "" and r[10] == "Needs 2 carers, 0 found. No one free" for r in rows)
    (row,) = _csv(entry_csv(res, "client"))
    assert row[9] == "No carer found; No carer found" and row[10] == "Needs 2 carers, 0 found"
    rows = _csv(entry_csv(res, "carer"))
    assert [r[0] for r in rows] == ["Unallocated", "Unallocated"]
    assert all(r[11] == "Needs 2 carers, 0 found" for r in rows)


def test_part_filled_double_up_shows_the_missing_carer():
    res = doubleup_result(["k1"])
    rows = _csv(allocation_csv(res))
    assert [r[2] for r in rows] == ["Unallocated", "Carer k1"] or [r[2] for r in rows] == ["Carer k1", "Unallocated"]
    found = next(r for r in rows if r[2] == "Carer k1")
    gap = next(r for r in rows if r[2] == "Unallocated")
    assert found[10] == "Was unallocated; needs 2 carers, 1 found"
    assert gap[9] == "Carer k1" and gap[10] == "Needs 2 carers, 1 found. No carer found"
    (row,) = _csv(entry_csv(res, "client"))
    assert row[9] == "Carer k1; No carer found" and "Needs 2 carers, 1 found" in row[10]
    assert sorted(r[0] for r in _csv(entry_csv(res, "carer"))) == ["Carer k1", "Unallocated"]


def test_single_carer_unfilled_visit_is_unchanged():
    res = doubleup_result([], need=1, reason="Nobody")
    (row,) = _csv(allocation_csv(res))
    assert row[2] == "Unallocated" and row[9] == "" and row[10] == "Nobody"
    (row,) = _csv(entry_csv(res, "client"))
    assert row[8] == "Unallocated" and row[9] == "No carer found" and row[10] == ""
    (row,) = _csv(entry_csv(res, "carer"))
    assert row[0] == "Unallocated" and row[10] == "No carer found" and row[11] == ""


# --------------------------------------------------------------------------- over HTTP
def rows_of(r):
    assert r.status_code == 200, r.text
    return list(csv.reader(io.StringIO(r.text.lstrip("﻿"))))


def test_endpoints_take_the_options(client, two_runs):
    run_id, body = two_runs["improve"]
    res = body["result"]
    base = f"/runs/{run_id}/export"
    full = rows_of(client.get(f"{base}/entry-by-client.csv"))
    team = next(iter(res["teams"]))
    one = rows_of(client.get(f"{base}/entry-by-client.csv", params={"teams": team}))
    assert 1 < len(one) < len(full)
    assert len(one) - 1 == len(res["teams"][team]["visits"])
    monday = rows_of(client.get(f"{base}/entry-by-carer.csv", params={"days": "mon"}))
    assert 1 < len(monday) < len(rows_of(client.get(f"{base}/entry-by-carer.csv")))
    assert {r[2] for r in monday[1:]} == {"Mon"}
    cid = res["teams"][team]["clients"][0]["id"]
    assert len(rows_of(client.get(f"{base}/allocation.csv", params={"clients": cid}))) >= 1
    only_changed = rows_of(client.get(f"{base}/entry-by-client.csv", params={"changes_only": "1"}))
    assert 1 < len(only_changed) < len(full) and all(r[10] in ("Change", "") or "Arrives" in r[10] or "Needs" in r[10] for r in only_changed[1:])
    # unknown values: today's output
    assert rows_of(client.get(f"{base}/changes.csv", params={"teams": "Nowhere"})) == rows_of(client.get(f"{base}/changes.csv"))
    assert len(rows_of(client.get(f"{base}/notes.csv", params={"days": "tue"}))) >= 1
