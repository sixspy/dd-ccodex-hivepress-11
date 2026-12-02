"""主链路：锁群 → 开摇 → 结场 → 封桶 → 采样 → 定级 → 扣余。"""
from __future__ import annotations


def _prep_humid_optics(client, auth):
    assert (
        client.patch(
            "/api/stubs/humid",
            headers=auth,
            json={"linked": True, "last_rh": 52},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            "/api/stubs/optics",
            headers=auth,
            json={"linked": True, "last_brix": 81.5},
        ).status_code
        == 200
    )


def test_login_and_meta(client):
    r = client.post("/api/login", json={"login_name": "keeper", "password": "hive-demo"})
    assert r.status_code == 200
    token = r.json()["token"]
    me = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    meta = client.get("/api/meta")
    assert meta.status_code == 200
    assert meta.json()["domain"] == "其它垂类"


def test_reject_session_without_lock(client, auth):
    _prep_humid_optics(client, auth)
    # colony 1 种子未锁
    r = client.post(
        "/api/sessions",
        headers=auth,
        json={"session_code": "EX-X", "colony_id": 1, "super_ids": [1], "note": ""},
    )
    assert r.status_code == 400
    assert "未锁定" in r.json()["detail"]


def test_full_happy_path(client, auth):
    _prep_humid_optics(client, auth)
    # 锁已锁群势的 colony 2，开场
    supers = client.get("/api/supers?colony_id=2", headers=auth).json()
    assert supers
    sid = supers[0]["id"]
    r = client.post(
        "/api/sessions",
        headers=auth,
        json={
            "session_code": "EX-HAPPY",
            "colony_id": 2,
            "super_ids": [sid],
            "note": "荆条蜜",
        },
    )
    assert r.status_code == 200, r.text
    session_id = r.json()["id"]

    # 未结场禁止封桶
    draft = client.post(
        "/api/fills",
        headers=auth,
        json={
            "fill_code": "F-H1",
            "session_id": session_id,
            "drum_id": 1,
            "kg_filled": 35,
            "as_shadow": False,
        },
    )
    assert draft.status_code == 200, draft.text
    fill_id = draft.json()["id"]
    seal_early = client.post(f"/api/fills/{fill_id}/seal", headers=auth)
    assert seal_early.status_code == 400
    assert "未结场" in seal_early.json()["detail"]

    assert client.post(f"/api/sessions/{session_id}/close", headers=auth).status_code == 200
    sealed = client.post(f"/api/fills/{fill_id}/seal", headers=auth)
    assert sealed.status_code == 200, sealed.text
    assert sealed.json()["sealed"] == 1

    sample = client.post(
        "/api/samples",
        headers=auth,
        json={"fill_id": fill_id, "moisture_pct": 17.5, "brix": 81.0},
    )
    assert sample.status_code == 200, sample.text

    ticket = client.post(
        "/api/grades",
        headers=auth,
        json={"ticket_code": "G-H1", "fill_id": fill_id, "as_shadow": False},
    )
    assert ticket.status_code == 200, ticket.text
    assert ticket.json()["grade"] in ("特等", "一等", "合格")
    tid = ticket.json()["id"]

    cut = client.post(
        "/api/outbound",
        headers=auth,
        json={"cut_code": "OUT-H1", "drum_id": 1, "ticket_id": tid, "kg_out": 10},
    )
    assert cut.status_code == 200, cut.text
    drums = client.get("/api/drums", headers=auth).json()
    d1 = next(d for d in drums if d["id"] == 1)
    assert abs(d1["residual_kg"] - 25) < 1e-6


def test_formal_grade_requires_seal(client, auth):
    _prep_humid_optics(client, auth)
    supers = client.get("/api/supers?colony_id=2", headers=auth).json()
    r = client.post(
        "/api/sessions",
        headers=auth,
        json={"session_code": "EX-G", "colony_id": 2, "super_ids": [supers[0]["id"]], "note": ""},
    )
    session_id = r.json()["id"]
    client.post(f"/api/sessions/{session_id}/close", headers=auth)
    draft = client.post(
        "/api/fills",
        headers=auth,
        json={
            "fill_code": "F-G",
            "session_id": session_id,
            "drum_id": 2,
            "kg_filled": 20,
            "as_shadow": True,
        },
    )
    fill_id = draft.json()["id"]
    # 未封存：正式证拒写；影子证可写
    bad = client.post(
        "/api/grades",
        headers=auth,
        json={"ticket_code": "G-BAD", "fill_id": fill_id, "as_shadow": False},
    )
    assert bad.status_code == 400
    # 先采样再影子证——采样也要求封存
    sample_bad = client.post(
        "/api/samples",
        headers=auth,
        json={"fill_id": fill_id, "moisture_pct": 18, "brix": 80},
    )
    assert sample_bad.status_code == 400

    client.post(f"/api/fills/{fill_id}/seal", headers=auth)
    assert (
        client.post(
            "/api/samples",
            headers=auth,
            json={"fill_id": fill_id, "moisture_pct": 18, "brix": 80},
        ).status_code
        == 200
    )
    ok = client.post(
        "/api/grades",
        headers=auth,
        json={"ticket_code": "G-OK", "fill_id": fill_id, "as_shadow": False},
    )
    assert ok.status_code == 200


def test_lock_blocks_strength(client, auth):
    locked = client.post("/api/colonies/2/lock", headers=auth)
    # 已锁
    assert locked.status_code == 400
    bad = client.patch(
        "/api/colonies/2/strength",
        headers=auth,
        json={"strength_score": 9.9},
    )
    assert bad.status_code == 400


def test_viewer_readonly(client):
    r = client.post("/api/login", json={"login_name": "viewer", "password": "hive-demo"})
    headers = {"Authorization": f"Bearer {r.json()['token']}"}
    deny = client.post(
        "/api/colonies",
        headers=headers,
        json={
            "hive_code": "H-X",
            "queen_year": 2024,
            "strength_score": 5,
            "yard_zone": "",
            "note": "",
        },
    )
    assert deny.status_code == 401
