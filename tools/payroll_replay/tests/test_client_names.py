"""Client labels remain local and resolve by exact IDs with synthetic records only."""

import json
from datetime import date

from conftest import write_snapshot
from payroll_replay.client_names import client_display_name, client_display_names
from payroll_replay.locations import Locations, load_snapshot
from payroll_replay.model import Booking


def booking(bid="visit-1", cid="client-1", name=""):
    return Booking(bid, date(2026, 10, 25), 60, "Home Visit", ["Test Carer A"],
                   False, ["dorchester"], "09:00:00", "synthetic.csv#2", cid, name)


def client(cid, first="Synthetic", last="Client", **extra):
    return dict(id=cid, relationships={"person": {"attributes": {
        "first_name": first, "last_name": last}}}, **extra)


def snapshot(tmp_path, rows):
    folder = write_snapshot(tmp_path / "snapshot", [], [])
    (folder / "clients.json").write_text(json.dumps(rows))
    return load_snapshot(folder)


def test_snapshot_labels_need_no_geocode_and_match_exact_ids(tmp_path, capsys):
    locs = snapshot(tmp_path, [client("client-1"), client("client-2", "Other", "Person")])
    rows = [booking(), booking("visit-2", "client-2"), booking("unknown", "client"), booking("missing", "")]
    labels = client_display_names(rows, locs)
    assert labels == {"visit-1": "Synthetic Client", "visit-2": "Other Person"}
    assert client_display_name("visit", rows, locs) is None
    assert "Synthetic Client" not in repr(locs)
    assert capsys.readouterr() == ("", "")


def test_booking_name_fallback_and_conservative_conflicts():
    rows = [booking(name="Synthetic Client"), booking("visit-2", "client-1"),
            booking("direct", "", "Direct Label"), booking("blank", "unknown")]
    assert client_display_names(rows) == {
        "visit-1": "Synthetic Client", "visit-2": "Synthetic Client", "direct": "Direct Label"}
    assert client_display_names(rows + [booking("conflict", "client-1", "Different Person")]) == {"direct": "Direct Label"}
    assert client_display_names([booking(), booking(cid="another-client", name="Other Person")]) == {}
    assert "Synthetic Client" not in repr(rows[0])


def test_name_format_equivalence_is_limited_to_case_whitespace_and_one_comma():
    locs = Locations(client_display_names={"client-1": "Synthetic Client"})
    assert client_display_names([booking(name=" Client,  Synthetic ")], locs) == {"visit-1": "Synthetic Client"}
    assert client_display_names([booking(name="synthetic   CLIENT")], locs) == {"visit-1": "Synthetic Client"}
    for ambiguous in ("S Client", "Client Synthetic", "Synthetic", "Client, Synthetic, Extra"):
        assert client_display_names([booking(name=ambiguous)], locs) == {}


def test_snapshot_duplicate_id_and_malformed_names_fail_closed(tmp_path):
    locs = snapshot(tmp_path, [client("client-1"), client("client-1", "Different", "Person"),
                               client(None), client("bad", first=["invalid"]),
                               {"id": "shape", "relationships": {"person": {"attributes": []}}}])
    assert "client-1" in locs.ambiguous_client_ids
    assert not locs.client_display_names
    assert client_display_names([booking(name="Synthetic Client")], locs) == {}


def test_snapshot_and_booking_disagreement_suppresses_label():
    locs = Locations(client_display_names={"client-1": "Synthetic Client"})
    assert client_display_names([booking(name="Other Person")], locs) == {}


def test_display_labels_do_not_enter_payroll_reports(period, tmp_path, capsys):
    from conftest import booking as booking_row
    from payroll_replay import outputs, plan
    from payroll_replay.memory_files import MemoryDirectory

    sentinel = "SyntheticConfidentialClientLabel"
    period.add_bookings([booking_row("visit-1", "25/10/2026", "Test Carer A", team="dorchester")])
    inp, res = period.run()
    inp.bookings[0].client_id = "client-1"
    inp.bookings[0].client_name = sentinel
    folder = write_snapshot(tmp_path / "snapshot", [], [])
    (folder / "clients.json").write_text(json.dumps([client("client-1", sentinel, "")]))
    calculated = plan.build_plan(inp, folder, None, {})
    assert client_display_names(inp.bookings, calculated.locs) == {"visit-1": sentinel}
    out = MemoryDirectory()
    outputs.write_replay(res, out, False)
    outputs.write_plan(res, calculated, inp, out)
    assert all(sentinel not in report.content for report in out.files.values())
    assert capsys.readouterr() == ("", "")
