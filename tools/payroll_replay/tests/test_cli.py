import csv
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import NAMES, TOOL, booking

from payroll_replay import outputs
from payroll_replay.cli import main
from payroll_replay.util import InputError


def _args(period, out):
    a = ["replay", "--period", "2026-11", "--bookings"] + [str(p) for p in period.bookings] + \
        ["--out", str(out)]
    for k, p in period.paths.items():
        a += ["--" + k.replace("_", "-"), str(p)]
    return a


def test_refuses_outside_repo(period, tmp_path, capsys):
    period.add_bookings([booking("1", "25/10/2026", "Test Carer A")])
    rc = main(_args(period, tmp_path / "out"))
    assert rc == 2
    assert "outside the repository" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_refuses_inside_repo_not_ignored(period, capsys):
    period.add_bookings([booking("1", "25/10/2026", "Test Carer A")])
    bad = TOOL / "tests" / "not_ignored_out"
    try:
        assert main(_args(period, bad)) == 2
        assert "not git-ignored" in capsys.readouterr().err
        assert not bad.exists()
    finally:
        if bad.exists():
            bad.rmdir()


def test_no_override_flag_exists():
    with pytest.raises(SystemExit):
        main(["replay", "--period", "2026-11", "--out", "x", "--allow-outside-repo-for-tests"])


def test_writes_to_ignored_dir_and_console_has_no_names(period, out_dir, capsys):
    period.add_bookings([booking("1", "25/10/2026", "Test Carer A, Sample Person D", "02:00"),
                         booking("2", "26/10/2026", "Test Carer B", "01:00", btype="Sleeping Night")])
    period.put("leave", ["carer", "days", "reason"], [("Unknown Person X", "1", "x")])
    assert main(_args(period, out_dir)) == 0
    shown = capsys.readouterr().out
    low = shown.lower()
    for n in NAMES + ["Unknown Person X"]:
        assert n.lower() not in low
    for part in ("carer a", "sample person", "unknown person"):
        assert part not in low
    assert "Carers 3" in shown and "review items" in shown
    pay = list(csv.DictReader(open(out_dir / "pay_lines.csv")))
    assert {r["carer"] for r in pay} >= {"Test Carer A", "Sample Person D"}  # names live in files only
    assert (out_dir / "review_items.csv").exists()


def test_runs_as_module(period, out_dir):
    period.add_bookings([booking("1", "25/10/2026", "Test Carer A")])
    from conftest import write_snapshot
    snap = write_snapshot(period.tmp / "snap", [], [])
    r = subprocess.run([sys.executable, "-m", "payroll_replay"] + _args(period, out_dir) +
                       ["--no-routing", "--snapshot-dir", str(snap)],
                       cwd=str(TOOL), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "Test Carer" not in r.stdout


def test_hours_vs_baseline_written(period, out_dir):
    period.add_bookings([booking("1", "25/10/2026", "Test Carer A", "02:00")])
    period.put("baseline", ["carer", "booked_hours"], [("Test Carer A", "3")])
    assert main(_args(period, out_dir)) == 0
    rows = list(csv.DictReader(open(out_dir / "hours_vs_baseline.csv")))
    assert rows[0]["difference_hours"] == "1.00"
