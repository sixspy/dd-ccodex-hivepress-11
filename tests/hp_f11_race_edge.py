"""hivepress-11 · 封桶双写令牌争用（race）测试。

并发多个封存请求抢同一蜜桶的写口令牌：
- 恰一方胜，胜方主档+边表同事务双写成功；
- 败方 409 拒写，齐套灯不得误亮，正式封存戳（sealed 行数/seal 事件）不增；
- 不允许出现两个封存行或边表多于一行。

FastAPI TestClient 的 portal 会把 HTTP 请求串行化，无法在单进程内真并发；
故本测试在服务层用真多线程直调 seal_fill，并以闩门让所有 actor 在
mutex.acquire 入口同时放行，确定性复现写口令牌争用。HTTP 级并发由
scripts/race_hp_f11_edge.py 对独立 uvicorn 进程施压。
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException

from backend import drum_flow, identity, mutex, store
from tests.hp_f11_edge_kit import _edge_count, _ready_closed_fill


def _extra_actors(conn, names=("keeper2", "keeper3")):
    for n in names:
        if not store.fetchone(conn, "SELECT id FROM staff_accounts WHERE login_name=?", (n,)):
            conn.execute(
                "INSERT INTO staff_accounts(login_name, pass_hash, display, role_code) VALUES (?,?,?,?)",
                (n, identity.hash_pass("hive-demo"), n, "keeper"),
            )
    conn.commit()


class _AcquireLatch:
    """让 n 个 actor 在 acquire 第一行集合后同时放行。"""

    def __init__(self, expected: int):
        self._barrier = threading.Barrier(expected)
        self._orig = mutex.acquire

    def install(self, monkeypatch):
        barrier = self._barrier
        orig = self._orig

        def latched(conn, lock_name, actor, ttl_seconds=120):
            barrier.wait(timeout=10)
            return orig(conn, lock_name, actor, ttl_seconds)

        monkeypatch.setattr(mutex, "acquire", latched)


def _seal_service(conn, fill_id, actor):
    try:
        out = drum_flow.seal_fill(conn, fill_id, actor)
        return 200, out
    except HTTPException as e:
        return e.status_code, None
    except Exception as e:  # pragma: no cover - 防御性，失败即暴露
        return type(e).__name__, None


def test_concurrent_seal_only_one_wins_no_false_green(client, auth, monkeypatch):
    import app as app_mod

    conn = app_mod.db()
    _extra_actors(conn, ("keeper2",))
    fill_id = _ready_closed_fill(client, auth, fill_code="F11-RACE-1")
    actors = ["keeper", "keeper2"]

    latch = _AcquireLatch(expected=2)
    latch.install(monkeypatch)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda a: _seal_service(conn, fill_id, a), actors))

    codes = sorted(c for c, _ in results)
    assert codes == [200, 409], codes
    winner = next(out for c, out in results if c == 200)
    assert winner["sealed"] == 1
    assert winner["edge_ready"] is True

    # 主档仅一次封存，边表恰一行，无重复双写
    fill = store.fetchone(conn, "SELECT * FROM drum_fills WHERE id=?", (fill_id,))
    assert fill["sealed"] == 1
    assert _edge_count(conn, fill_id) == 1
    # 封存审计戳恰一次，正式封桶戳不被败方推进
    seal_events = store.fetchone(
        conn,
        "SELECT COUNT(*) AS n FROM event_journal WHERE verb='fill.seal' AND subject=?",
        (f"fill:{fill_id}",),
    )["n"]
    assert seal_events == 1
    # 败方未留持锁残余；锁最终释放
    holders = store.fetchall(
        conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (f"drum:{fill['drum_id']}",)
    )
    assert holders == []
    # 落败留痕
    lost = store.fetchall(
        conn,
        "SELECT COUNT(*) AS n FROM mutex_traces WHERE lock_name=? AND outcome='lost'",
        (f"drum:{fill['drum_id']}",),
    )[0]["n"]
    assert lost >= 1

    # 齐套灯只由真实边表驱动，败方不会误亮
    rows = client.get("/api/fills", headers=auth).json()
    row = next(r for r in rows if r["id"] == fill_id)
    assert row["edge_ready"] is True
    dash = client.get("/api/dashboard", headers=auth).json()["drums"]
    assert dash["sealed_fills"] == 1
    assert dash["edge_ready_fills"] == 1
    assert dash["missing_edge_fills"] == 0
    assert dash["all_sealed_edge_ready"] is True


def test_repeated_race_bursts_keep_main_and_edge_aligned(client, auth, monkeypatch):
    """多轮争用压力：每轮一胜两负 409，主档封存数与边表行数始终相等。"""
    import app as app_mod

    conn = app_mod.db()
    _extra_actors(conn)
    actors = ["keeper", "keeper2", "keeper3"]
    latch = _AcquireLatch(expected=3)
    latch.install(monkeypatch)

    rounds = 6
    for i in range(rounds):
        fid = _ready_closed_fill(client, auth, fill_code=f"F11-RACE-B{i}", drum_id=1, kg=5.0)
        with ThreadPoolExecutor(max_workers=3) as pool:
            codes = sorted(
                c for c, _ in [
                    f.result()
                    for f in [pool.submit(_seal_service, conn, fid, a) for a in actors]
                ]
            )
        assert codes == [200, 409, 409], codes
        assert _edge_count(conn, fid) == 1

    sealed_n = store.fetchone(
        conn, "SELECT COUNT(*) AS n FROM drum_fills WHERE sealed=1"
    )["n"]
    edge_n = store.fetchone(conn, "SELECT COUNT(*) AS n FROM seal_edges")["n"]
    assert sealed_n == edge_n == rounds
