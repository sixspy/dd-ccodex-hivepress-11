"""hivepress-11 · 封桶主档与边表同事务双写夹具。

事故复现：封桶主档 drum_fills 已落（sealed=1），边表 seal_edges 仍零行，
看板却把该桶批映成「齐套」假绿。

甲写法口径（本枪唯一写口）：正式主档与正式边表必须在同一数据库事务内双写，
任一写口失败则整笔回滚——主档不封存、边表零脏增、桶余量不增、封桶戳不前进。
"""
from __future__ import annotations

import sqlite3

import pytest

from backend import drum_flow, store


def _ready_closed_fill(client, auth, *, fill_code: str, drum_id: int = 1, kg: float = 30.0) -> int:
    """锁群 → 接通湿度计 → 开场 → 结场 → 起草桶批，返回待封存 fill_id。"""
    client.patch("/api/stubs/humid", headers=auth, json={"linked": True, "last_rh": 52})
    supers = client.get("/api/supers?colony_id=2", headers=auth).json()
    session = client.post(
        "/api/sessions",
        headers=auth,
        json={
            "session_code": f"EX-{fill_code}",
            "colony_id": 2,
            "super_ids": [supers[0]["id"]],
            "note": "f11",
        },
    )
    assert session.status_code == 200, session.text
    sid = session.json()["id"]
    closed = client.post(f"/api/sessions/{sid}/close", headers=auth)
    assert closed.status_code == 200, closed.text
    draft = client.post(
        "/api/fills",
        headers=auth,
        json={
            "fill_code": fill_code,
            "session_id": sid,
            "drum_id": drum_id,
            "kg_filled": kg,
            "as_shadow": False,
        },
    )
    assert draft.status_code == 200, draft.text
    return draft.json()["id"]


def _edge_count(conn, fill_id: int) -> int:
    row = store.fetchone(
        conn,
        "SELECT COUNT(*) AS n FROM seal_edges WHERE fill_id=?",
        (fill_id,),
    )
    return int(row["n"]) if row else 0


def test_seal_dual_writes_main_and_edge_in_one_txn(client, auth):
    """正常封桶：主档封存戳与边表行同事务可见，齐套灯才可亮。"""
    fill_id = _ready_closed_fill(client, auth, fill_code="F11-KIT-1")
    resp = client.post(f"/api/fills/{fill_id}/seal", headers=auth)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["sealed"] == 1
    assert body["seal_token"]
    assert body["edge_ready"] is True

    import app as app_mod

    conn = app_mod.db()
    fill = store.fetchone(conn, "SELECT * FROM drum_fills WHERE id=?", (fill_id,))
    assert fill["sealed"] == 1
    # 边表必须有同行，且封存戳与主档一致
    edges = store.fetchall(conn, "SELECT * FROM seal_edges WHERE fill_id=?", (fill_id,))
    assert len(edges) == 1
    edge = edges[0]
    assert edge["seal_token"] == fill["seal_token"]
    assert edge["sealed_at"] == fill["sealed_at"]
    assert edge["drum_id"] == fill["drum_id"]


def test_edge_write_failure_rolls_back_main_no_dirty(client, auth, monkeypatch):
    """故障注入：边表写口抛错，主档必须同败，零脏增。"""
    fill_id = _ready_closed_fill(client, auth, fill_code="F11-KIT-2")

    import app as app_mod

    conn = app_mod.db()
    before = store.fetchone(conn, "SELECT * FROM drum_fills WHERE id=?", (fill_id,))
    drum_before = store.fetchone(conn, "SELECT * FROM drum_units WHERE id=?", (1,))
    seals_before = store.fetchone(conn, "SELECT COUNT(*) AS n FROM event_journal WHERE verb='fill.seal'")["n"]

    real_execute = conn.execute

    class _BoomConn:
        """连接包装器：边表 INSERT 必炸，其余透传。"""

        def execute(self, sql, *a, **k):
            if isinstance(sql, str) and sql.lstrip().upper().startswith("INSERT INTO SEAL_EDGES"):
                raise sqlite3.OperationalError("injected seal_edges write failure")
            return real_execute(sql, *a, **k)

        def rollback(self):
            return conn.rollback()

        def commit(self):
            return conn.commit()

        def __getattr__(self, name):
            return getattr(conn, name)

    boom = _BoomConn()
    with pytest.raises(sqlite3.OperationalError, match="seal_edges"):
        drum_flow.seal_fill(boom, fill_id, "keeper")

    # 主档未被封存
    after = store.fetchone(conn, "SELECT * FROM drum_fills WHERE id=?", (fill_id,))
    assert after["sealed"] == 0
    assert after["seal_token"] == ""
    assert after["sealed_at"] == ""
    assert after["status"] == before["status"]
    # 边表零行零脏增
    assert _edge_count(conn, fill_id) == 0
    # 桶余量不增、状态不改
    drum_after = store.fetchone(conn, "SELECT * FROM drum_units WHERE id=?", (1,))
    assert float(drum_after["residual_kg"]) == float(drum_before["residual_kg"])
    assert drum_after["status"] == drum_before["status"]
    # 封存审计戳不前进
    seals_after = store.fetchone(conn, "SELECT COUNT(*) AS n FROM event_journal WHERE verb='fill.seal'")["n"]
    assert seals_after == seals_before
    # 事务已回滚干净，连接仍可继续使用，重试可成功
    again = client.post(f"/api/fills/{fill_id}/seal", headers=auth)
    assert again.status_code == 200, again.text
    assert again.json()["edge_ready"] is True
    assert _edge_count(conn, fill_id) == 1


def test_missing_edge_must_extinguish_completeness_light(client, auth):
    """独核11：主档与边表同行才准齐套；边表缺行时齐套灯必须熄灭。"""
    fill_id = _ready_closed_fill(client, auth, fill_code="F11-KIT-3")
    sealed = client.post(f"/api/fills/{fill_id}/seal", headers=auth)
    assert sealed.status_code == 200

    # 模拟历史脏数据/事故现场：主档已封存，边表被删空
    import app as app_mod

    conn = app_mod.db()
    conn.execute("DELETE FROM seal_edges WHERE fill_id=?", (fill_id,))
    conn.commit()
    assert _edge_count(conn, fill_id) == 0

    fills = client.get("/api/fills", headers=auth).json()
    row = next(f for f in fills if f["id"] == fill_id)
    assert row["sealed"] == 1  # 主档确实已落
    assert row["edge_ready"] is False  # 缺边：齐套灯灭

    dash = client.get("/api/dashboard", headers=auth).json()["drums"]
    assert dash["sealed_fills"] == 1
    assert dash["edge_ready_fills"] == 0
    assert dash["all_sealed_edge_ready"] is False
