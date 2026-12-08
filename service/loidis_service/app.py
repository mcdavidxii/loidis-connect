"""The HTTP API (docs/ENGINE_API.md). Errors are `{"error": "<plain message>"}`.

No request or response body is ever logged. Error messages carry counts, column names and
IDs only.
"""

from __future__ import annotations

import json
import logging
from datetime import date
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import config
from .bookings import monday_of, parse_bookings, require_valid
from .cll import fetch_api_data, fetch_client_locations
from .continuity import carer_shares_from_bookings, parse_continuity, parse_shares
from .draftcheck import parse_draft
from .errors import ServiceError
from .matching import match_carers
from .preflight import availability_preflight
from .quality import check_visit_times
from .result import allocation_csv, changes_csv, entry_csv, filter_result, notes_csv, parse_export_filter
from .run_access import RunGuard
from .runs import RunStore
from .schedules import _combine, add_clash_distances, learn, parse_client_list, scheduled_bookings
from .settings_file import SettingsFile
from .suggestions import suggestions_for
from .visit_times import learn_times, parse_report

log = logging.getLogger("loidis_service")


def _json(body, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


def _download(text: str, filename: str, media: str, bom: bool = False) -> Response:
    return Response(
        text.encode("utf-8-sig" if bom else "utf-8"),  # BOM (exports only) so Excel shows names and pound signs
        media_type=f"{media}; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
    )


async def _read_form(request: Request):
    try:
        return await request.form()
    except Exception:  # noqa: BLE001
        raise ServiceError("Expected a multipart form.", 400) from None


async def _file(form, name: str, required: bool = False) -> bytes | None:
    f = form.get(name)
    if f is None or isinstance(f, str):
        if required:
            raise ServiceError(f"The {name} file is required.", 400)
        return None
    data = await f.read()
    if len(data) > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise ServiceError(f"The {name} file is larger than {config.MAX_UPLOAD_MB:g} MB.", 413)
    if not data:
        if required:
            raise ServiceError(f"The {name} file is empty.", 400)
        return None
    return data


async def _files(form, name: str) -> list[bytes]:
    """Every uploaded file under one field name (a field may be repeated)."""
    out = []
    for f in form.getlist(name):
        if isinstance(f, str):
            continue
        data = await f.read()
        if len(data) > config.MAX_UPLOAD_MB * 1024 * 1024:
            raise ServiceError(f"A {name} file is larger than {config.MAX_UPLOAD_MB:g} MB.", 413)
        if data:
            out.append(data)
    return out


def create_app(store: RunStore | None = None, guard: RunGuard | None = None) -> FastAPI:
    guard = guard or RunGuard()
    holder = {"store": store}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if holder["store"] is None:
            holder["store"] = RunStore()
        log.info("engine service started fake_api=%s", config.fake_api())
        yield
        holder["store"].shutdown()  # type: ignore[union-attr]
        log.info("engine service stopped")

    app = FastAPI(title="Loidis Connect engine service", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    def runs() -> RunStore:
        return holder["store"]  # type: ignore[return-value]

    @app.middleware("http")
    async def _never_leak(request: Request, call_next):
        """Any unexpected error becomes a plain 500 here, so a traceback (whose text could
        quote data) never reaches the server log. Only the error class is logged."""
        try:
            return await call_next(request)
        except Exception as e:  # noqa: BLE001
            log.error("unexpected error %s", type(e).__name__)
            return _json({"error": "The service hit an unexpected error."}, 500)

    # ---- errors: plain messages, no echoed input ---------------------------------------
    @app.exception_handler(ServiceError)
    async def _service_error(_r: Request, e: ServiceError):
        return _json({"error": e.message}, e.status)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_r: Request, e: StarletteHTTPException):
        return _json({"error": "Not found." if e.status_code == 404 else "The request could not be handled."}, e.status_code)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_r: Request, _e: RequestValidationError):
        return _json({"error": "The request was not valid."}, 422)

    @app.exception_handler(Exception)
    async def _unexpected(_r: Request, e: Exception):
        log.error("unexpected error %s", type(e).__name__)
        return _json({"error": "The service hit an unexpected error."}, 500)

    # ---- endpoints ------------------------------------------------------------------------
    @app.get("/health")
    async def health():
        return _json({"ok": True, "mock": False, "fake_api": config.fake_api()})

    @app.post("/runs/preflight")
    async def runs_preflight(request: Request):
        user = guard.check(request, "read_personal")  # carer names and booked hours
        form = await _read_form(request)
        bookings = await _file(form, "bookings", required=True)
        settings = await _file(form, "settings", required=True)
        report = availability_preflight(bookings, SettingsFile.from_json(settings))
        guard.record(user, "view", None, ["carer_names", "booked_hours"],
                     {"carers": len(report["carers"]), "visits": report["summary"]["visits"]})
        return _json(report)

    @app.post("/runs", status_code=201)
    async def create_run(request: Request):
        user = guard.check(request, "run_engine")
        form = await _read_form(request)
        source = form.get("source") or "bookings"
        if source not in ("bookings", "schedules"):
            raise ServiceError("source must be 'bookings' or 'schedules'.", 400)
        schedules = source == "schedules"
        bookings = await _file(form, "bookings", required=not schedules)
        settings = await _file(form, "settings")
        continuity = await _file(form, "continuity")
        raw_shares = form.get("continuity_shares")
        continuity_shares = parse_shares(raw_shares if isinstance(raw_shares, str) else None)
        client_list = await _file(form, "client_list")
        draft = await _file(form, "draft")
        mode = form.get("mode") or ("new" if schedules else None)
        if mode not in ("new", "improve"):
            raise ServiceError("mode must be 'new' or 'improve'.", 400)
        week_start = None
        if schedules:
            if mode == "improve":
                raise ServiceError(
                    "Improve my rota needs the bookings that are already in CareLineLive. A draft from client "
                    "schedules can only make a new rota.", 422)
            if draft:
                raise ServiceError("A draft can only be checked against the real week's bookings, not made from schedules.", 422)
            try:
                week_start = date.fromisoformat(str(form.get("week_start") or ""))
            except ValueError:
                raise ServiceError("week_start must be a Monday, as YYYY-MM-DD.", 400) from None
            if week_start.weekday() != 0:
                raise ServiceError("week_start must be a Monday, as YYYY-MM-DD.", 400)
            if not settings:
                raise ServiceError("A draft from client schedules needs the settings file (it holds the schedules).", 422)
        elif draft:
            mode = "improve"  # the final check starts from the draft plan, so it is an improve run
        try:
            cost = int(float(form.get("change_cost_pence") or 1000))
        except (TypeError, ValueError):
            raise ServiceError("change_cost_pence must be a number.", 400) from None
        locks: dict[str, str] = {}
        raw_locks = form.get("locks")
        if isinstance(raw_locks, str) and raw_locks.strip():
            try:
                locks = json.loads(raw_locks)
                if not isinstance(locks, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in locks.items()):
                    raise ValueError
            except ValueError:
                raise ServiceError("locks must be a JSON object of booking ID to carer ID.", 400) from None
        # cheap checks now, so a bad file is a 4xx at once rather than a failed run later
        if bookings and not schedules:
            require_valid(bookings)
        parsed = SettingsFile.from_json(settings) if settings else None
        if continuity:
            parse_continuity(continuity)
        if draft:
            parse_draft(draft)
        if schedules:
            rows = parse_client_list(client_list) if client_list else []
            made, _ = scheduled_bookings(parsed, week_start, {r["ref"] for r in rows if r["suspended"]})
            if not made:
                raise ServiceError("No confirmed client schedule has a visit in that week.", 422)
        run = runs().create(
            {"bookings": bookings, "settings": settings, "continuity": continuity, "continuity_shares": continuity_shares, "mode": mode,
             "change_cost_pence": cost, "locks": locks, "source": source, "week_start": week_start,
             "client_list": client_list, "draft": draft}
        )
        guard.record(user, "create", run.id, ["bookings", "settings"],
                     {"files": sum(bool(x) for x in (bookings, settings, continuity, client_list, draft))})
        return _json({"run_id": run.id}, 201)

    @app.post("/schedules/learn")
    async def schedules_learn(request: Request):
        """Learn client schedules from one or more bookings CSVs (any number of weeks)."""
        user = guard.check(request, "read_personal")  # client schedules, carer shares, visit times
        form = await _read_form(request)
        files = await _files(form, "bookings")
        if not files:
            raise ServiceError("The bookings file is required.", 400)
        client_list = await _file(form, "client_list")
        settings_raw = await _file(form, "settings")
        settings = SettingsFile.from_json(settings_raw) if settings_raw else None
        result = learn(files, client_list, settings)
        shares, _unmatched = carer_shares_from_bookings(_combine(files), settings)
        result["continuity_shares"] = shares
        reports = await _files(form, "visit_times")
        if reports:
            parsed = []
            for n, data in enumerate(reports, 1):
                try:
                    parsed.append(parse_report(data))
                except ServiceError as e:
                    raise ServiceError(f"Visit times file {n}: {e.message}", e.status) from None
            try:
                locations = fetch_client_locations()  # read-only; best effort
            except Exception:  # noqa: BLE001
                locations = None
                log.info("client locations unavailable for visit times")
            result["learned_times"], result["visit_times_info"] = learn_times(parsed, _combine(files), locations)
            log.info("visit times learned fields=%s counts=%s", sorted(result["visit_times_info"]), result["visit_times_info"])
        clashes = [f for f in result.get("flags", []) if f.get("kind") == "shared_carer_overlap"]
        links = result.get("carer_links", [])
        if clashes or links:
            try:
                locations = fetch_client_locations()  # fetched once
                n = add_clash_distances(clashes, locations)
                m = add_clash_distances(links, locations)
                log.info("distances added to %d of %d clash flags and %d of %d carer links",
                         n, len(clashes), m, len(links))
            except Exception:  # best effort: the flags are still useful without distances
                log.info("clash distances unavailable")
        fields = ["client_ids", "schedules", "carer_shares"]
        live = _combine(files)
        counts = {"bookings": len(live), "clients": len({b.client_id for b in live})}
        if reports:
            fields.append("visit_times")
            counts["visit_times"] = result["visit_times_info"]["rows"]
        guard.record(user, "view", None, fields, counts)
        return _json(result)

    @app.post("/schedules/suggestions")
    async def schedules_suggestions(request: Request):
        """Suggested schedule changes from one real week's bookings. Nothing is applied or stored."""
        user = guard.check(request, "read_personal")  # booked times per client reference
        form = await _read_form(request)
        bookings = await _file(form, "bookings", required=True)
        settings = await _file(form, "settings", required=True)
        result = suggestions_for(bookings, SettingsFile.from_json(settings))
        guard.record(user, "view", None, ["client_ids", "booking_times"],
                     {"clients": result["counts"]["clients_with_suggestions"], "bookings": result["counts"]["bookings"]})
        return _json(result)

    @app.post("/quality/visit-times")
    async def quality_visit_times(request: Request):
        """Plan against actual from CareLineLive visit times reports. Counts and times only: no names."""
        user = guard.check(request, "read_personal")  # check-in times per visit
        form = await _read_form(request)
        reports = await _files(form, "visit_times")
        if not reports:
            raise ServiceError("The visit_times file is required.", 400)
        bookings = await _file(form, "bookings")
        result = check_visit_times(reports, bookings)
        guard.record(user, "view", None, ["visit_times", "check_in_times", "booked_times"],
                     {"reports": len(reports), "visits": result["counts"]["past"]})
        return _json(result)

    @app.post("/validate")
    async def validate(request: Request):
        """Counts and problems for a bookings file (not in the contract; handy for tests)."""
        form = await _read_form(request)
        data = await _file(form, "bookings", required=True)
        _rows, info = parse_bookings(data)
        return _json(info.to_dict())

    def get_run(run_id: str):
        run = runs().get(run_id)
        if run is None:
            raise ServiceError("Run not found (it may have been deleted).", 404)
        return run

    @app.get("/runs/{run_id}")
    async def run_state(request: Request, run_id: str):
        user = guard.check(request, "read_personal")
        state = get_run(run_id).state()
        if "result" in state:  # progress polls carry no personal data; the result does
            guard.record(user, "view", run_id, ["rota_result"], _result_counts(state["result"]))
        return _json(state)

    @app.delete("/runs/{run_id}")
    async def delete_run(request: Request, run_id: str):
        user = guard.check(request, "run_engine")
        if not runs().delete(run_id):
            raise ServiceError("Run not found (it may have been deleted).", 404)
        guard.record(user, "delete", run_id, [], {})
        return _json({"deleted": True})

    def _result_counts(result) -> dict[str, int]:
        return {"visits": int(result.get("comparison", {}).get("engine", {}).get("visits", 0)), "changes": len(result.get("changes", []))}

    def _export(request: Request, run_id: str, kind: str):
        """Role check, the run's finished result, and the audit entry for one export."""
        user = guard.check(request, "export_data")
        run = get_run(run_id)
        if run.result is None:
            raise ServiceError("No result yet.", 409)
        guard.record(user, "export", run_id, [kind], _result_counts(run.result))
        return run

    def _filtered(result, teams, clients, carers, days, changes_only):
        return filter_result(result, parse_export_filter(result, teams, clients, carers, days, changes_only))

    @app.get("/runs/{run_id}/export/allocation.csv")
    async def export_allocation(request: Request, run_id: str, teams: str = "", clients: str = "", carers: str = "", days: str = "", changes_only: str = ""):
        run = _export(request, run_id, "allocation_csv")
        return _download(allocation_csv(_filtered(run.result, teams, clients, carers, days, changes_only)), "allocation.csv", "text/csv", bom=True)

    @app.get("/runs/{run_id}/export/changes.csv")
    async def export_changes(request: Request, run_id: str, teams: str = "", clients: str = "", carers: str = "", days: str = "", changes_only: str = ""):
        run = _export(request, run_id, "changes_csv")
        return _download(changes_csv(_filtered(run.result, teams, clients, carers, days, changes_only)), "changes.csv", "text/csv", bom=True)

    @app.get("/runs/{run_id}/export/notes.csv")
    async def export_notes(request: Request, run_id: str, teams: str = "", clients: str = "", carers: str = "", days: str = "", changes_only: str = ""):
        run = _export(request, run_id, "notes_csv")
        return _download(notes_csv(_filtered(run.result, teams, clients, carers, days, changes_only)), "notes.csv", "text/csv", bom=True)

    @app.get("/runs/{run_id}/export/entry-by-{view}.csv")
    async def export_entry(request: Request, run_id: str, view: str, teams: str = "", clients: str = "", carers: str = "", days: str = "", changes_only: str = ""):
        if view not in ("client", "carer"):
            raise ServiceError("Not found.", 404)
        run = _export(request, run_id, f"entry_by_{view}_csv")
        return _download(entry_csv(_filtered(run.result, teams, clients, carers, days, changes_only), view), f"entry-by-{view}.csv", "text/csv", bom=True)

    @app.post("/sync")
    async def sync(request: Request):
        user = guard.check(request, "read_personal")  # carer names and client references from CareLineLive
        form = await _read_form(request)
        settings_raw = await _file(form, "settings")
        bookings_raw = await _file(form, "bookings")
        settings = SettingsFile.from_json(settings_raw) if settings_raw else None
        bookings = []
        if bookings_raw:
            rows, _info = parse_bookings(bookings_raw)
            bookings = [b for b in rows if not b.cancelled]
        api = fetch_api_data()
        api_carer_team = {c.id: c.teams for c in api.carers}

        ref_of: dict[str, str] = {}
        team_of: dict[str, str] = {}
        for b in bookings:
            ref_of.setdefault(b.client_id, b.client_ref)
            team_of.setdefault(b.client_id, b.team)
        clients_out = []
        for c in api.clients:
            sc = settings.client(c.id) if settings else None
            clients_out.append({
                "id": c.id,
                "ref": c.ref or ref_of.get(c.id) or (sc.ref if sc else "") or "",
                "team": c.team or team_of.get(c.id) or (sc.team if sc else "") or "",
            })
        client_label = {c["id"]: c["ref"] or c["id"] for c in clients_out}

        match_map: dict[str, str] = {}
        unmatched: list[str] = []
        if bookings:
            match_map, unmatched = match_carers({n for b in bookings for n in b.carer_names}, api, settings)
        teams_from_bookings: dict[str, list[str]] = {}
        for b in bookings:
            for n in b.carer_names:
                cid = match_map.get(n)
                if cid and b.team and b.team not in teams_from_bookings.setdefault(cid, []):
                    teams_from_bookings[cid].append(b.team)
        carers_out = []
        for c in api.carers:
            sc = settings.carer(c.id) if settings else None
            teams = (sc.teams if sc and sc.teams else None) or api_carer_team.get(c.id) or teams_from_bookings.get(c.id, [])
            carers_out.append({"id": c.id, "name": (sc.name if sc and sc.name else "") or c.display_name, "teams": list(teams),
                               "active": c.active})  # CareLineLive's own active flag, for carers new to the settings

        in_week = {b.client_id for b in bookings}
        no_address = [
            client_label[c.id] for c in api.clients if not c.geo_ok and (not bookings or c.id in in_week)
        ]
        result = {
            "counts": {
                "carers": len(api.carers), "clients": len(api.clients),
                "addresses": sum(1 for c in api.clients if c.geo_ok), "leave": len(api.leaves),
            },
            "carers": carers_out,
            "clients": clients_out,
            "missing": {
                "addresses": no_address,
                "carers_not_in_settings": [c.id for c in api.carers if c.active and not (settings and settings.carer(c.id))],
                "clients_not_in_settings": [
                    client_label[c.id] for c in api.clients if not (settings and settings.client(c.id))
                    and (not bookings or c.id in in_week)
                ],
                "unmatched_booking_carers": unmatched,
            },
        }
        log.info("sync carers=%d clients=%d unmatched=%d", len(api.carers), len(api.clients), len(unmatched))
        guard.record(user, "view", None, ["carer_names", "client_references", "carer_teams"],
                     {"carers": len(api.carers), "clients": len(api.clients)})
        return _json(result)

    @app.get("/sample/bookings.csv")
    async def sample_bookings():
        from . import fake_data

        return _download(fake_data.bookings_csv(), "sample-bookings.csv", "text/csv")

    @app.get("/sample/settings.json")
    async def sample_settings():
        from . import fake_data

        # without the nickname match, so the name-matching step has something to confirm
        return _download(json.dumps(fake_data.settings_dict(all_matches=False), indent=2), "sample-settings.json", "application/json")

    @app.get("/sample/learn-bookings-{n}.csv")
    async def sample_learn_bookings(n: int):
        """Made-up past weeks (1-4) for the Schedules step's "Use sample files"."""
        from . import fake_data

        if not 1 <= n <= len(fake_data.SCHEDULE_WEEKS):
            raise HTTPException(status_code=404, detail="No such sample week.")
        return _download(fake_data.schedule_week_csv(n - 1), f"sample-bookings-week-{n}.csv", "text/csv")

    @app.get("/sample/client-list.csv")
    async def sample_client_list():
        from . import fake_data

        return _download(fake_data.client_list_csv(), "sample-client-list.csv", "text/csv")

    return app


app = create_app()
