"""hivepress · 蜂场摇蜜封桶定级台入口。"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend import (
    cold_flow,
    colony_flow,
    drum_flow,
    extract_flow,
    grade_flow,
    humid_stub,
    identity,
    mutex,
    nectar_rules,
    optics_stub,
    policy,
    store,
)

ROOT = Path(__file__).resolve().parent
FRONTEND = ROOT / "frontend"

app = FastAPI(title="hivepress", version="1.0.0")
_CONN = None


def db():
    global _CONN
    if _CONN is None:
        _CONN = store.bootstrap()
        identity.ensure_demo_staff(_CONN)
        optics_stub.ensure(_CONN)
        humid_stub.ensure(_CONN)
        _CONN.commit()
    return _CONN


@app.on_event("startup")
def _startup():
    db()


def actor_from(authorization: str | None, *, write: bool = False) -> dict:
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
    try:
        return identity.require(token, write=write)
    except PermissionError as e:
        raise HTTPException(status_code=401, detail=str(e)) from e


def map_err(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, policy.PolicyError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, HTTPException):
        return exc
    return HTTPException(status_code=500, detail=str(exc))


# ---------- auth / meta ----------
class LoginBody(BaseModel):
    login_name: str
    password: str


@app.post("/api/login")
def api_login(body: LoginBody):
    try:
        return identity.login(db(), body.login_name, body.password)
    except PermissionError as e:
        raise HTTPException(status_code=401, detail=str(e)) from e


@app.get("/api/me")
def api_me(authorization: str | None = Header(default=None)):
    return actor_from(authorization)


@app.get("/api/meta")
def api_meta():
    return {
        "product": "hivepress",
        "domain": "其它垂类",
        "sub": "蜂业·摇蜜封桶定级",
        "blurb": policy.DOMAIN_BLURB,
        "handbook": policy.handbook_blocks(),
        "floral_bands": [
            {
                "code": b.code,
                "name": b.name,
                "moisture_cap": b.moisture_cap,
                "brix_floor": b.brix_floor,
                "note": b.note,
            }
            for b in nectar_rules.FLORAL_BANDS
        ],
        "yard_zones": list(nectar_rules.YARD_ZONES),
    }


class GradeExplainBody(BaseModel):
    moisture_pct: float
    brix: float


@app.post("/api/grade/explain")
def api_grade_explain(body: GradeExplainBody, authorization: str | None = Header(default=None)):
    actor_from(authorization)
    return nectar_rules.explain_grade(body.moisture_pct, body.brix)


@app.get("/api/dashboard")
def api_dashboard(authorization: str | None = Header(default=None)):
    actor_from(authorization)
    conn = db()
    return {
        "yard": colony_flow.yard_board(conn),
        "sessions": extract_flow.session_board(conn),
        "drums": drum_flow.drum_board(conn),
        "grades": grade_flow.grade_board(conn),
        "cold": cold_flow.cold_board(conn),
        "optics": optics_stub.get_state(conn),
        "humid": humid_stub.get_state(conn),
    }


@app.get("/api/journal")
def api_journal(
    authorization: str | None = Header(default=None),
    limit: int = Query(60, ge=1, le=200),
):
    actor_from(authorization)
    return store.fetchall(
        db(),
        "SELECT * FROM event_journal ORDER BY id DESC LIMIT ?",
        (limit,),
    )


# ---------- colonies ----------
class ColonyBody(BaseModel):
    hive_code: str
    queen_year: int
    strength_score: float
    yard_zone: str = ""
    note: str = ""


class StrengthBody(BaseModel):
    strength_score: float


class SuperBody(BaseModel):
    colony_id: int
    super_code: str
    frame_count: int
    nectar_est_kg: float


@app.get("/api/colonies")
def api_colonies(authorization: str | None = Header(default=None)):
    actor_from(authorization)
    return colony_flow.list_colonies(db())


@app.post("/api/colonies")
def api_create_colony(body: ColonyBody, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    try:
        return colony_flow.create_colony(
            db(),
            hive_code=body.hive_code,
            queen_year=body.queen_year,
            strength_score=body.strength_score,
            yard_zone=body.yard_zone,
            note=body.note,
            actor=user["login_name"],
        )
    except Exception as e:
        raise map_err(e) from e


@app.post("/api/colonies/{colony_id}/lock")
def api_lock_colony(colony_id: int, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    try:
        return colony_flow.lock_colony(db(), colony_id, user["login_name"])
    except Exception as e:
        raise map_err(e) from e


@app.patch("/api/colonies/{colony_id}/strength")
def api_patch_strength(
    colony_id: int, body: StrengthBody, authorization: str | None = Header(default=None)
):
    user = actor_from(authorization, write=True)
    try:
        return colony_flow.patch_strength(
            db(), colony_id, body.strength_score, user["login_name"]
        )
    except Exception as e:
        raise map_err(e) from e


@app.get("/api/supers")
def api_supers(
    authorization: str | None = Header(default=None),
    colony_id: int | None = None,
):
    actor_from(authorization)
    return colony_flow.list_supers(db(), colony_id)


@app.post("/api/supers")
def api_add_super(body: SuperBody, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    try:
        return colony_flow.add_super(
            db(),
            colony_id=body.colony_id,
            super_code=body.super_code,
            frame_count=body.frame_count,
            nectar_est_kg=body.nectar_est_kg,
            actor=user["login_name"],
        )
    except Exception as e:
        raise map_err(e) from e


# ---------- extract ----------
class SessionBody(BaseModel):
    session_code: str
    colony_id: int
    super_ids: list[int] = Field(default_factory=list)
    note: str = ""


@app.get("/api/sessions")
def api_sessions(authorization: str | None = Header(default=None)):
    actor_from(authorization)
    return extract_flow.list_sessions(db())


@app.get("/api/sessions/{session_id}")
def api_session(session_id: int, authorization: str | None = Header(default=None)):
    actor_from(authorization)
    row = extract_flow.get_session(db(), session_id)
    if not row:
        raise HTTPException(status_code=404, detail="场次不存在")
    row = dict(row)
    row["links"] = extract_flow.session_links(db(), session_id)
    return row


@app.post("/api/sessions")
def api_open_session(body: SessionBody, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    try:
        return extract_flow.open_session(
            db(),
            session_code=body.session_code,
            colony_id=body.colony_id,
            super_ids=body.super_ids,
            note=body.note,
            actor=user["login_name"],
        )
    except Exception as e:
        raise map_err(e) from e


@app.post("/api/sessions/{session_id}/close")
def api_close_session(session_id: int, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    try:
        return extract_flow.close_session(db(), session_id, user["login_name"])
    except Exception as e:
        raise map_err(e) from e


# ---------- drums / fills ----------
class DrumBody(BaseModel):
    drum_code: str
    capacity_kg: float


class FillBody(BaseModel):
    fill_code: str
    session_id: int
    drum_id: int
    kg_filled: float
    as_shadow: bool = False


class PlaceBody(BaseModel):
    drum_id: int
    slot_code: str
    fill_id: int | None = None


@app.get("/api/drums")
def api_drums(authorization: str | None = Header(default=None)):
    actor_from(authorization)
    return drum_flow.list_drums(db())


@app.post("/api/drums")
def api_create_drum(body: DrumBody, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    try:
        return drum_flow.create_drum(
            db(),
            drum_code=body.drum_code,
            capacity_kg=body.capacity_kg,
            actor=user["login_name"],
        )
    except Exception as e:
        raise map_err(e) from e


@app.get("/api/fills")
def api_fills(
    authorization: str | None = Header(default=None),
    drum_id: int | None = None,
):
    actor_from(authorization)
    return drum_flow.list_fills(db(), drum_id)


@app.get("/api/seal-edges")
def api_seal_edges(
    authorization: str | None = Header(default=None),
    fill_id: int | None = None,
):
    """封桶边表只读核查：主档与边表须同行。"""
    actor_from(authorization)
    return drum_flow.list_seal_edges(db(), fill_id)


@app.post("/api/fills")
def api_draft_fill(body: FillBody, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    try:
        return drum_flow.draft_fill(
            db(),
            fill_code=body.fill_code,
            session_id=body.session_id,
            drum_id=body.drum_id,
            kg_filled=body.kg_filled,
            as_shadow=body.as_shadow,
            actor=user["login_name"],
        )
    except Exception as e:
        raise map_err(e) from e


@app.post("/api/fills/{fill_id}/seal")
def api_seal_fill(fill_id: int, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    try:
        return drum_flow.seal_fill(db(), fill_id, user["login_name"])
    except Exception as e:
        raise map_err(e) from e


@app.post("/api/cold/place")
def api_place_cold(body: PlaceBody, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    try:
        return drum_flow.place_cold(
            db(),
            body.drum_id,
            body.slot_code,
            body.fill_id,
            user["login_name"],
        )
    except Exception as e:
        raise map_err(e) from e


# ---------- grade ----------
class SampleBody(BaseModel):
    fill_id: int
    moisture_pct: float | None = None
    brix: float | None = None


class TicketBody(BaseModel):
    ticket_code: str
    fill_id: int
    as_shadow: bool = False


@app.get("/api/samples")
def api_samples(
    authorization: str | None = Header(default=None),
    fill_id: int | None = None,
):
    actor_from(authorization)
    return grade_flow.list_samples(db(), fill_id)


@app.post("/api/samples")
def api_capture_sample(body: SampleBody, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    try:
        return grade_flow.capture_sample(
            db(),
            fill_id=body.fill_id,
            moisture_pct=body.moisture_pct,
            brix=body.brix,
            actor=user["login_name"],
        )
    except Exception as e:
        raise map_err(e) from e


@app.get("/api/grades")
def api_grades(authorization: str | None = Header(default=None)):
    actor_from(authorization)
    return grade_flow.list_tickets(db())


@app.post("/api/grades")
def api_issue_ticket(body: TicketBody, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    try:
        return grade_flow.issue_ticket(
            db(),
            ticket_code=body.ticket_code,
            fill_id=body.fill_id,
            as_shadow=body.as_shadow,
            actor=user["login_name"],
        )
    except Exception as e:
        raise map_err(e) from e


@app.post("/api/grades/{ticket_id}/promote")
def api_promote_ticket(ticket_id: int, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    try:
        return grade_flow.promote_shadow(db(), ticket_id, user["login_name"])
    except Exception as e:
        raise map_err(e) from e


# ---------- outbound ----------
class CutBody(BaseModel):
    cut_code: str
    drum_id: int
    ticket_id: int
    kg_out: float


@app.get("/api/cold/placements")
def api_placements(authorization: str | None = Header(default=None)):
    actor_from(authorization)
    return cold_flow.list_placements(db())


@app.get("/api/outbound")
def api_outbound(authorization: str | None = Header(default=None)):
    actor_from(authorization)
    return cold_flow.list_cuts(db())


@app.post("/api/outbound")
def api_cut(body: CutBody, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    try:
        return cold_flow.outbound_cut(
            db(),
            cut_code=body.cut_code,
            drum_id=body.drum_id,
            ticket_id=body.ticket_id,
            kg_out=body.kg_out,
            actor=user["login_name"],
        )
    except Exception as e:
        raise map_err(e) from e


# ---------- stubs / mutex ----------
class OpticsBody(BaseModel):
    linked: bool
    last_brix: float | None = None


class HumidBody(BaseModel):
    linked: bool
    last_rh: float | None = None


class MutexBody(BaseModel):
    lock_name: str


@app.get("/api/stubs/optics")
def api_optics_get(authorization: str | None = Header(default=None)):
    actor_from(authorization)
    return optics_stub.get_state(db())


@app.patch("/api/stubs/optics")
def api_optics_patch(body: OpticsBody, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    return optics_stub.patch_state(db(), body.linked, body.last_brix, user["login_name"])


@app.get("/api/stubs/humid")
def api_humid_get(authorization: str | None = Header(default=None)):
    actor_from(authorization)
    return humid_stub.get_state(db())


@app.patch("/api/stubs/humid")
def api_humid_patch(body: HumidBody, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    return humid_stub.patch_state(db(), body.linked, body.last_rh, user["login_name"])


@app.get("/api/mutex")
def api_mutex(authorization: str | None = Header(default=None)):
    actor_from(authorization)
    return mutex.list_state(db())


@app.post("/api/mutex/acquire")
def api_mutex_acquire(body: MutexBody, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    conn = db()
    try:
        result = mutex.acquire(conn, body.lock_name, user["login_name"])
        conn.commit()
        return result
    except Exception as e:
        conn.rollback()
        # 争用落败的 lost 痕迹仍需留痕，单独成事务提交
        try:
            conn.commit()
        except Exception:
            conn.rollback()
        raise map_err(e) from e


@app.post("/api/mutex/release")
def api_mutex_release(body: MutexBody, authorization: str | None = Header(default=None)):
    user = actor_from(authorization, write=True)
    conn = db()
    try:
        result = mutex.release(conn, body.lock_name, user["login_name"])
        conn.commit()
        return result
    except Exception as e:
        conn.rollback()
        raise map_err(e) from e


# ---------- static ----------
if FRONTEND.is_dir():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND / "assets")), name="assets")


@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


@app.get("/{page_name}.html")
def page(page_name: str):
    target = FRONTEND / f"{page_name}.html"
    if not target.is_file():
        raise HTTPException(status_code=404, detail="页面不存在")
    return FileResponse(target)
