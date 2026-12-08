"""Role check and audit entries on the run endpoints. Made-up data only; no engine run."""
import json
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from loidis_service.access import User
from loidis_service.app import create_app
from loidis_service.run_access import RunGuard
from loidis_service.runs import Run, RunStore

USERS = {
    "coordinator": User(uuid.uuid4(), "coordinator"),
    "admin": User(uuid.uuid4(), "admin"),
}


def authenticate(request):
    return USERS.get(request.headers.get("x-test-role", ""))


@pytest.fixture()
def env():
    entries: list[dict] = []
    store = RunStore()
    run = Run(id="run1", created=time.time(), status="done", result={
        "comparison": {"engine": {"visits": 12}}, "changes": [{"booking_id": "B1"}], "teams": {}, "mode": "new",
        "arrival_tolerance_minutes": 0, "time_notes": []})
    store._runs[run.id] = run
    with TestClient(create_app(store, RunGuard(authenticate, entries.append))) as c:
        yield c, entries
    store.shutdown()


def as_role(role):
    return {"x-test-role": role}


def test_no_authenticator_keeps_the_service_open(files):
    entries: list[dict] = []
    with TestClient(create_app(RunStore(), RunGuard(sink=entries.append))) as c:
        r = c.post("/runs/preflight", files={"bookings": ("b.csv", files["bookings"]), "settings": ("s.json", files["settings"])})
        assert r.status_code == 200
    assert entries[0]["user_id"] is None and entries[0]["action"] == "view"


def test_forbidden_without_a_signed_in_user_or_role(env, files):
    c, entries = env
    upload = {"bookings": ("b.csv", files["bookings"]), "settings": ("s.json", files["settings"])}
    assert c.post("/runs/preflight", files=upload).status_code == 401
    assert c.get("/runs/run1").status_code == 401
    assert c.get("/runs/run1/export/allocation.csv").status_code == 401
    for method, path in (("post", "/runs/preflight"), ("get", "/runs/run1"), ("get", "/runs/run1/export/changes.csv"),
                         ("delete", "/runs/run1")):
        kwargs = {"files": upload} if path.endswith("preflight") else {}
        r = getattr(c, method)(path, headers=as_role("admin"), **kwargs)  # admin has no personal-data access
        assert r.status_code == 403, path
    assert c.post("/runs", headers=as_role("admin")).status_code == 403
    assert entries == []


def test_allowed_with_role_and_audited_with_ids_and_counts_only(env, files):
    c, entries = env
    h = as_role("coordinator")
    upload = {"bookings": ("b.csv", files["bookings"]), "settings": ("s.json", files["settings"])}
    report = c.post("/runs/preflight", headers=h, files=upload)
    assert report.status_code == 200
    assert c.get("/runs/run1", headers=h).status_code == 200
    assert c.get("/runs/run1/export/allocation.csv", headers=h).status_code == 200
    assert [(e["action"], e["entity"], e["entity_id"]) for e in entries] == [
        ("view", "run", None), ("view", "run", "run1"), ("export", "run", "run1")]
    assert all(e["user_id"] == USERS["coordinator"].id for e in entries)
    assert entries[1]["counts"] == {"visits": 12, "changes": 1}
    assert entries[2]["fields"] == ["allocation_csv"]
    # no carer names or booking text in any entry
    blob = json.dumps(entries, default=str)
    for carer in report.json()["carers"]:
        assert carer["name"] not in blob


def test_learn_sync_and_quality_need_a_role_and_are_audited_without_names(env, files):
    from test_quality import NAMES, sample, xlsx

    c, entries = env
    h = as_role("coordinator")
    visit_times = xlsx(sample())

    def learn(headers=None):
        return c.post("/schedules/learn", headers=headers or {}, files=[
            ("bookings", ("b.csv", files["bookings"])), ("visit_times", ("v.xlsx", visit_times))])

    def quality(headers=None):
        return c.post("/quality/visit-times", headers=headers or {}, files=[("visit_times", ("v.xlsx", visit_times))])

    def sync(headers=None):
        return c.post("/sync", headers=headers or {}, files={"settings": ("s.json", files["settings"])})

    calls = {"learn": learn, "quality": quality, "sync": sync}
    for name, call in calls.items():
        assert call().status_code == 401, name
        assert call(as_role("admin")).status_code == 403, name  # admin has no personal-data access
    assert entries == []

    got = {name: call(h) for name, call in calls.items()}
    assert all(r.status_code == 200 for r in got.values()), {n: r.text[:200] for n, r in got.items()}
    assert [(e["action"], e["entity"], e["entity_id"]) for e in entries] == [("view", "run", None)] * 3
    assert all(e["user_id"] == USERS["coordinator"].id for e in entries)
    learned = entries[0]
    assert learned["counts"]["bookings"] > 0 and learned["counts"]["clients"] > 0
    assert learned["counts"]["visit_times"] == got["learn"].json()["visit_times_info"]["rows"]
    assert "visit_times" in learned["fields"]
    blob = json.dumps(entries, default=str)
    for n in NAMES:
        for word in n.replace(",", "").split():
            assert word not in blob
    for carer in got["sync"].json()["carers"]:
        assert carer["name"] not in blob
