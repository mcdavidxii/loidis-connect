"""Synthetic fixtures: invented names only."""

import csv
import shutil
import uuid
from pathlib import Path

import pytest

from payroll_replay import engine
from payroll_replay.cli import build_inputs

TOOL = Path(__file__).resolve().parent.parent
BOOKING_HEADER = ["BookingId", "Date", "Start", "Finish", "Duration", "BookingType", "Carers", "IsCancelled", "Team"]
NAMES = ["Test Carer A", "Test Carer B", "Test Carer C", "Sample Person D"]


def write_csv(path: Path, header, rows) -> Path:
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return path


def booking(bid, date, carers, dur="01:00", btype="Home Visit", cancelled="No", team="Test Team", start="09:00:00"):
    return [bid, date, start, "", dur, btype, carers, cancelled, team]


class Period:
    """Builds a period folder of files and runs the replay on it."""

    def __init__(self, tmp: Path, label="2026-11"):
        self.tmp, self.label, self.paths = tmp, label, {}
        self.bookings = []
        self.add_rates([("Test Carer A", "2026-01-01", "12"), ("Test Carer B", "2026-01-01", "13"),
                        ("Test Carer C", "2026-01-01", "11"), ("Sample Person D", "2026-01-01", "10")])

    def add_bookings(self, rows, name=None):
        path = self.tmp / (name or "bookings%d.csv" % (len(self.bookings) + 1))
        write_csv(path, BOOKING_HEADER, rows)
        self.bookings.append(path)
        return path

    def add_rates(self, rows):
        self.paths["rates"] = write_csv(self.tmp / "rates.csv", ["carer", "effective_from", "hourly_rate"], rows)

    def put(self, key, header, rows):
        self.paths[key] = write_csv(self.tmp / (key + ".csv"), header, rows)

    def settings(self, text):
        p = self.tmp / "settings.json"
        p.write_text(text)
        self.paths["settings"] = p

    def run(self, teams=()):
        paths = dict(self.paths)
        paths["bookings"] = self.bookings
        inp = build_inputs(self.label, paths, list(teams))
        return inp, engine.run(inp)


@pytest.fixture
def period(tmp_path):
    return Period(tmp_path)


@pytest.fixture
def out_dir():
    """A git-ignored scratch folder inside the tool (see tools/payroll_replay/.gitignore)."""
    d = TOOL / ".test_out" / uuid.uuid4().hex[:8]
    yield d
    shutil.rmtree(d, ignore_errors=True)


def lines(res, key, bucket):
    return [l for l in res.lines if l.key == key and l.bucket == bucket]


def hours(res, key, bucket):
    return sum(l.quantity for l in lines(res, key, bucket))


def items(res):
    return [i.item for i in res.issues]


@pytest.fixture(autouse=True)
def no_default_snapshot(monkeypatch):
    """Tests never read the real API snapshot or call OSRM unless they ask to."""
    from payroll_replay import cli
    monkeypatch.setattr(cli, "default_snapshot_dir", lambda: None)


# ---- synthetic API snapshot (made-up names and places only)
def write_snapshot(folder: Path, carers, clients) -> Path:
    """carers: [(api_id, first, last, preferred, (lat, lon) or None)]; clients: [(api_id, (lat, lon) or None)]."""
    import json
    folder.mkdir(parents=True, exist_ok=True)
    cs, addr = [], {}
    for cid, first, last, pref, home in carers:
        cs.append({"id": cid, "relationships": {"person": {"attributes": {
            "first_name": first, "last_name": last, "preferred_name": pref}}}})
        addr[cid] = [{"meta": {"geocoding": {"status": "success", "latitude": home[0], "longitude": home[1]}}}] if home else []
    cl = []
    for cid, pos in clients:
        geo = {"status": "success", "latitude": pos[0], "longitude": pos[1]} if pos else {"status": "failed"}
        cl.append({"id": cid, "relationships": {"preferred_address": {"meta": {"geocoding": geo}}}})
    (folder / "carers.json").write_text(json.dumps(cs))
    (folder / "carer_addresses.json").write_text(json.dumps(addr))
    (folder / "clients.json").write_text(json.dumps(cl))
    return folder


@pytest.fixture(autouse=True)
def _no_default_rates_file(monkeypatch):
    """Tests never pick up an office rates file from the repo; tests of that feature give their own path."""
    from payroll_replay import rates_source
    monkeypatch.setattr(rates_source, "default_rates_file", lambda root: None)
